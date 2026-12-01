"""RF 5.3.1 / RF-N31: política aprobada, sin reinterpretar el promedio histórico."""
import json
from datetime import UTC
from decimal import Decimal
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse

from contrataciones.models import Contratacion
from proyectos import services
from proyectos.models import Proyecto, Valoracion
from usuarios.models import PerfilDesarrollador, PerfilEmpresa

pytestmark = pytest.mark.django_db


def test_minimo_confianza_sin_fila_es_lectura_sin_escrituras():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from proyectos.models import ConfiguracionReputacion

    ConfiguracionReputacion.objects.all().delete()
    with CaptureQueriesContext(connection) as queries:
        assert services.obtener_minimo_confianza_reputacion() == 5
    assert len(queries) == 1
    assert not ConfiguracionReputacion.objects.exists()


@pytest.mark.parametrize('formato', ['html', 'htmx', 'json'])
@pytest.mark.parametrize('cantidad', [1, 12])
@pytest.mark.parametrize('configurada', [False, True])
def test_catalogo_queries_acotadas_con_empresas_distintas(client, desarrollador_user, formato, cantidad, configurada):
    from datetime import datetime

    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from django.urls import reverse

    empresas = []
    for indice in range(cantidad):
        empresa = get_user_model().objects.create_user(
            username=f'bulk_empresa_{indice}', email=f'bulk_empresa_{indice}@example.test',
            rol='empresa', nombre=f'Empresa {indice}',
        )
        PerfilEmpresa.objects.create(
            usuario=empresa, estado_verificacion='verificada',
            fecha_verificacion=datetime(2026, 11, 20, 12, tzinfo=UTC),
        )
        Proyecto.objects.create(
            empresa=empresa, titulo=f'Oferta bulk {indice}', descripcion='Catálogo bulk',
            tipo_solucion='sitio_web', estado='publicado',
        )
        empresas.append(empresa)
    # C incluye empresas fuera de la página; la cohorte contraria no participa.
    externa = get_user_model().objects.create_user(
        username='bulk_externa', email='bulk_externa@example.test', rol='empresa',
    )
    for puntuacion in [1, 1, 2]:
        valorar(empresas[0], desarrollador_user, puntuacion)
    for puntuacion in [1, 2]:
        valorar(externa, desarrollador_user, puntuacion)
    valorar(empresas[0], desarrollador_user, 5, 'empresa')
    if configurada:
        from proyectos.models import ConfiguracionReputacion
        ConfiguracionReputacion.objects.create(pk=1, minimo_confianza=5)
    client.force_login(desarrollador_user)
    headers = {'HTTP_HX_REQUEST': 'true'} if formato == 'htmx' else {}
    if formato == 'json':
        headers['HTTP_ACCEPT'] = 'application/json'
    with CaptureQueriesContext(connection) as queries:
        respuesta = client.get(reverse('listar_proyectos'), **headers)
    assert respuesta.status_code == 200
    print(f'catalogo formato={formato} empresas={cantidad} configurada={configurada} queries={len(queries)}')
    assert len(queries) <= 12, [q['sql'] for q in queries.captured_queries]
    if formato == 'json':
        filas = respuesta.json()['proyectos']
        assert len(filas) == cantidad
        por_empresa = {fila['empresa_id']: fila for fila in filas}
        propia = por_empresa[empresas[0].pk]
        assert isinstance(propia['empresa_reputacion'], (int, float))
        assert propia['empresa_reputacion'] == 1.38
        assert propia['empresa_metricas_reputacion']['promedio_simple_exacto'] == '4/3'
        assert propia['empresa_metricas_reputacion']['promedio_global_exacto'] == '7/5'
        for empresa in empresas[1:]:
            metricas = por_empresa[empresa.pk]['empresa_metricas_reputacion']
            assert metricas['cantidad'] == 0
            assert metricas['referencia_inicial'] is True
            assert Decimal(metricas['reputacion']) == Decimal('1.40')
    else:
        html = respuesta.content.decode()
        assert html.count('Reputación bayesiana') == cantidad
        assert html.count('Verificada el 20/11/2026') == cantidad
        assert 'R = 4/3' in html and 'C = 7/5' in html


