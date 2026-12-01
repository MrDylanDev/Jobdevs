"""RF 1.1.3 / 1.2.3: sentinelas reales por empresa y desarrollador.

Cliente Django, no aceptación visual ni navegador. No modifica aplicación.
"""
import json

import pytest
from django.urls import reverse

from avances.models import Avance
from contrataciones.models import Contratacion, ContratoDigital
from notificaciones.models import Notificacion
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Equipo, Proyecto
from usuarios.models import Usuario

pytestmark = pytest.mark.django_db


def actor(nombre, rol):
    return Usuario.objects.create_user(
        username=nombre, nombre=nombre, email=f'{nombre}@rf.invalid', rol=rol,
        estado='activo',
    )


def proyecto(empresa, titulo, estado):
    return Proyecto.objects.create(empresa=empresa, titulo=titulo,
                                   descripcion=titulo, estado=estado, tipo_solucion='sitio_web')


@pytest.mark.parametrize('indice', [0, 1])
def test_rf_113_empresa_aisla_listas_contadores_hitos_y_avances(client, indice):
    """Los dos tenants tienen iguales estados pero IDs, títulos y volúmenes distintos."""
    tenants = []
    for n in range(2):
        empresa = actor(f'empresa_centinela_{n}', 'empresa')
        devs = [actor(f'candidato_{n}_{i}', 'desarrollador') for i in range(3 + n)]
        estados = ['publicado', 'en_desarrollo', 'finalizado', 'inactivo', 'rechazado', 'en_disputa']
        ps = {s: proyecto(empresa, f'CENTINELA_{n}_{s}', s) for s in estados}
        posts = []
        for s in ['publicado', 'en_desarrollo']:
            for dev in devs:
                posts.append(Postulacion.objects.create(proyecto=ps[s], desarrollador=dev, estado='pendiente'))
        contrato = Contratacion.objects.create(proyecto=ps['en_desarrollo'], empresa=empresa,
                                               desarrollador=devs[0], estado='activa')
        hs = [Entregable.objects.create(proyecto=ps['en_desarrollo'], titulo=f'HITO_{n}_{i}',
                                        estado='completado' if i == 0 else 'pendiente')
              for i in range(3 + n)]
        avance = Avance.objects.create(proyecto=ps['en_desarrollo'], desarrollador=devs[0],
                                       entregable=hs[1], descripcion=f'AVANCE_PRIVADO_{n}')
        ContratoDigital.objects.create(postulacion=posts[0], monto=250,
                                       estado='pendiente_firma')
        aceptada = posts.pop(len(devs))
        aceptada.estado = 'aceptada'
        aceptada.save(update_fields=['estado'])
        ContratoDigital.objects.create(postulacion=aceptada, contratacion=contrato,
                                       monto=1000 + n * 700, estado='firmado',
                                       firmado_empresa=True, firmado_desarrollador=True)
        Notificacion.objects.create(usuario=empresa, mensaje=f'NOTIFICACION_PRIVADA_{n}')
        tenants.append((empresa, ps, posts, contrato, hs, avance))
    empresa, ps, posts, contrato, hs, avance = tenants[indice]
    client.force_login(empresa)
    response = client.get(reverse('dashboard_empresa'))
    assert response.status_code == 200
    c = response.context
    assert {p.id for p in c['mis_ofertas']} == {ps['publicado'].id}
    assert {p['proyecto_id'] for p in c['en_desarrollo_v']} == {ps['en_desarrollo'].id}
    assert {p.id for p in c['historial_inactivos']} == {
        ps[s].id for s in ['finalizado', 'inactivo', 'rechazado', 'en_disputa']}
    assert {p.id for p in c['postulaciones_pendientes']} == {p.id for p in posts}
    assert {x.id for x in c['colaboradores_activos']} == {contrato.id}
    assert c['total_proyectos'] == 1
    assert c['proyectos_activos'] == 1
    assert c['total_postulaciones'] == len(posts)
    assert c['total_contratados'] == 1
    assert c['hitos_completados_total'] == 1
    assert c['hitos_totales_total'] == len(hs)
    assert c['total_avances_pendientes'] == 1
    digitales = list(c['mis_contratos_digitales'])
    assert len(digitales) == 2
    assert {d.postulacion_id for d in digitales if d.estado == 'pendiente_firma'} == {posts[0].id}
    assert {d.contratacion_id for d in digitales if d.estado == 'firmado'} == {contrato.id}
    assert c['contratos_pendientes_firma_count'] == 1
    assert c['presupuesto_total_comprometido'] == 1000 + indice * 700
    assert c['notificaciones_pendientes_count'] == 1
    assert {n['mensaje'] for n in c['notificaciones']} == {f'NOTIFICACION_PRIVADA_{indice}'}
    assert {a['id'] for a in c['avances_pendientes_revision']} == {avance.id}
    fila = c['en_desarrollo_v'][0]
    assert fila['hitos_completados'] == 1
    assert fila['hitos_totales'] == len(hs)
    assert {h['id'] for h in fila['lista_hitos']} == {h.id for h in hs}
    assert c['proyectos_roadmap'][0]['porcentaje'] == round(100 / len(hs))
    series = json.loads(c['inicio_activity_json'])
    assert series['postulaciones']['total_30d'] == len(posts) + 1
    assert series['avances']['total_30d'] == 1
    assert series['hitos']['total_30d'] == 1
    html = response.content.decode()
    otro = 1 - indice
    assert f'CENTINELA_{otro}_' not in html
    assert f'AVANCE_PRIVADO_{otro}' not in html
    assert f'HITO_{otro}_' not in html
    assert f'NOTIFICACION_PRIVADA_{otro}' not in html
    assert {p.id for p in c['historial']} == {ps['finalizado'].id}
    oferta, = c['mis_ofertas']
    assert oferta.num_candidatos == 3 + indice
    assert oferta.num_pendientes == 3 + indice
    # El detalle que abre el panel tampoco permite leer candidatos ajenos.
    for estado in ['publicado', 'en_desarrollo']:
        candidatos = client.get(reverse('ver_postulaciones_empresa', args=[ps[estado].id]))
        assert candidatos.status_code == 200
        assert {p['id'] for p in candidatos.context['postulaciones']} == {
            p.id for p in posts if p.proyecto_id == ps[estado].id}
        assert f'candidato_{otro}_' not in candidatos.content.decode()
        ajeno = client.get(reverse('ver_postulaciones_empresa', args=[tenants[otro][1][estado].id]))
        assert ajeno.status_code == 404
        assert f'candidato_{otro}_' not in ajeno.content.decode()


