"""Cierre focalizado RF 7.1.2 y AD-RF-02; datos sintéticos únicamente."""
import json
from unittest.mock import patch

import pytest
from django.contrib.sessions.models import Session
from django.test import Client
from django.urls import reverse

from logs.models import LogAuditoria
from usuarios.models import PerfilDesarrollador, PerfilEmpresa, Usuario

pytestmark = pytest.mark.django_db


def actualizar(client, user, payload):
    return client.put(
        reverse('api_actualizar_usuario', args=[user.pk]),
        data=json.dumps(payload), content_type='application/json',
    )


def test_identidad_contacto_documento_auditados_sin_documento_completo(admin_client, admin_user, empresa_user):
    empresa_user.identificacion = '1234567890'
    empresa_user.save()
    anterior_nombre, anterior_email = empresa_user.nombre, empresa_user.email
    response = actualizar(admin_client, empresa_user, {
        'nombre': 'Nombre actualizado', 'email': 'contacto-nuevo@example.test',
        'identificacion': '9876543210', 'tipo_documento': 'cedula',
        'password': 'secreto-sintetico-no-registrar',
        'token_recuperacion': 'token-sintetico-no-registrar',
    })
    assert response.status_code == 200
    empresa_user.refresh_from_db()
    assert empresa_user.identificacion == '9876543210'
    log = LogAuditoria.objects.get(tabla_afectada='usuarios', registro_id=empresa_user.pk)
    assert log.usuario_id == admin_user.pk
    assert log.fecha_hora is not None
    assert f'nombre={anterior_nombre}' in log.valor_anterior
    assert f'email={anterior_email}' in log.valor_anterior
    assert 'nombre=Nombre actualizado' in log.valor_nuevo
    assert 'email=contacto-nuevo@example.test' in log.valor_nuevo
    assert 'identificacion=' in log.valor_anterior
    assert 'identificacion=' in log.valor_nuevo
    assert log.valor_anterior != log.valor_nuevo
    contenido = f'{log.accion} {log.valor_anterior} {log.valor_nuevo}'
    for prohibido in ('1234567890', '9876543210', 'secreto-sintetico-no-registrar', 'token-sintetico-no-registrar'):
        assert prohibido not in contenido


@pytest.mark.parametrize('rol', ['empresa', 'desarrollador'])
def test_no_administradores_no_mutan_cuenta_ni_auditoria(client, empresa_user, desarrollador_user, rol):
    actor = empresa_user if rol == 'empresa' else desarrollador_user
    target = desarrollador_user if rol == 'empresa' else empresa_user
    client.force_login(actor)
    anterior = Usuario.objects.filter(pk=target.pk).values().get()
    logs = LogAuditoria.objects.count()
    response = actualizar(client, target, {'nombre': 'Prohibido', 'estado': 'suspendido'})
    assert response.status_code == 403
    assert Usuario.objects.filter(pk=target.pk).values().get() == anterior
    assert LogAuditoria.objects.count() == logs


@pytest.mark.parametrize('propia', [True, False])
def test_administrador_no_edita_cuenta_propia_ni_otro_admin(admin_client, admin_user, propia):
    target = admin_user if propia else Usuario.objects.create_user(
        username='otro-admin-auditoria', email='otro-admin@example.test', rol='administrador',
    )
    sesion = Client()
    sesion.force_login(target)
    clave = sesion.session.session_key
    anterior = Usuario.objects.filter(pk=target.pk).values().get()
    logs = LogAuditoria.objects.count()
    response = actualizar(admin_client, target, {'nombre': 'Prohibido', 'estado': 'suspendido'})
    assert response.status_code == 403
    assert Usuario.objects.filter(pk=target.pk).values().get() == anterior
    assert Session.objects.filter(session_key=clave).exists()
    assert LogAuditoria.objects.count() == logs