@pytest.mark.parametrize('destinatario,rol', [('empresa', 'desarrollador'), ('desarrollador', 'empresa')])
def test_metricas_bulk_preservan_cohortes_precision_y_frescura(empresa_user, desarrollador_user, admin_user, destinatario, rol):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    usuario = empresa_user if destinatario == 'empresa' else desarrollador_user
    otro = get_user_model().objects.create_user(
        username='bulk_otro', email='bulk_otro@example.test', rol=destinatario,
    )
    vacio = get_user_model().objects.create_user(
        username='bulk_vacio', email='bulk_vacio@example.test', rol=destinatario,
    )
    for puntuacion in [1, 1, 2]:
        valorar(empresa_user, desarrollador_user, puntuacion, rol)
    for puntuacion in [1, 2]:
        valorar(otro if destinatario == 'empresa' else empresa_user,
                otro if destinatario == 'desarrollador' else desarrollador_user, puntuacion, rol)
    valorar(empresa_user, desarrollador_user, 5, 'empresa' if rol == 'desarrollador' else 'desarrollador')
    services.obtener_minimo_confianza_reputacion()
    plural = 'empresas' if destinatario == 'empresa' else 'desarrolladores'
    obtener = getattr(services, f'obtener_metricas_reputacion_{plural}')
    with CaptureQueriesContext(connection) as queries:
        metricas = obtener([usuario.pk, otro.pk, vacio.pk, usuario.pk])
    assert len(queries) == 3
    assert set(metricas) == {usuario.pk, otro.pk, vacio.pk}
    assert metricas[usuario.pk]['reputacion'] == Decimal('1.38')
    assert metricas[usuario.pk]['promedio_simple_exacto'] == '4/3'
    assert metricas[usuario.pk]['promedio_global_exacto'] == '7/5'
    assert metricas[vacio.pk]['referencia_inicial'] is True
    for uid, desglose in metricas.items():
        assert desglose == getattr(services, f'obtener_metricas_reputacion_{destinatario}')(uid)
    valorar(empresa_user, desarrollador_user, 5, rol)
    assert obtener([usuario.pk])[usuario.pk]['cantidad'] == 4
    assert obtener([usuario.pk])[usuario.pk]['promedio_global_exacto'] == '2'
    services.actualizar_minimo_confianza_reputacion(1, admin_user)
    assert obtener([usuario.pk])[usuario.pk]['minimo_confianza'] == 1
    with CaptureQueriesContext(connection) as queries:
        assert obtener([]) == {}
    assert len(queries) == 0


def test_cli_incluye_cuentas_sin_perfil_en_el_padron():
    dev = get_user_model().objects.create_user(
        username='sin_perfil_dev_rf', email='sin_perfil_dev_rf@example.test', rol='desarrollador',
    )
    empresa = get_user_model().objects.create_user(
        username='sin_perfil_empresa_rf', email='sin_perfil_empresa_rf@example.test', rol='empresa',
    )
    assert not PerfilDesarrollador.objects.filter(usuario=dev).exists()
    assert not PerfilEmpresa.objects.filter(usuario=empresa).exists()
    salida = StringIO()
    call_command('reconciliar_reputaciones', stdout=salida)
    resultado = json.loads(salida.getvalue())
    assert resultado['totales'] == {'desarrolladores': 1, 'empresas': 1}
    for cohorte, usuario in [('desarrolladores', dev), ('empresas', empresa)]:
        assert resultado[cohorte][0]['usuario_id'] == usuario.pk
        assert resultado[cohorte][0]['cantidad'] == 0
        assert resultado[cohorte][0]['referencia_inicial'] is True
        assert resultado[cohorte][0]['reputacion'] == '3.00'
    assert PerfilDesarrollador.objects.get(usuario=dev).calificacion_promedio == 0
    assert PerfilEmpresa.objects.get(usuario=empresa).calificacion_promedio == 0



