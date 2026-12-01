"""RF 2.2.1, 3.1.1 y 3.2.1: estados exactos, filtros y cupo mixto."""
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from avances.models import Avance
from contrataciones.models import Contratacion, ContratoDigital
from notificaciones.models import Notificacion
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto


def _proyecto(empresa, titulo, **kwargs):
    datos = dict(empresa=empresa, titulo=titulo, descripcion='Centinela',
                 tipo_solucion='sitio_web', prioridad='alta', estado='publicado', vacantes=5)
    datos.update(kwargs)
    return Proyecto.objects.create(**datos)


@pytest.mark.parametrize('canal', ['html', 'json', 'htmx'])
def test_filtro_prioridad_y_tipo_interseccion_con_estados_y_cupo(
    client, empresa_user, desarrollador_user, canal,
):
    esperados = [_proyecto(empresa_user, 'Coincide ' + estado, estado=estado)
                 for estado in ('publicado', 'en_desarrollo')]
    _proyecto(empresa_user, 'Solo prioridad', tipo_solucion='aplicacion_movil')
    _proyecto(empresa_user, 'Solo tipo', prioridad='baja')
    for estado, _ in Proyecto.ESTADO:
        if estado not in ('publicado', 'en_desarrollo'):
            _proyecto(empresa_user, 'No disponible ' + estado, estado=estado)
    _proyecto(empresa_user, 'Vencido', fecha_limite=timezone.localdate() - timezone.timedelta(days=1))
    ocupado = _proyecto(empresa_user, 'Sin cupo contrato', vacantes=1)
    Contratacion.objects.create(proyecto=ocupado, empresa=empresa_user,
                               desarrollador=desarrollador_user, estado='activa')
    reservado = _proyecto(empresa_user, 'Sin cupo negociación', vacantes=1)
    Postulacion.objects.create(proyecto=reservado, desarrollador=desarrollador_user,
                              estado='en_negociacion', mensaje='Reserva')
    client.force_login(desarrollador_user)
    headers = {'HTTP_ACCEPT': 'application/json'} if canal == 'json' else (
        {'HTTP_HX_REQUEST': 'true'} if canal == 'htmx' else {})
    r = client.get(reverse('listar_proyectos'), {'tipo': 'sitio_web', 'prioridad': 'alta'}, **headers)
    assert r.status_code == 200
    filas = r.json()['proyectos'] if canal == 'json' else r.context['proyectos']
    assert {p['id'] for p in filas} == {p.pk for p in esperados}
    assert all(p['tipo_solucion'] == 'sitio_web' and p['prioridad'] == 'alta' for p in filas)
    if canal == 'json':
        assert r.json()['total_proyectos'] == 2
    if canal == 'htmx':
        assert 'tipo=sitio_web' in r['HX-Replace-Url']
        assert 'prioridad=alta' in r['HX-Replace-Url']


@pytest.mark.parametrize('canal', ['json', 'htmx', 'html'])
def test_limite_tres_mezcla_contrato_pendiente_negociacion_sin_efectos(
    client, empresa_user, desarrollador_user, canal,
):
    contrato = _proyecto(empresa_user, 'Contrato activo', estado='en_desarrollo')
    Contratacion.objects.create(proyecto=contrato, empresa=empresa_user,
                               desarrollador=desarrollador_user, estado='activa')
    pendiente = _proyecto(empresa_user, 'Postulación pendiente')
    Postulacion.objects.create(proyecto=pendiente, desarrollador=desarrollador_user,
                              estado='pendiente', mensaje='Carta pendiente')
    objetivo = _proyecto(empresa_user, 'Tercer compromiso')
    cuarto = _proyecto(empresa_user, 'Cuarto rechazado')
    # Históricos no consumen plaza; otro desarrollador tampoco.
    from proyectos.models import Valoracion

    historico = _proyecto(empresa_user, 'Contrato histórico', estado='finalizado')
    Contratacion.objects.create(proyecto=historico, empresa=empresa_user,
                               desarrollador=desarrollador_user, estado='finalizada')
    Valoracion.objects.create(proyecto=historico, empresa=empresa_user,
                              desarrollador=desarrollador_user, puntuacion=5,
                              rol_evaluador='empresa', comentario='Excelente cierre.')
    Valoracion.objects.create(proyecto=historico, empresa=empresa_user,
                              desarrollador=desarrollador_user, puntuacion=5,
                              rol_evaluador='desarrollador', comentario='Buena empresa.')
    rechazado = _proyecto(empresa_user, 'Postulación rechazada')
    Postulacion.objects.create(proyecto=rechazado, desarrollador=desarrollador_user,
                              estado='rechazada', mensaje='Histórica')
    ajeno = get_user_model().objects.create_user(username='limite_ajeno',
        email='limite_ajeno@test.jobdevs', nombre='Ajeno', rol='desarrollador', estado='activo')
    Postulacion.objects.create(proyecto=cuarto, desarrollador=ajeno,
                              estado='pendiente', mensaje='Ajena')
    client.force_login(desarrollador_user)
    headers = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'} if canal == 'json' else (
        {'HTTP_HX_REQUEST': 'true'} if canal == 'htmx' else {})
    r = client.post(reverse('postularse_a_proyecto', args=[objetivo.pk]), {
        'carta': 'Mi carta profesional', 'experiencia': 'Django', 'link': 'https://example.test/perfil',
    }, **headers)
    assert r.status_code == (302 if canal == 'html' else 200)
    tercera = Postulacion.objects.get(proyecto=objetivo, desarrollador=desarrollador_user)
    assert tercera.estado == 'pendiente'
    assert 'Mi carta profesional' in tercera.mensaje
    # Transición real: la empresa inicia negociación y conserva el tercer compromiso.
    client.force_login(empresa_user)
    client.post(reverse('iniciar_negociacion', args=[tercera.pk]))
    tercera.refresh_from_db()
    assert tercera.estado == 'en_negociacion'
    client.force_login(desarrollador_user)
    antes = {
        'postulaciones': list(Postulacion.objects.order_by('pk').values()),
        'contratos': list(Contratacion.objects.order_by('pk').values()),
        'notificaciones': list(Notificacion.objects.order_by('pk').values()),
        'proyectos': list(Proyecto.objects.order_by('pk').values()),
    }
    r = client.post(reverse('postularse_a_proyecto', args=[cuarto.pk]), {
        'carta': 'Cuarta carta válida',
    }, **headers)
    assert r.status_code == (302 if canal == 'html' else 409)
    despues = {
        'postulaciones': list(Postulacion.objects.order_by('pk').values()),
        'contratos': list(Contratacion.objects.order_by('pk').values()),
        'notificaciones': list(Notificacion.objects.order_by('pk').values()),
        'proyectos': list(Proyecto.objects.order_by('pk').values()),
    }
    assert despues == antes
    assert not Postulacion.objects.filter(proyecto=cuarto, desarrollador=desarrollador_user).exists()
    if canal == 'json':
        assert r.json()['ok'] is False
        assert '3 postulaciones o proyectos activos' in r.json()['mensaje']