@pytest.mark.parametrize(('campo', 'valor', 'status'), [
    ('identificacion', 'incorrecta', 400),
    ('identificacion', '1112223334', 400),
    ('email', 'correo-invalido', 400),
    ('email', 'duplicado@example.test', 409),
    ('rol', 'inexistente', 400),
    ('estado', 'inexistente', 400),
    ('nombre', None, 400),
])
def test_rechazo_preserva_cuenta_sesiones_y_auditoria(admin_client, empresa_user, campo, valor, status):
    Usuario.objects.create_user(
        username='duplicado-auditoria', email='duplicado@example.test', identificacion='1112223334',
    )
    sesion = Client()
    sesion.force_login(empresa_user)
    clave = sesion.session.session_key
    anterior = Usuario.objects.filter(pk=empresa_user.pk).values().get()
    logs = LogAuditoria.objects.count()
    response = actualizar(admin_client, empresa_user, {'estado': 'suspendido', campo: valor})
    assert response.status_code == status
    assert Usuario.objects.filter(pk=empresa_user.pk).values().get() == anterior
    assert Session.objects.filter(session_key=clave).exists()
    assert LogAuditoria.objects.count() == logs


def test_fallo_auditoria_revierte_identidad_estado_y_sesiones_reales(admin_client, empresa_user, desarrollador_user):
    clientes = [Client(), Client()]
    for cliente in clientes:
        cliente.force_login(empresa_user)
    ajena = Client()
    ajena.force_login(desarrollador_user)
    claves = [cliente.session.session_key for cliente in clientes] + [ajena.session.session_key]
    anterior = Usuario.objects.filter(pk=empresa_user.pk).values().get()
    logs = LogAuditoria.objects.count()
    with patch.object(LogAuditoria.objects, 'create', side_effect=RuntimeError('fallo sintético auditoría')):
        with pytest.raises(RuntimeError, match='fallo sintético auditoría'):
            actualizar(admin_client, empresa_user, {'estado': 'suspendido', 'nombre': 'Nuevo', 'email': 'nuevo@example.test'})
    assert Usuario.objects.filter(pk=empresa_user.pk).values().get() == anterior
    assert Session.objects.filter(session_key__in=claves).count() == len(claves)
    assert LogAuditoria.objects.count() == logs
    for cliente in clientes + [ajena]:
        assert cliente.get(reverse('api_sesion')).status_code == 200


def test_suspension_valida_audita_delta_y_respeta_sesiones_ajenas(admin_client, admin_user, empresa_user, desarrollador_user):
    target = Client()
    target.force_login(empresa_user)
    ajena = Client()
    ajena.force_login(desarrollador_user)
    clave = target.session.session_key
    clave_ajena = ajena.session.session_key
    response = actualizar(admin_client, empresa_user, {'estado': 'suspendido'})
    assert response.status_code == 200
    empresa_user.refresh_from_db()
    assert empresa_user.estado == 'suspendido'
    assert not empresa_user.is_active
    assert not Session.objects.filter(session_key=clave).exists()
    assert Session.objects.filter(session_key=clave_ajena).exists()
    log = LogAuditoria.objects.get(registro_id=empresa_user.pk, tabla_afectada='usuarios')
    assert log.usuario_id == admin_user.pk
    assert log.valor_anterior == 'estado=activo'
    assert log.valor_nuevo == 'estado=suspendido'


@pytest.fixture(params=['empresa', 'desarrollador'])
def perfil_propio(request, client):
    rol = request.param
    user = Usuario.objects.create_user(
        username=f'propio-{rol}', email=f'propio-{rol}@example.test', rol=rol,
    )
    model = PerfilEmpresa if rol == 'empresa' else PerfilDesarrollador
    perfil, _ = model.objects.get_or_create(usuario=user)
    perfil.telefono = '3001111111'
    payload = {'telefono': '3002222222', 'usuario': '999999', 'email': 'ignorado@example.test'}
    if rol == 'empresa':
        perfil.nombre_empresa = 'Nombre anterior'
        payload.update(nombre_empresa='Nombre nuevo', descripcion='contenido-confidencial-sintetico')
    else:
        payload.update(habilidades='contenido-confidencial-sintetico')
    perfil.save()
    client.force_login(user)
    return user, perfil, payload