@pytest.mark.parametrize('rol,funcion,perfil_modelo', [
    ('empresa', 'obtener_metricas_reputacion_desarrollador', PerfilDesarrollador),
    ('desarrollador', 'obtener_metricas_reputacion_empresa', PerfilEmpresa),
])
def test_metricas_reflejan_cada_valoracion_y_cambio_global_sin_cache(empresa_user, desarrollador_user, admin_user, rol, funcion, perfil_modelo):
    usuario = desarrollador_user if rol == 'empresa' else empresa_user
    perfil_modelo.objects.get_or_create(usuario=usuario)
    obtener = lambda: getattr(services, funcion)(usuario.pk)
    inicial = obtener()
    assert inicial['cantidad'] == 0
    assert inicial['promedio_simple'] == 0
    assert inicial['reputacion'] == 3
    assert inicial['referencia_inicial'] is True
    valorar(empresa_user, desarrollador_user, 5, rol)
    assert obtener()['reputacion'] == 5
    otro = get_user_model().objects.create_user(
        username='global_rf', email='global_rf@example.test',
        rol='desarrollador' if rol == 'empresa' else 'empresa',
    )
    valorar(empresa_user if rol == 'empresa' else otro,
            otro if rol == 'empresa' else desarrollador_user, 1, rol)
    assert obtener()['reputacion'] == Decimal('3.33')
    services.actualizar_minimo_confianza_reputacion(1, admin_user)
    actual = obtener()
    assert actual['minimo_confianza'] == 1
    assert actual['reputacion'] == Decimal('4.00')
    assert actual['promedio_simple'] == 5
    assert actual['cantidad'] == 1
    recalcular = services.recalcular_reputacion_desarrollador if rol == 'empresa' else services.recalcular_reputacion_empresa
    recalcular(usuario.pk)
    assert perfil_modelo.objects.get(usuario=usuario).calificacion_promedio == 5
    valorar(empresa_user, desarrollador_user, 1, rol)
    assert obtener()['promedio_simple'] == 3
    assert obtener()['cantidad'] == 2


def test_configuracion_rechaza_no_admin_y_fuera_de_rango_sin_mutacion(empresa_user, admin_user):
    from django.core.exceptions import PermissionDenied, ValidationError

    from logs.models import LogAuditoria
    assert services.obtener_minimo_confianza_reputacion() == 5
    with pytest.raises(PermissionDenied):
        services.actualizar_minimo_confianza_reputacion(8, empresa_user)
    for invalido in [0, 101]:
        with pytest.raises(ValidationError):
            services.actualizar_minimo_confianza_reputacion(invalido, admin_user)
    assert services.obtener_minimo_confianza_reputacion() == 5
    assert not LogAuditoria.objects.filter(tabla_afectada='configuracion_reputacion').exists()


def test_cli_error_revierte_reconciliacion_parcial(empresa_user, desarrollador_user, monkeypatch):
    PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
    valorar(empresa_user, desarrollador_user, 5, 'empresa')
    PerfilDesarrollador.objects.filter(usuario=desarrollador_user).update(calificacion_promedio=2)
    def fallo(_):
        raise RuntimeError('fallo de reconciliación')
    monkeypatch.setattr(services, 'obtener_metricas_reputacion_empresa', fallo)
    with pytest.raises(RuntimeError, match='fallo de reconciliación'):
        call_command('reconciliar_reputaciones', stdout=StringIO())
    assert PerfilDesarrollador.objects.get(usuario=desarrollador_user).calificacion_promedio == 2



