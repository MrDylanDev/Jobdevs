"""Auditoría operativa focalizada; los fallos son evidencia, no xfail.

RF 10.1.1:E / 5.1.1:E: el estado global no se reemplaza por el
estado de una contratación. No se establece política de resolución multidev.
"""
import json

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from avances.models import Avance
from contrataciones.models import Contratacion
from disputas.services import abrir_disputa
from mensajes.models import Mensaje
from notificaciones.models import Notificacion
from proyectos.models import Entregable, Equipo, Proyecto


@pytest.fixture
def escenario(empresa_user, desarrollador_user):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Operaciones centinela', descripcion='D',
        tipo_solucion='sitio_web', estado='en_desarrollo', vacantes=3,
    )
    devs = [desarrollador_user]
    for n in range(2):
        devs.append(get_user_model().objects.create_user(
            username=f'operaciones_dev_{n}', nombre=f'Dev {n}',
            email=f'operaciones{n}@test.jobdevs', rol='desarrollador', estado='activo',
        ))
    contratos = [Contratacion.objects.create(
        proyecto=proyecto, empresa=empresa_user, desarrollador=dev, estado='activa',
    ) for dev in devs]
    equipo = Equipo.objects.create(proyecto=proyecto, nombre='Equipo conservado')
    equipo.miembros.set(devs)
    hito = Entregable.objects.create(proyecto=proyecto, equipo=equipo, titulo='Hito conservado')
    avance = Avance.objects.create(
        proyecto=proyecto, desarrollador=devs[0], entregable=hito,
        descripcion='Avance histórico pendiente', estado='pendiente',
    )
    return proyecto, devs, contratos, equipo, hito, avance


def _estado(escenario):
    proyecto = escenario[0]
    return {
        'proyecto': list(Proyecto.objects.filter(pk=proyecto.pk).values()),
        'hitos': list(proyecto.entregables.order_by('pk').values()),
        'equipos': list(proyecto.equipos.order_by('pk').values()),
        'miembros': list(Equipo.miembros.through.objects.filter(
            equipo__proyecto=proyecto).order_by('pk').values()),
        'avances': list(Avance.objects.filter(proyecto=proyecto).order_by('pk').values()),
        'contratos': list(proyecto.contrataciones.order_by('pk').values()),
        'historial': list(proyecto.historial_estados.order_by('pk').values()),
        'mensajes': list(Mensaje.objects.filter(proyecto=proyecto).order_by('pk').values()),
        'notificaciones': list(Notificacion.objects.order_by('pk').values()),
    }


def _congelar(escenario, estado, empresa):
    proyecto, _, contratos, _, _, _ = escenario
    if estado == 'en_disputa':
        abrir_disputa(
            proyecto, empresa, 'Hechos documentados para mediación. ' * 4,
            contratacion=contratos[0], evidencia_url='https://example.test/evidencia',
        )
    else:
        # Cierre histórico con un hito pendiente: debe conservarse, no borrarse.
        proyecto.estado = 'finalizado'
        proyecto.save(update_fields=['estado'])
        proyecto.contrataciones.update(estado='finalizada')
    proyecto.refresh_from_db()