def test_perfil_delta_contacto_legal_y_privacidad(client, perfil_propio):
    user, perfil, payload = perfil_propio
    response = client.post(reverse('editar_perfil'), payload)
    assert response.status_code == 302
    perfil.refresh_from_db()
    user.refresh_from_db()
    assert perfil.telefono == '3002222222'
    assert perfil.usuario_id == user.pk
    assert user.email == f'propio-{user.rol}@example.test'
    log = LogAuditoria.objects.get(usuario=user, tabla_afectada=f'perfil_{user.rol}')
    assert log.registro_id == user.pk
    assert log.fecha_hora is not None
    assert 'telefono=3001111111' in (log.valor_anterior or '')
    assert 'telefono=3002222222' in (log.valor_nuevo or '')
    if user.rol == 'empresa':
        assert 'nombre_empresa=Nombre anterior' in log.valor_anterior
        assert 'nombre_empresa=Nombre nuevo' in log.valor_nuevo
    assert 'contenido-confidencial-sintetico' not in f'{log.accion} {log.valor_anterior} {log.valor_nuevo}'


def test_perfil_fallo_auditoria_revierte_contacto(client, perfil_propio):
    user, perfil, payload = perfil_propio
    anterior = type(perfil).objects.filter(pk=perfil.pk).values().get()
    logs = LogAuditoria.objects.count()
    with patch.object(LogAuditoria.objects, 'create', side_effect=RuntimeError('fallo sintético auditoría')):
        with pytest.raises(RuntimeError, match='fallo sintético auditoría'):
            client.post(reverse('editar_perfil'), payload)
    assert type(perfil).objects.filter(pk=perfil.pk).values().get() == anterior
    assert LogAuditoria.objects.count() == logs


@pytest.mark.parametrize('rol', ['empresa', 'desarrollador'])
def test_perfil_rechazado_no_crea_registro(client, rol):
    user = Usuario.objects.create_user(username=f'sin-perfil-{rol}', email=f'sin-{rol}@example.test', rol=rol)
    model = PerfilEmpresa if rol == 'empresa' else PerfilDesarrollador
    assert not model.objects.filter(usuario=user).exists()
    client.force_login(user)
    payload = {'nombre_empresa': 'x' * 201} if rol == 'empresa' else {'portafolio_url': 'url-invalida'}
    logs = LogAuditoria.objects.count()
    response = client.post(reverse('editar_perfil'), payload)
    assert response.status_code == 200
    assert not model.objects.filter(usuario=user).exists()
    assert LogAuditoria.objects.count() == logs


@pytest.mark.parametrize('rol', ['empresa', 'desarrollador'])
def test_perfil_get_no_crea_registro(client, rol):
    user = Usuario.objects.create_user(
        username=f'get-sin-perfil-{rol}', email=f'get-sin-{rol}@example.test', rol=rol,
    )
    model = PerfilEmpresa if rol == 'empresa' else PerfilDesarrollador
    assert not model.objects.filter(usuario=user).exists()
    client.force_login(user)
    logs = LogAuditoria.objects.count()
    response = client.get(reverse('editar_perfil'))
    assert response.status_code == 200
    assert not model.objects.filter(usuario=user).exists()
    assert LogAuditoria.objects.count() == logs


def test_perfil_allowlist_excluye_identidad_documentos_y_secretos(client, perfil_propio):
    user, perfil, payload = perfil_propio
    cuenta = Usuario.objects.filter(pk=user.pk).values().get()
    payload.update(
        identificacion='9876543210', numero_documento='1234567890',
        razon_social='legal-no-editable', tipo_documento='CC',
        token_recuperacion='token-sintetico-privado', password='password-sintetico-privado',
        documento_soporte='archivo-privado.pdf', notas_auditoria='nota-privada',
        estado_verificacion='verificado',
    )
    anterior = type(perfil).objects.filter(pk=perfil.pk).values().get()
    response = client.post(reverse('editar_perfil'), payload)
    assert response.status_code == 302
    assert Usuario.objects.filter(pk=user.pk).values().get() == cuenta
    perfil.refresh_from_db()
    for campo in ('estado_verificacion', 'documento_soporte', 'notas_auditoria'):
        assert getattr(perfil, campo) == anterior[campo]
    if user.rol == 'empresa':
        for campo in ('numero_documento', 'tipo_documento', 'razon_social'):
            assert getattr(perfil, campo) == anterior[campo]
    log = LogAuditoria.objects.get(usuario=user, tabla_afectada=f'perfil_{user.rol}')
    esperado_anterior = 'telefono=3001111111'
    esperado_nuevo = 'telefono=3002222222'
    if user.rol == 'empresa':
        esperado_anterior = 'nombre_empresa=Nombre anterior; ' + esperado_anterior
        esperado_nuevo = 'nombre_empresa=Nombre nuevo; ' + esperado_nuevo
    assert log.valor_anterior == esperado_anterior
    assert log.valor_nuevo == esperado_nuevo