@pytest.mark.parametrize('rol,funcion', [
    ('empresa', 'obtener_metricas_reputacion_desarrollador'),
    ('desarrollador', 'obtener_metricas_reputacion_empresa'),
])
def test_promedio_periodico_no_pierde_empate_de_redondeo(empresa_user, desarrollador_user, rol, funcion):
    otro = get_user_model().objects.create_user(
        username='periodico_rf', email='periodico_rf@example.test',
        rol='desarrollador' if rol == 'empresa' else 'empresa',
    )
    for puntuacion in [1, 1, 2]:
        valorar(empresa_user, desarrollador_user, puntuacion, rol)
    for puntuacion in [1, 2]:
        valorar(empresa_user if rol == 'empresa' else otro,
                otro if rol == 'empresa' else desarrollador_user, puntuacion, rol)
    usuario = desarrollador_user if rol == 'empresa' else empresa_user
    # R=4/3, C=7/5, v=3, m=5: resultado exacto=11/8=1.375.
    metricas = getattr(services, funcion)(usuario.pk)
    assert metricas['reputacion'] == Decimal('1.38')
    from django.template.loader import render_to_string
    html = render_to_string('proyectos/partials/_reputacion_transparente.html', {'metricas': metricas})
    assert 'R = 4/3' in html
    assert 'C = 7/5' in html



@pytest.mark.parametrize('formato', ['htmx', 'json'])
@pytest.mark.parametrize('con_valoraciones', [True, False])
def test_detalle_proyecto_expone_ambas_cohortes_sin_sustituir_promedio(client, empresa_user, desarrollador_user, formato, con_valoraciones):
    PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Equipo RF', descripcion='Detalle',
        tipo_solucion='sitio_web', estado='en_desarrollo',
    )
    Contratacion.objects.create(proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user)
    if con_valoraciones:
        valorar(empresa_user, desarrollador_user, 5, 'empresa')
        valorar(empresa_user, desarrollador_user, 1, 'desarrollador')
    client.force_login(empresa_user)
    from django.urls import reverse
    headers = {'HTTP_HX_REQUEST': 'true'} if formato == 'htmx' else {'HTTP_ACCEPT': 'application/json'}
    respuesta = client.get(reverse('api_detalle_proyecto', args=[proyecto.pk]), **headers)
    assert respuesta.status_code == 200
    if formato == 'json':
        payload = respuesta.json()['proyecto']
        empresa = payload['empresa']['metricas_reputacion']
        dev = payload['contrataciones'][0]['metricas_reputacion']
        assert empresa['cantidad'] == dev['cantidad'] == (1 if con_valoraciones else 0)
        assert Decimal(empresa['reputacion']) == (1 if con_valoraciones else 3)
        assert Decimal(dev['reputacion']) == (5 if con_valoraciones else 3)
        assert Decimal(empresa['promedio_simple']) == (1 if con_valoraciones else 0)
        assert Decimal(dev['promedio_simple']) == (5 if con_valoraciones else 0)
        assert empresa['minimo_confianza'] == dev['minimo_confianza'] == 5
    else:
        html = respuesta.content.decode()
        assert html.count('Reputación bayesiana') == 2
        assert html.count('Promedio simple') >= 2
        assert '(empresas)' in html
        assert '(desarrolladores)' in html
        assert html.count('referencia inicial de la plataforma, no mérito personal') == (0 if con_valoraciones else 2)