def test_empresa_union_exacta_todos_estados_sin_proyectos_hitos_avances_ajenos(
    client, empresa_user, desarrollador_user,
):
    otra = get_user_model().objects.create_user(username='empresa_aislamiento_rf',
        email='otra@test.jobdevs', nombre='Empresa ajena centinela', rol='empresa', estado='activo')
    propios, ajenos = {}, {}
    hitos_propios, avances_propios = {}, {}
    for empresa, mapa, prefijo in ((empresa_user, propios, 'Propio'), (otra, ajenos, 'Ajeno')):
        for estado, _ in Proyecto.ESTADO:
            p = _proyecto(empresa, f'{prefijo} {estado}', estado=estado)
            mapa[estado] = p
            h = Entregable.objects.create(proyecto=p, titulo=f'{prefijo} hito {estado}')
            a = Avance.objects.create(proyecto=p, entregable=h, desarrollador=desarrollador_user,
                                     descripcion=f'{prefijo} avance {estado}', estado='pendiente')
            Postulacion.objects.create(proyecto=p, desarrollador=desarrollador_user,
                                      mensaje=f'{prefijo} carta {estado}', estado='pendiente')
            # Entregable.save() devuelve en_revision a en_desarrollo al crear
            # un pendiente. Restaurar el estado de la matriz de lectura después
            # de sembrar el hito: no estamos probando esa transición aquí.
            p.estado = estado
            p.save(update_fields=['estado'])
            if empresa == empresa_user:
                hitos_propios[estado], avances_propios[estado] = h, a
    client.force_login(empresa_user)
    r = client.get(reverse('dashboard_empresa'))
    assert r.status_code == 200
    c = r.context
    ofertas = {p.pk for p in c['mis_ofertas']}
    activos = {p['proyecto_id'] for p in c['en_desarrollo_v']}
    historia = {p.pk for p in c['historial_inactivos']}
    assert ofertas == {propios['publicado'].pk}
    assert activos == {propios[e].pk for e in ('en_desarrollo', 'en_revision')}
    assert historia == {propios[e].pk for e in ('finalizado', 'rechazado', 'inactivo', 'en_disputa')}
    assert ofertas | activos | historia == {p.pk for p in propios.values()}
    assert not (ofertas & activos or ofertas & historia or activos & historia)
    assert c['historial_inactivos_count'] == 4
    assert c['historial_por_estado'] == {e: 1 for e in ('finalizado', 'rechazado', 'inactivo', 'en_disputa')}
    assert c['total_proyectos'] == 1  # Este contador cuenta ofertas, no toda la unión.
    assert c['proyectos_activos'] == 1
    assert c['total_postulaciones'] == 2
    assert c['total_avances_pendientes'] == 2
    assert {p['id'] for p in c['avances_pendientes_revision']} == {
        avances_propios[e].pk for e in ('en_desarrollo', 'en_revision')}
    for fila in c['en_desarrollo_v']:
        estado = fila['estado']
        assert {h['id'] for h in fila['lista_hitos']} == {hitos_propios[estado].pk}
        assert fila['avance_pendiente']['id'] == avances_propios[estado].pk
    html = r.content.decode()
    assert all(p.titulo not in html for p in ajenos.values())
    for estado, proyecto in propios.items():
        assert proyecto.titulo in html
        # El historial sigue filtrable, pero sus contadores resumen no cambian.
        if estado in ('finalizado', 'rechazado', 'inactivo', 'en_disputa'):
            filtrada = client.get(reverse('dashboard_empresa'), {'historial_estado': estado})
            assert {p.pk for p in filtrada.context['historial_inactivos']} == {proyecto.pk}
            assert filtrada.context['historial_por_estado'] == c['historial_por_estado']