@pytest.mark.parametrize('estado', ['en_disputa', 'finalizado'])
@pytest.mark.parametrize('canal', ['html', 'htmx'])
@pytest.mark.parametrize('operacion', [
    'crear_hito_general', 'crear_hito_equipo', 'crear_hito_individual',
    'eliminar_hito', 'crear_equipo', 'eliminar_equipo', 'registrar_avance', 'revisar_avance',
])
def test_barrera_operativa_sin_efectos_laterales(
    client, empresa_user, escenario, estado, canal, operacion,
):
    _congelar(escenario, estado, empresa_user)
    proyecto, devs, _, equipo, hito, avance = escenario
    client.force_login(devs[1] if operacion == 'registrar_avance' else empresa_user)
    antes = _estado(escenario)
    if operacion.startswith('crear_hito'):
        nombre, args = 'gestionar_hitos', [proyecto.pk]
        datos = {'titulo': 'No debe crearse', 'descripcion': 'D'}
        if operacion.endswith('equipo'):
            datos['equipo_id'] = equipo.pk
        if operacion.endswith('individual'):
            datos['desarrollador_id'] = devs[1].pk
    elif operacion == 'crear_equipo':
        nombre, args = 'gestionar_equipos', [proyecto.pk]
        datos = {'nombre': 'No crear', 'miembros': [devs[1].pk, devs[2].pk]}
    elif operacion == 'eliminar_equipo':
        nombre, args, datos = 'eliminar_equipo', [equipo.pk], {}
    elif operacion == 'eliminar_hito':
        nombre, args, datos = 'eliminar_hito', [hito.pk], {}
    elif operacion == 'registrar_avance':
        nombre, args = 'registrar_avance', [proyecto.pk]
        datos = {'entregable_id': hito.pk, 'descripcion': 'Trabajo no admisible'}
    else:
        nombre, args, datos = 'revisar_avance', [avance.pk], {'accion': 'aceptar'}
    headers = {'HTTP_HX_REQUEST': 'true'} if canal == 'htmx' else {}
    respuesta = client.post(reverse(nombre, args=args), datos, **headers)
    assert respuesta.status_code in (200, 302, 400, 403, 409)
    despues = _estado(escenario)
    cambios = {k: {'antes': antes[k], 'despues': despues[k]} for k in antes if antes[k] != despues[k]}
    assert cambios == {}, f'{estado}/{operacion}/{canal}: {cambios}'


@pytest.mark.parametrize('estado', ['finalizado', 'inactivo', 'rechazado'])
@pytest.mark.parametrize('canal', ['html', 'htmx'])
def test_equipo_no_se_crea_por_contratos_residuales_en_proyecto_no_operativo(
    client, empresa_user, escenario, estado, canal,
):
    proyecto, devs, *_ = escenario
    # El estado global manda incluso si quedan contratos activos históricos.
    proyecto.estado = estado
    proyecto.save(update_fields=['estado'])
    client.force_login(empresa_user)
    antes = _estado(escenario)
    headers = {'HTTP_HX_REQUEST': 'true'} if canal == 'htmx' else {}
    respuesta = client.post(reverse('gestionar_equipos', args=[proyecto.pk]), {
        'nombre': 'No crear por contratos residuales',
        'miembros': [devs[1].pk, devs[2].pk],
    }, **headers)
    assert respuesta.status_code == (200 if canal == 'htmx' else 302)
    if canal == 'htmx':
        toast = json.loads(respuesta['HX-Trigger'])['jobdevs:toast']
        assert toast['tipo'] == 'error'
        assert proyecto.get_estado_display().lower() in toast['mensaje']
    assert _estado(escenario) == antes


@pytest.mark.parametrize('canal', ['api', 'directo', 'grupal', 'redactar'])
@pytest.mark.parametrize('actor', ['empresa', 'desarrollador'])
def test_chat_cerrado_no_escribe_pero_conserva_historia(client, empresa_user, escenario, canal, actor):
    _congelar(escenario, 'finalizado', empresa_user)
    proyecto, devs, *_ = escenario
    emisor = empresa_user if actor == 'empresa' else devs[0]
    receptor = devs[0] if actor == 'empresa' else empresa_user
    historico = Mensaje.objects.create(
        proyecto=proyecto, remitente=emisor,
        receptor=None if canal == 'grupal' else receptor,
        contenido='Historia autorizada', leido=True,
    )
    client.force_login(emisor)
    antes = _estado(escenario)
    if canal == 'api':
        lectura = client.get(reverse('api_conversacion_proyecto', args=[receptor.pk, proyecto.pk]))
        assert lectura.status_code == 200
        assert lectura.json()['puede_escribir'] is False
        assert {m['id'] for m in lectura.json()['mensajes']} == {historico.pk}
        respuesta = client.post(reverse('api_enviar'), {
            'receptor_id': receptor.pk, 'proyecto_id': proyecto.pk, 'contenido': 'No escribir',
        }, content_type='application/json')
        assert respuesta.status_code == 400
    elif canal == 'redactar':
        lectura = client.get(reverse('ver_mensaje', args=[historico.pk]))
        assert lectura.status_code == 200
        assert b'Historia autorizada' in lectura.content
        respuesta = client.post(reverse('mensajeria_redactar'), {
            'receptor': receptor.pk, 'proyecto': proyecto.pk,
            'contenido': 'No escribir', 'titulo': 'Intento sobre cierre',
        })
        assert respuesta.status_code == 200
    else:
        url = reverse('sala_chat_grupal', args=[proyecto.pk]) if canal == 'grupal' else reverse(
            'sala_chat', args=[receptor.pk, proyecto.pk])
        lectura = client.get(url)
        assert lectura.status_code == 200
        assert b'Historia autorizada' in lectura.content
        respuesta = client.post(url, {'cuerpo': 'No escribir', 'contenido': 'No escribir'})
        assert respuesta.status_code in (200, 302)
    assert _estado(escenario) == antes