@pytest.mark.parametrize('formato', ['html', 'htmx', 'json'])
@pytest.mark.parametrize('con_valoraciones', [True, False])
def test_catalogo_expone_bayesiana_R_v_C_m(client, empresa_user, desarrollador_user, formato, con_valoraciones):
    PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
    Proyecto.objects.create(
        empresa=empresa_user, titulo='Oferta visible RF', descripcion='Detalle',
        tipo_solucion='sitio_web', estado='publicado',
    )
    if con_valoraciones:
        otra = get_user_model().objects.create_user(
            username='otra_catalogo_rf', email='catalogo_rf@example.test', rol='empresa',
        )
        valorar(empresa_user, desarrollador_user, 5)
        valorar(otra, desarrollador_user, 1)
        valorar(empresa_user, desarrollador_user, 1, 'empresa')
    client.force_login(desarrollador_user)
    from django.urls import reverse
    headers = {'HTTP_HX_REQUEST': 'true'} if formato == 'htmx' else {}
    if formato == 'json':
        headers['HTTP_ACCEPT'] = 'application/json'
    respuesta = client.get(reverse('listar_proyectos'), **headers)
    assert respuesta.status_code == 200
    if formato == 'json':
        fila = respuesta.json()['proyectos'][0]
        metricas = fila['empresa_metricas_reputacion']
        assert isinstance(fila['empresa_reputacion'], (int, float))
        assert Decimal(str(fila['empresa_reputacion'])) == Decimal('3.33' if con_valoraciones else '3.00')
        assert metricas['cantidad'] == (1 if con_valoraciones else 0)
        assert Decimal(metricas['promedio_simple']) == (5 if con_valoraciones else 0)
        assert Decimal(metricas['promedio_global']) == 3
        assert metricas['minimo_confianza'] == 5
        assert metricas['referencia_inicial'] is (not con_valoraciones)
    else:
        html = respuesta.content.decode()
        for texto in ['Reputación bayesiana', 'Promedio simple', 'Cantidad', 'R =', 'v =', 'C =', 'm =', '(v / (v + m))']:
            assert texto in html
        assert ('referencia inicial de la plataforma, no mérito personal' in html) == (not con_valoraciones)



def test_cli_reconcilia_padron_y_separa_puntajes_idempotentemente(empresa_user, desarrollador_user):
    vacio = get_user_model().objects.create_user(
        username='sin_valoraciones_rf', email='sin_rf@example.test', rol='desarrollador',
    )
    PerfilDesarrollador.objects.get_or_create(usuario=vacio)
    PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
    otro_dev = get_user_model().objects.create_user(
        username='otro_cli_rf', email='otro_cli_rf@example.test', rol='desarrollador',
    )
    otra_empresa = get_user_model().objects.create_user(
        username='otra_cli_rf', email='otra_cli_rf@example.test', rol='empresa',
    )
    PerfilDesarrollador.objects.get_or_create(usuario=otro_dev)
    PerfilEmpresa.objects.get_or_create(usuario=otra_empresa)
    valorar(otra_empresa, otro_dev, 1, 'empresa')
    valorar(otra_empresa, otro_dev, 5, 'desarrollador')
    fila = valorar(empresa_user, desarrollador_user, 5, 'empresa')
    valorar(empresa_user, desarrollador_user, 1, 'desarrollador')
    Contratacion.objects.create(
        proyecto=fila.proyecto, empresa=empresa_user,
        desarrollador=desarrollador_user, estado='finalizada',
    )
    PerfilDesarrollador.objects.filter(usuario=desarrollador_user).update(
        calificacion_promedio=2, num_proyectos_completados=9,
    )
    PerfilEmpresa.objects.filter(usuario=empresa_user).update(calificacion_promedio=4)
    def ejecutar():
        salida = StringIO()
        call_command('reconciliar_reputaciones', stdout=salida)
        return json.loads(salida.getvalue())
    resultado = ejecutar()
    assert resultado == ejecutar()
    assert resultado['totales'] == {'desarrolladores': 3, 'empresas': 2}
    dev = next(f for f in resultado['desarrolladores'] if f['usuario_id'] == desarrollador_user.pk)
    empresa = resultado['empresas'][0]
    inicial = next(f for f in resultado['desarrolladores'] if f['usuario_id'] == vacio.pk)
    assert dev['reputacion'] == '3.33'
    assert Decimal(dev['promedio_simple']) == 5
    assert dev['cantidad'] == 1
    assert dev['proyectos_completados'] == 1
    assert empresa['reputacion'] == '2.67'
    assert Decimal(empresa['promedio_simple']) == 1
    assert empresa['cantidad'] == 1
    assert inicial['cantidad'] == 0
    assert inicial['reputacion'] == '3.00'
    assert inicial['referencia_inicial'] is True
    perfil = PerfilDesarrollador.objects.get(usuario=desarrollador_user)
    assert perfil.calificacion_promedio == 5
    assert perfil.num_proyectos_completados == 1
    assert PerfilEmpresa.objects.get(usuario=empresa_user).calificacion_promedio == 1