@pytest.mark.parametrize('estado', ['suspendido', 'inactivo'])
def test_cuenta_no_activa_no_crea_postulacion(client, empresa_user, desarrollador_user, estado):
    objetivo = _proyecto(empresa_user, 'No admitir cuenta no activa')
    desarrollador_user.estado = estado
    desarrollador_user.save(update_fields=['estado'])
    client.force_login(desarrollador_user)
    antes = list(Notificacion.objects.order_by('pk').values())
    r = client.post(reverse('postularse_a_proyecto', args=[objetivo.pk]), {
        'carta': 'Carta válida que no debe aceptarse',
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert r.status_code in (302, 403)
    assert not Postulacion.objects.filter(proyecto=objetivo, desarrollador=desarrollador_user).exists()
    assert list(Notificacion.objects.order_by('pk').values()) == antes


def test_rf_321_criterio_f_mensaje_y_perfil_vigente_congelado_en_primera_firma(
    client, empresa_user, desarrollador_user,
):
    """RF 3.2.1 (criterio F): mensaje de presentación y perfil profesional sin CV obligatorio,
    visible en postulaciones y congelado en el contrato al emitir la primera firma.
    """
    perfil = desarrollador_user.perfil_desarrollador
    perfil.programa_formacion = 'ADSO Vigente'
    perfil.ficha = '2900111'
    perfil.habilidades = 'Django, PostgreSQL, HTMX'
    perfil.portafolio_url = 'https://portafolio.example.test/dev'
    perfil.save()

    objetivo = _proyecto(empresa_user, 'Proyecto Criterio F')
    client.force_login(desarrollador_user)
    # Sin adjuntar CV ni archivos: solo carta de presentación + experiencia opcional.
    r = client.post(reverse('postularse_a_proyecto', args=[objetivo.pk]), {
        'carta': 'Presentación técnica para RF 3.2.1 criterio F',
        'experiencia': '2 años en Django',
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert r.status_code == 200
    assert r.json()['ok'] is True

    postulacion = Postulacion.objects.get(proyecto=objetivo, desarrollador=desarrollador_user)
    assert 'Presentación técnica para RF 3.2.1 criterio F' in postulacion.mensaje
    assert '2 años en Django' in postulacion.mensaje

    # La empresa ve el mensaje y el perfil vigente enlazado en la lista de postulaciones.
    client.force_login(empresa_user)
    lista = client.get(reverse('ver_postulaciones_empresa', args=[objetivo.pk]))
    assert lista.status_code == 200
    html_lista = lista.content.decode()
    assert 'Presentación técnica para RF 3.2.1 criterio F' in html_lista
    assert 'ADSO Vigente' in html_lista
    assert reverse('detalle_desarrollador', args=[desarrollador_user.pk]) in html_lista

    # Al iniciar negociación, antes de la primera firma el contrato refleja el perfil vivo.
    neg = client.post(reverse('iniciar_negociacion', args=[postulacion.pk]))
    assert neg.status_code in (200, 302)
    contrato = ContratoDigital.objects.get(postulacion=postulacion)
    assert contrato.perfil_profesional is None
    vista_previa = contrato.obtener_perfil_profesional()
    assert vista_previa['programa_formacion'] == 'ADSO Vigente'
    assert vista_previa['habilidades'] == 'Django, PostgreSQL, HTMX'
    assert 'Presentación técnica para RF 3.2.1 criterio F' in vista_previa['mensaje_postulacion']

    # Al emitir la primera firma, se congela el snapshot en el contrato.
    firma = client.post(reverse('firmar_contrato_digital', args=[contrato.pk]), {
        'acepta_terminos': '1',
    })
    assert firma.status_code in (200, 302)
    contrato.refresh_from_db()
    assert contrato.firmado_empresa is True
    assert contrato.perfil_profesional is not None
    assert contrato.perfil_profesional['programa_formacion'] == 'ADSO Vigente'
    assert contrato.perfil_profesional['ficha'] == '2900111'
    assert contrato.perfil_profesional['habilidades'] == 'Django, PostgreSQL, HTMX'
    assert contrato.perfil_profesional['postulacion_id'] == postulacion.pk

    # Editar el perfil después de la primera firma NO altera el snapshot congelado.
    perfil.programa_formacion = 'Otro Programa Posterior'
    perfil.habilidades = 'Rust'
    perfil.save()
    contrato.refresh_from_db()
    assert contrato.obtener_perfil_profesional()['programa_formacion'] == 'ADSO Vigente'
    assert contrato.obtener_perfil_profesional()['habilidades'] == 'Django, PostgreSQL, HTMX'