@pytest.mark.parametrize('indice', [0, 1])
def test_rf_123_dev_aisla_contratos_postulaciones_progreso_y_series(client, indice):
    empresa = actor('empresa_dev_centinela', 'empresa')
    datos = []
    for n in range(2):
        dev = actor(f'dev_centinela_{n}', 'desarrollador')
        contratos = {}
        for estado, pestado in [('activa', 'en_desarrollo'), ('en_disputa', 'en_disputa'),
                                ('finalizada', 'finalizado'), ('cancelada', 'inactivo')]:
            p = proyecto(empresa, f'DEV_{n}_{estado}', pestado)
            contratos[estado] = Contratacion.objects.create(proyecto=p, desarrollador=dev,
                                                           empresa=empresa, estado=estado)
        p = contratos['activa'].proyecto
        equipo = Equipo.objects.create(proyecto=p, nombre=f'Equipo_{n}')
        equipo.miembros.add(dev)
        hs = [Entregable.objects.create(proyecto=p, titulo=f'HITO_DEV_{n}_{i}', desarrollador=dev,
                                        estado='completado' if i == 0 else 'pendiente')
              for i in range(3 + n)]
        Avance.objects.create(proyecto=p, desarrollador=dev, entregable=hs[1], descripcion=f'AVANCE_DEV_{n}')
        posts = {}
        for estado in ['pendiente', 'en_negociacion', 'rechazada']:
            pp = proyecto(empresa, f'POST_DEV_{n}_{estado}', 'publicado')
            posts[estado] = Postulacion.objects.create(proyecto=pp, desarrollador=dev, estado=estado)
        ContratoDigital.objects.create(postulacion=posts['en_negociacion'], monto=900 + n * 100,
                                       estado='pendiente_firma')
        Notificacion.objects.create(usuario=dev, mensaje=f'NOTIFICACION_DEV_{n}')
        datos.append((dev, contratos, hs, posts))
    dev, contratos, hs, posts = datos[indice]
    client.force_login(dev)
    r = client.get(reverse('dashboard_desarrollador'))
    assert r.status_code == 200
    c = r.context
    assert {x.id for x in c['contratos_vigentes']} == {contratos[s].id for s in ['activa', 'en_disputa']}
    assert {x.id for x in c['contratos_historial']} == {contratos[s].id for s in ['finalizada', 'cancelada']}
    assert {x.id for x in c['postulaciones_vigentes']} == {posts[s].id for s in ['pendiente', 'en_negociacion']}
    assert {x.id for x in c['postulaciones_historial']} == {posts['rechazada'].id}
    assert {x.id for x in c['mis_postulaciones']} == {p.id for p in posts.values()}
    assert c['proyectos_activos_count'] == 1
    assert c['proyectos_completados'] == 1
    assert c['postulaciones_vigentes_count'] == 2
    assert c['postulaciones_revision_count'] == 1
    assert c['postulaciones_historial_count'] == 1
    assert c['postulaciones_negociacion_count'] == 1
    assert c['hitos_pendientes_count'] == len(hs) - 1
    assert {d.postulacion_id for d in c['mis_contratos_digitales']} == {posts['en_negociacion'].id}
    assert c['total_contratos_digitales'] == 1
    assert c['contratos_pendientes_firma_count'] == 1
    assert c['presupuesto_total_dev'] == 900 + indice * 100
    assert c['notificaciones_pendientes_count'] == 1
    assert {n['mensaje'] for n in c['notificaciones']} == {f'NOTIFICACION_DEV_{indice}'}
    filas = c['mis_proyectos_activos_v']
    assert {x['proyecto_id'] for x in filas} == {contratos['activa'].proyecto_id}
    assert filas[0]['hitos_completados'] == 1
    assert filas[0]['hitos_totales'] == len(hs)
    assert filas[0]['porcentaje_avance'] == int(100 / len(hs))
    assert {h['titulo'] for h in filas[0]['hitos']} == {h.titulo for h in hs}
    serie = json.loads(c['serie_actividad_json'])
    assert sum(p['postulaciones'] for p in serie) == 3
    assert sum(p['hitos'] for p in serie) == 1
    # Explorar es intencionadamente global; no se exige ocultar allí oportunidades.
    assert all(f'DEV_{1-indice}_' not in str(x) for x in filas)


def test_rf_123_progreso_no_duplica_hitos_con_dos_equipos(client):
    empresa = actor('empresa_doble_equipo', 'empresa')
    dev = actor('dev_doble_equipo', 'desarrollador')
    p = proyecto(empresa, 'Progreso con dos equipos', 'en_desarrollo')
    Contratacion.objects.create(proyecto=p, empresa=empresa, desarrollador=dev, estado='activa')
    for i in range(2):
        equipo = Equipo.objects.create(proyecto=p, nombre=f'Equipo duplicador {i}')
        equipo.miembros.add(dev)
    Entregable.objects.create(proyecto=p, titulo='Completado unico', estado='completado')
    Entregable.objects.create(proyecto=p, titulo='Pendiente unico', estado='pendiente')
    client.force_login(dev)
    r = client.get(reverse('dashboard_desarrollador'))
    assert r.status_code == 200
    fila, = r.context['mis_proyectos_activos_v']
    assert (fila['hitos_completados'], fila['hitos_totales']) == (1, 2)
    assert fila['porcentaje_avance'] == 50