@pytest.mark.parametrize('rol,funcion', [
    ('empresa', 'obtener_metricas_reputacion_desarrollador'),
    ('desarrollador', 'obtener_metricas_reputacion_empresa'),
])
def test_formula_no_redondea_R_ni_C_antes_de_ponderar(empresa_user, desarrollador_user, rol, funcion):
    otro = get_user_model().objects.create_user(
        username='otro_rf', email='otro_rf@example.test',
        rol='desarrollador' if rol == 'empresa' else 'empresa',
    )
    valorar(empresa_user, desarrollador_user, 1, rol)
    for _ in range(2):
        valorar(empresa_user if rol == 'empresa' else otro,
                otro if rol == 'empresa' else desarrollador_user, 5, rol)
    usuario = desarrollador_user if rol == 'empresa' else empresa_user
    assert getattr(services, funcion)(usuario.pk)['reputacion'] == Decimal('3.22')


def valorar(empresa, dev, puntuacion, rol='desarrollador'):
    proyecto = Proyecto.objects.create(
        empresa=empresa, titulo='Reputación RF', descripcion='Prueba',
        tipo_solucion='sitio_web', estado='finalizado',
    )
    return Valoracion.objects.create(
        proyecto=proyecto, empresa=empresa, desarrollador=dev,
        puntuacion=puntuacion, rol_evaluador=rol,
        comentario='Evaluación de trabajo realizada correctamente.',
    )


def test_empresa_tiene_metricas_separadas_sin_mezclar_cohortes(empresa_user, desarrollador_user):
    otra = get_user_model().objects.create_user(
        username='otra_empresa_rf', email='otra_rf@example.test', rol='empresa',
    )
    valorar(empresa_user, desarrollador_user, 5)
    valorar(empresa_user, desarrollador_user, 3)
    valorar(otra, desarrollador_user, 1)
    valorar(empresa_user, desarrollador_user, 5, 'empresa')
    metricas = services.obtener_metricas_reputacion_empresa(empresa_user.pk)
    assert metricas['promedio_simple'] == Decimal('4.00')
    assert metricas['cantidad'] == 2
    assert metricas['promedio_global'] == Decimal('3.00')
    assert metricas['minimo_confianza'] == 5
    assert metricas['reputacion'] == Decimal('3.29')
    assert services.obtener_metricas_reputacion_desarrollador(desarrollador_user.pk)['promedio_global'] == Decimal('5.00')


@pytest.mark.parametrize('canal', ['html', 'htmx', 'json'])
def test_perfiles_publicos_exponen_desglose_bayesiano_separado(
    client, empresa_user, desarrollador_user, canal,
):
    """RF 5.3.1: detalle_empresa y detalle_desarrollador exponen reputación bayesiana,
    promedio simple y cantidad en HTML, HTMX y JSON sin alterar el tipo numérico legado.
    """
    valorar(empresa_user, desarrollador_user, 5, 'desarrollador')
    valorar(empresa_user, desarrollador_user, 4, 'empresa')
    headers = (
        {'HTTP_HX_REQUEST': 'true'} if canal == 'htmx'
        else ({'HTTP_ACCEPT': 'application/json'} if canal == 'json' else {})
    )
    client.force_login(desarrollador_user)
    r_emp = client.get(reverse('detalle_empresa', args=[empresa_user.pk]), **headers)
    assert r_emp.status_code == 200
    if canal == 'json':
        data = r_emp.json()['empresa']
        assert isinstance(data['reputacion'], (int, float))
        assert isinstance(data['reputacion_bayesiana'], float)
        assert data['metricas_reputacion']['cantidad'] == 1
        assert data['metricas_reputacion']['promedio_simple_exacto'] == '5'
    else:
        html = r_emp.content.decode()
        assert 'Reputación bayesiana:' in html
        assert 'Promedio simple:' in html
        assert 'Cantidad: 1' in html

    client.force_login(empresa_user)
    r_dev = client.get(reverse('detalle_desarrollador', args=[desarrollador_user.pk]), **headers)
    assert r_dev.status_code == 200
    if canal == 'json':
        data = r_dev.json()['desarrollador']
        assert isinstance(data['reputacion'], (int, float))
        assert isinstance(data['reputacion_bayesiana'], float)
        assert data['metricas_reputacion']['cantidad'] == 1
        assert data['metricas_reputacion']['promedio_simple_exacto'] == '4'
    else:
        html = r_dev.content.decode()
        assert 'Reputación bayesiana:' in html
        assert 'Promedio simple:' in html
        assert 'Cantidad: 1' in html