@pytest.mark.parametrize('estado', ['en_disputa', 'finalizado'])
@pytest.mark.parametrize('canal', ['html', 'htmx'])
def test_historial_hitos_equipos_cerrado_sigue_accesible(
    client, empresa_user, escenario, estado, canal,
):
    _congelar(escenario, estado, empresa_user)
    proyecto, _, _, equipo, hito, avance = escenario
    client.force_login(empresa_user)
    antes = _estado(escenario)
    headers = {'HTTP_HX_REQUEST': 'true'} if canal == 'htmx' else {}
    respuesta = client.get(reverse('gestionar_hitos', args=[proyecto.pk]), **headers)
    assert respuesta.status_code == 200
    assert {h.pk for h in respuesta.context['hitos']} == {hito.pk}
    assert {a.pk for a in respuesta.context['avances']} == {avance.pk}
    assert {e.pk for e in respuesta.context['equipos']} == {equipo.pk}
    assert _estado(escenario) == antes


@pytest.mark.parametrize('actor', ['empresa', 'desarrollador'])
def test_n29_apertura_disputa_registra_delta_actor_y_fecha(escenario, empresa_user, actor):
    proyecto, devs, contratos, *_ = escenario
    usuario = empresa_user if actor == 'empresa' else devs[0]
    inicio = timezone.now()
    abrir_disputa(proyecto, usuario, 'Antecedentes y hechos verificables. ' * 4,
                  contratacion=contratos[0], evidencia_url='https://example.test/prueba')
    registro = proyecto.historial_estados.get()
    assert (registro.estado_anterior, registro.estado_nuevo, registro.cambiado_por_id) == (
        'en_desarrollo', 'en_disputa', usuario.pk,
    )
    assert inicio <= registro.fecha <= timezone.now()