def test_perfil_rechazado_preserva_registro_existente_y_cuenta(client, perfil_propio):
    user, perfil, payload = perfil_propio
    cuenta = Usuario.objects.filter(pk=user.pk).values().get()
    anterior = type(perfil).objects.filter(pk=perfil.pk).values().get()
    logs = LogAuditoria.objects.count()
    payload['telefono'] = '1' * 21
    response = client.post(reverse('editar_perfil'), payload)
    assert response.status_code == 200
    assert response.context['form'].errors.get('telefono')
    assert type(perfil).objects.filter(pk=perfil.pk).values().get() == anterior
    assert Usuario.objects.filter(pk=user.pk).values().get() == cuenta
    assert LogAuditoria.objects.count() == logs


@pytest.mark.parametrize('rol', ['empresa', 'desarrollador'])
@pytest.mark.parametrize('fallo_log', [False, True])
def test_perfil_nuevo_guarda_y_audita_atomicamente(client, rol, fallo_log):
    user = Usuario.objects.create_user(
        username=f'nuevo-{rol}', email=f'nuevo-{rol}@example.test', rol=rol,
    )
    model = PerfilEmpresa if rol == 'empresa' else PerfilDesarrollador
    client.force_login(user)
    assert not model.objects.filter(usuario=user).exists()
    cuenta = Usuario.objects.filter(pk=user.pk).values().get()
    logs = LogAuditoria.objects.count()
    payload = {'telefono': '3003333333'}
    if fallo_log:
        with patch.object(LogAuditoria.objects, 'create', side_effect=RuntimeError('fallo sintético auditoría')):
            with pytest.raises(RuntimeError, match='fallo sintético auditoría'):
                client.post(reverse('editar_perfil'), payload)
        assert not model.objects.filter(usuario=user).exists()
        assert LogAuditoria.objects.count() == logs
    else:
        response = client.post(reverse('editar_perfil'), payload)
        assert response.status_code == 302
        assert model.objects.get(usuario=user).telefono == payload['telefono']
        assert LogAuditoria.objects.count() == logs + 1
        log = LogAuditoria.objects.get(usuario=user, tabla_afectada=f'perfil_{rol}')
        assert log.registro_id == user.pk
        assert log.valor_anterior == 'telefono='
        assert log.valor_nuevo == 'telefono=3003333333'
    assert Usuario.objects.filter(pk=user.pk).values().get() == cuenta


def test_perfil_delta_solo_cambios_efectivos(client, perfil_propio):
    user, perfil, payload = perfil_propio
    if user.rol == 'empresa':
        perfil.ciudad = 'Ciudad anterior'
        payload['ciudad'] = 'Ciudad nueva'
    else:
        perfil.programa_formacion = 'Programa anterior'
        perfil.ficha = '12345'
        payload.update(programa_formacion='Programa nuevo', ficha='67890')
    perfil.save()
    assert client.post(reverse('editar_perfil'), payload).status_code == 302
    log = LogAuditoria.objects.get(usuario=user, tabla_afectada=f'perfil_{user.rol}')
    if user.rol == 'empresa':
        assert 'ciudad=Ciudad anterior' in log.valor_anterior
        assert 'ciudad=Ciudad nueva' in log.valor_nuevo
    else:
        assert 'programa_formacion=Programa anterior' in log.valor_anterior
        assert 'programa_formacion=Programa nuevo' in log.valor_nuevo
        assert 'ficha=12345' in log.valor_anterior
        assert 'ficha=67890' in log.valor_nuevo
    # Repetir la escritura no debe inventar deltas de campos sin cambio.
    assert client.post(reverse('editar_perfil'), payload).status_code == 302
    log = LogAuditoria.objects.filter(usuario=user, tabla_afectada=f'perfil_{user.rol}').latest('pk')
    assert log.valor_anterior is None
    assert log.valor_nuevo is None