def test_dashboards_rankings_postulaciones_y_reportes_separan_reputacion(
    client, admin_user, empresa_user, desarrollador_user,
):
    """RF 5.3.1: dashboard dev (0 y >0 val.), rankings admin, postulaciones y reportes CSV/HTML."""
    from postulaciones.models import Postulacion

    # 1. Dashboard dev con 0 valoraciones: no presenta 5.0 como mérito personal.
    client.force_login(desarrollador_user)
    r_cero = client.get(reverse('dashboard_desarrollador'))
    assert r_cero.status_code == 200
    assert r_cero.context['metricas_reputacion']['referencia_inicial'] is True
    assert 'Ref. inicial (0 val.)' in r_cero.content.decode()

    # Agregar valoraciones reales en ambas cohortes.
    valorar(empresa_user, desarrollador_user, 5, 'desarrollador')
    valorar(empresa_user, desarrollador_user, 5, 'empresa')
    proyecto_abierto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Proyecto Postulación Rep', descripcion='Desc',
        tipo_solucion='sitio_web', estado='publicado', vacantes=2,
    )
    Postulacion.objects.create(
        proyecto=proyecto_abierto, desarrollador=desarrollador_user,
        mensaje='Carta RF 5.3.1', estado='pendiente',
    )

    # 2. Dashboard dev con valoración real.
    r_dev = client.get(reverse('dashboard_desarrollador'))
    assert r_dev.status_code == 200
    assert r_dev.context['metricas_reputacion']['cantidad'] == 1
    assert 'Simple: 5' in r_dev.content.decode()

    # 3. Postulaciones recibidas por empresa.
    client.force_login(empresa_user)
    r_post = client.get(reverse('ver_postulaciones_empresa', args=[proyecto_abierto.pk]))
    assert r_post.status_code == 200
    assert 'Bayes:' in r_post.content.decode()

    # 4. Rankings en dashboard admin y reportes CSV + vista impresión.
    client.force_login(admin_user)
    r_adm = client.get(reverse('dashboard_admin'))
    assert r_adm.status_code == 200
    assert 'Bayes:' in r_adm.content.decode()
    assert len(r_adm.context['ranking_talento']) >= 1
    assert r_adm.context['ranking_talento'][0][4]['cantidad'] == 1
    assert len(r_adm.context['ranking_empresas']) >= 1
    assert r_adm.context['ranking_empresas'][0][5]['cantidad'] == 1

    r_csv_apr = client.get(reverse('reporte_aprendices_csv'))
    assert r_csv_apr.status_code == 200
    assert 'Reputación Bayesiana,Cantidad Valoraciones' in r_csv_apr.content.decode()

    r_csv_emp = client.get(reverse('reporte_empresas_csv'))
    assert r_csv_emp.status_code == 200
    assert 'Reputación Bayesiana,Cantidad Valoraciones' in r_csv_emp.content.decode()

    r_imp = client.get(reverse('reporte_vista_impresion'))
    assert r_imp.status_code == 200
    html_imp = r_imp.content.decode()
    assert 'Reputación Bayesiana' in html_imp
    assert 'Promedio Simple' in html_imp