def test_n29_entrega_y_rechazo_registran_actor(client, empresa_user, escenario):
    proyecto, devs, _, _, hito, avance_centinela = escenario
    # M-03: liberar el hito del centinela previo para registrar la entrega real sin duplicar pendientes.
    avance_centinela.delete()
    client.force_login(devs[0])
    inicio = timezone.now()
    r = client.post(reverse('registrar_avance', args=[proyecto.pk]), {
        'entregable_id': hito.pk, 'descripcion': 'Entrega válida',
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert r.status_code == 200
    proyecto.refresh_from_db()
    assert proyecto.estado == 'en_revision'
    registro = proyecto.historial_estados.get()
    assert (registro.estado_anterior, registro.estado_nuevo, registro.cambiado_por_id) == (
        'en_desarrollo', 'en_revision', devs[0].pk,
    )
    assert inicio <= registro.fecha <= timezone.now()
    avance = Avance.objects.filter(proyecto=proyecto).latest('pk')
    client.force_login(empresa_user)
    client.post(reverse('revisar_avance', args=[avance.pk]), {
        'accion': 'rechazar', 'comentario': 'Requiere corrección',
    })
    proyecto.refresh_from_db()
    assert proyecto.estado == 'en_desarrollo'
    registro = proyecto.historial_estados.order_by('pk').last()
    assert (registro.estado_anterior, registro.estado_nuevo, registro.cambiado_por_id) == (
        'en_revision', 'en_desarrollo', empresa_user.pk,
    )
    assert inicio <= registro.fecha <= timezone.now()


def test_n29_aprobacion_ultimo_hito_cierra_con_actor(client, empresa_user, escenario):
    proyecto, devs, _, _, hito, avance_centinela = escenario
    avance_centinela.delete()
    client.force_login(devs[0])
    client.post(reverse('registrar_avance', args=[proyecto.pk]), {
        'entregable_id': hito.pk, 'descripcion': 'Entrega final',
    })
    avance = Avance.objects.filter(proyecto=proyecto).latest('pk')
    client.force_login(empresa_user)
    inicio = timezone.now()
    r = client.post(reverse('revisar_avance', args=[avance.pk]), {'accion': 'aceptar'})
    assert r.status_code == 302
    proyecto.refresh_from_db()
    hito.refresh_from_db()
    assert proyecto.estado == 'finalizado'
    assert hito.estado == 'completado'
    assert not proyecto.contrataciones.exclude(estado='finalizada').exists()
    registro = proyecto.historial_estados.order_by('pk').last()
    assert (registro.estado_anterior, registro.estado_nuevo, registro.cambiado_por_id) == (
        'en_revision', 'finalizado', empresa_user.pk,
    )
    assert inicio <= registro.fecha <= timezone.now()


@pytest.mark.parametrize('estado', [e for e, _ in Proyecto.ESTADO])
def test_otra_empresa_no_lee_ni_muta_hitos_equipos_en_ningun_estado(
    client, escenario, estado,
):
    proyecto, _, _, equipo, hito, _ = escenario
    proyecto.estado = estado
    proyecto.save(update_fields=['estado'])
    ajena = get_user_model().objects.create_user(
        username='otra_empresa_operaciones', email='otra_operaciones@test.jobdevs',
        nombre='Otra empresa', rol='empresa', estado='activo',
    )
    client.force_login(ajena)
    antes = _estado(escenario)
    for nombre in ('gestionar_hitos', 'gestionar_equipos'):
        assert client.get(reverse(nombre, args=[proyecto.pk])).status_code == 404
        assert client.post(reverse(nombre, args=[proyecto.pk]), {
            'titulo': 'Intrusión', 'nombre': 'Intrusión',
        }).status_code == 404
    assert client.post(reverse('eliminar_hito', args=[hito.pk])).status_code == 404
    assert client.post(reverse('eliminar_equipo', args=[equipo.pk])).status_code == 404
    assert _estado(escenario) == antes


@pytest.mark.parametrize('canal', ['api', 'directo', 'grupal', 'redactar'])
def test_chat_desarrollador_con_contrato_en_disputa_no_escribe(
    client, empresa_user, escenario, canal,
):
    # No se impone una política nueva sobre compañeros ni mensajes de mediación.
    _congelar(escenario, 'en_disputa', empresa_user)
    proyecto, devs, *_ = escenario
    client.force_login(devs[0])
    antes = _estado(escenario)
    if canal == 'api':
        r = client.post(reverse('api_enviar'), {
            'receptor_id': empresa_user.pk, 'proyecto_id': proyecto.pk, 'contenido': 'No escribir',
        }, content_type='application/json')
        assert r.status_code == 403
    elif canal == 'redactar':
        r = client.post(reverse('mensajeria_redactar'), {
            'receptor': empresa_user.pk, 'proyecto': proyecto.pk,
            'contenido': 'No escribir', 'titulo': 'No escribir',
        })
        assert r.status_code == 302
    else:
        url = reverse('sala_chat_grupal', args=[proyecto.pk]) if canal == 'grupal' else reverse(
            'sala_chat', args=[empresa_user.pk, proyecto.pk])
        r = client.post(url, {'contenido': 'No escribir', 'cuerpo': 'No escribir'})
        assert r.status_code == (302 if canal == 'grupal' else 403)
    assert _estado(escenario) == antes


def test_n29_sucesor_publicado_conserva_actor_admin(client, admin_user, empresa_user, escenario):
    _congelar(escenario, 'finalizado', empresa_user)
    proyecto = escenario[0]
    original = _estado(escenario)
    client.force_login(admin_user)
    inicio = timezone.now()
    r = client.post(reverse('admin_reactivar_proyecto', args=[proyecto.pk]))
    assert r.status_code == 302
    sucesor = proyecto.proyectos_sucesores.get()
    assert sucesor.estado == 'publicado'
    assert not sucesor.contrataciones.exists()
    # Las notificaciones nuevas corresponden al sucesor, no al proyecto cerrado.
    despues = _estado(escenario)
    assert {k: v for k, v in despues.items() if k != 'notificaciones'} == {
        k: v for k, v in original.items() if k != 'notificaciones'}
    registros = list(sucesor.historial_estados.all())
    assert len(registros) == 1, 'Sucesor publicado sin entrada inicial de estado/actor'
    registro = registros[0]
    assert registro.estado_anterior in (None, '')
    assert registro.estado_nuevo == 'publicado'
    assert registro.cambiado_por_id == admin_user.pk
    assert inicio <= registro.fecha <= timezone.now()


@pytest.mark.parametrize('canal', ['html', 'htmx'])
def test_equipo_no_se_borra_tras_cierre_real_con_hito_completado(
    client, empresa_user, escenario, canal,
):
    from proyectos.services import finalizar_proyecto

    proyecto, _, _, equipo, hito, _ = escenario
    hito.estado = 'completado'
    hito.save()
    finalizar_proyecto(proyecto.pk, empresa_user)
    client.force_login(empresa_user)
    antes = _estado(escenario)
    headers = {'HTTP_HX_REQUEST': 'true'} if canal == 'htmx' else {}
    r = client.post(reverse('eliminar_equipo', args=[equipo.pk]), **headers)
    assert r.status_code in (200, 302, 403, 409)
    despues = _estado(escenario)
    assert {k: v for k, v in despues.items() if antes[k] != v} == {}, (
        'Borrar equipo tras cierre real altera equipo, miembros y asignación del hito completado'
    )


def test_n29_alta_normal_y_retiro_registran_actor_y_fecha(client, empresa_user):
    """RF-N29: creación normal (None -> publicado) y retiro (publicado -> inactivo)."""
    client.force_login(empresa_user)
    hoy = timezone.localdate()
    inicio = timezone.now()
    r = client.post(reverse('crear_proyecto'), {
        'titulo': 'Proyecto Alta RF N29',
        'descripcion': 'Descripción de prueba para trazabilidad de estados.',
        'tipo_solucion': 'sitio_web',
        'prioridad': 'alta',
        'modalidad': 'remoto',
        'vacantes': '1',
        'fecha_limite': (hoy + timezone.timedelta(days=15)).isoformat(),
        'fecha_cumplimiento': (hoy + timezone.timedelta(days=45)).isoformat(),
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert r.status_code == 200
    proyecto = Proyecto.objects.get(pk=r.json()['proyecto_id'])
    alta = proyecto.historial_estados.get()
    assert (alta.estado_anterior, alta.estado_nuevo, alta.cambiado_por_id) == (
        None, 'publicado', empresa_user.pk,
    )
    assert inicio <= alta.fecha <= timezone.now()

    inicio_retiro = timezone.now()
    r_ret = client.post(reverse('desactivar_proyecto', args=[proyecto.pk]))
    assert r_ret.status_code in (200, 302)
    proyecto.refresh_from_db()
    assert proyecto.estado == 'inactivo'
    retiro = proyecto.historial_estados.order_by('pk').last()
    assert (retiro.estado_anterior, retiro.estado_nuevo, retiro.cambiado_por_id) == (
        'publicado', 'inactivo', empresa_user.pk,
    )
    assert inicio_retiro <= retiro.fecha <= timezone.now()


def test_n29_contratacion_y_cancelacion_bilateral_registran_actor_y_fecha(
    empresa_user, desarrollador_user,
):
    """RF-N29: contratación (publicado -> en_desarrollo) y cancelación bilateral (en_desarrollo -> publicado)."""
    from contrataciones.models import ContratoDigital
    from contrataciones.services import (
        resolver_solicitud_cancelacion,
        solicitar_cancelacion,
    )
    from contrataciones.views import activar_contratacion_formal
    from postulaciones.models import Postulacion

    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Proyecto Ciclo Contrato N29', descripcion='Desc',
        tipo_solucion='sitio_web', estado='publicado', vacantes=1,
    )
    post = Postulacion.objects.create(
        proyecto=proyecto, desarrollador=desarrollador_user, estado='en_negociacion',
    )
    contrato_dig = ContratoDigital.objects.create(
        postulacion=post, estado='pendiente_firma',
        firmado_empresa=True, firmado_desarrollador=True,
    )
    inicio = timezone.now()
    contratacion = activar_contratacion_formal(contrato_dig, empresa_user)
    proyecto.refresh_from_db()
    assert proyecto.estado == 'en_desarrollo'
    reg_inicio = proyecto.historial_estados.order_by('pk').last()
    assert (reg_inicio.estado_anterior, reg_inicio.estado_nuevo, reg_inicio.cambiado_por_id) == (
        'publicado', 'en_desarrollo', empresa_user.pk,
    )
    assert inicio <= reg_inicio.fecha <= timezone.now()

    solicitud = solicitar_cancelacion(
        contratacion.pk, empresa_user, 'acuerdo_mutuo',
        'Acuerdo bilateral documentado para concluir la colaboración sin conflicto.',
    )
    inicio_cancel = timezone.now()
    resolver_solicitud_cancelacion(solicitud.pk, desarrollador_user, True)
    proyecto.refresh_from_db()
    assert proyecto.estado == 'publicado'
    reg_cancel = proyecto.historial_estados.order_by('pk').last()
    assert (reg_cancel.estado_anterior, reg_cancel.estado_nuevo, reg_cancel.cambiado_por_id) == (
        'en_desarrollo', 'publicado', desarrollador_user.pk,
    )
    assert inicio_cancel <= reg_cancel.fecha <= timezone.now()


def test_n29_nuevo_hito_en_revision_registra_actor_empresa(client, empresa_user, escenario):
    """RF-N29: agregar un hito cuando el proyecto está en_revision registra actor empresa."""
    proyecto = escenario[0]
    proyecto.estado = 'en_revision'
    proyecto.save(update_fields=['estado'])
    client.force_login(empresa_user)
    inicio = timezone.now()
    r = client.post(reverse('gestionar_hitos', args=[proyecto.pk]), {
        'titulo': 'Hito adicional en revisión',
        'descripcion': 'Debe regresar el proyecto a en_desarrollo con actor.',
    })
    assert r.status_code in (200, 302)
    proyecto.refresh_from_db()
    assert proyecto.estado == 'en_desarrollo'
    reg = proyecto.historial_estados.order_by('pk').last()
    assert (reg.estado_anterior, reg.estado_nuevo, reg.cambiado_por_id) == (
        'en_revision', 'en_desarrollo', empresa_user.pk,
    )
    assert inicio <= reg.fecha <= timezone.now()


@pytest.mark.parametrize('resolucion,estado_esperado', [
    ('reanudar_proyecto', 'en_desarrollo'),
    ('cancelar_contrato', 'publicado'),
    ('sancionar_desarrollador', 'publicado'),
    ('sancionar_empresa', 'inactivo'),
])
def test_n29_todas_las_resoluciones_disputa_registran_actor_admin(
    admin_user, empresa_user, escenario, resolucion, estado_esperado,
):
    """RF-N29: las cuatro resoluciones de disputa registran transición con actor admin y fecha."""
    from disputas.services import resolver_disputa

    proyecto, devs, contratos, *_ = escenario
    disputa = abrir_disputa(
        proyecto, empresa_user, 'Hechos verificables para probar resolución N29. ' * 3,
        contratacion=contratos[0], evidencia_url='https://example.test/disputa-n29',
    )
    inicio = timezone.now()
    resolver_disputa(disputa, admin_user, resolucion, f'Dictamen fundado para {resolucion}.')
    proyecto.refresh_from_db()
    assert proyecto.estado == estado_esperado
    reg = proyecto.historial_estados.order_by('pk').last()
    assert (reg.estado_anterior, reg.estado_nuevo, reg.cambiado_por_id) == (
        'en_disputa', estado_esperado, admin_user.pk,
    )
    assert inicio <= reg.fecha <= timezone.now()


def test_rf_521_calificacion_mutua_obligatoria_bloquea_y_desbloquea_ambos_roles(
    client, empresa_user, desarrollador_user,
):
    """RF 5.2.1: con calificaciones pendientes en proyecto finalizado, se bloquean
    nuevas publicaciones/negociaciones de la empresa y nuevas postulaciones del dev
    hasta emitir las valoraciones mutuas.
    """
    from postulaciones.models import Postulacion
    from proyectos.models import Valoracion

    finalizado = Proyecto.objects.create(
        empresa=empresa_user, titulo='Proyecto Cerrado RF 521', descripcion='Desc',
        tipo_solucion='sitio_web', estado='finalizado', vacantes=1,
    )
    Contratacion.objects.create(
        proyecto=finalizado, empresa=empresa_user,
        desarrollador=desarrollador_user, estado='finalizada',
    )
    abierto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Proyecto Abierto RF 521', descripcion='Desc',
        tipo_solucion='sitio_web', estado='publicado', vacantes=2,
    )
    post_existente = Postulacion.objects.create(
        proyecto=abierto, desarrollador=desarrollador_user, estado='pendiente', mensaje='Hola',
    )
    hoy = timezone.localdate()

    # 1. Empresa bloqueada para publicar nuevo proyecto e iniciar negociación.
    client.force_login(empresa_user)
    r_pub = client.post(reverse('crear_proyecto'), {
        'titulo': 'Nuevo Proyecto Bloqueado',
        'descripcion': 'Debe bloquearse hasta calificar.',
        'tipo_solucion': 'sitio_web', 'prioridad': 'alta', 'modalidad': 'remoto', 'vacantes': '1',
        'fecha_limite': (hoy + timezone.timedelta(days=10)).isoformat(),
        'fecha_cumplimiento': (hoy + timezone.timedelta(days=30)).isoformat(),
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert r_pub.status_code == 400
    assert 'calificar' in r_pub.json()['mensaje'].lower()
    assert not Proyecto.objects.filter(titulo='Nuevo Proyecto Bloqueado').exists()

    client.post(reverse('iniciar_negociacion', args=[post_existente.pk]))
    post_existente.refresh_from_db()
    assert post_existente.estado == 'pendiente'

    # 2. Desarrollador bloqueado para postularse hasta calificar a la empresa.
    otro_abierto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Otra Oferta RF 521', descripcion='Desc',
        tipo_solucion='sitio_web', estado='publicado', vacantes=2,
    )
    client.force_login(desarrollador_user)
    r_post = client.post(reverse('postularse_a_proyecto', args=[otro_abierto.pk]), {
        'carta': 'Postulación bloqueada por calificación pendiente',
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert r_post.status_code == 409
    assert 'calificar' in r_post.json()['mensaje'].lower()
    assert not Postulacion.objects.filter(proyecto=otro_abierto, desarrollador=desarrollador_user).exists()

    # 3. Al emitir ambas calificaciones, ambos roles quedan desbloqueados.
    Valoracion.objects.create(
        proyecto=finalizado, empresa=empresa_user, desarrollador=desarrollador_user,
        puntuacion=5, rol_evaluador='empresa', comentario='Excelente entrega.',
    )
    Valoracion.objects.create(
        proyecto=finalizado, empresa=empresa_user, desarrollador=desarrollador_user,
        puntuacion=5, rol_evaluador='desarrollador', comentario='Buena comunicación.',
    )

    r_post_ok = client.post(reverse('postularse_a_proyecto', args=[otro_abierto.pk]), {
        'carta': 'Postulación tras calificar',
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert r_post_ok.status_code == 200
    assert r_post_ok.json()['ok'] is True

    client.force_login(empresa_user)
    r_pub_ok = client.post(reverse('crear_proyecto'), {
        'titulo': 'Nuevo Proyecto Desbloqueado',
        'descripcion': 'Ahora sí se permite publicar.',
        'tipo_solucion': 'sitio_web', 'prioridad': 'alta', 'modalidad': 'remoto', 'vacantes': '1',
        'fecha_limite': (hoy + timezone.timedelta(days=10)).isoformat(),
        'fecha_cumplimiento': (hoy + timezone.timedelta(days=30)).isoformat(),
    }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert r_pub_ok.status_code == 200
    assert Proyecto.objects.filter(titulo='Nuevo Proyecto Desbloqueado').exists()

    client.post(reverse('iniciar_negociacion', args=[post_existente.pk]))
    post_existente.refresh_from_db()
    assert post_existente.estado == 'en_negociacion'
