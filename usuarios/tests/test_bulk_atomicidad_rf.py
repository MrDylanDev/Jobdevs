"""RF-N30: el cambio masivo y su auditoría son una única operación."""

from unittest.mock import patch

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.test import RequestFactory

from logs.models import LogAuditoria
from usuarios.models import Usuario
from usuarios.views.admin_api import api_bulk_toggle


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('action', ['activate', 'suspend'])
def test_bulk_fallo_auditoria_revierte_estado_y_sesiones(admin_user, action):
    usuarios = [
        Usuario.objects.create_user(
            username=f'bulk_{index}', email=f'bulk_{index}@test.jobdevs',
            rol='desarrollador', estado='inactivo' if action == 'activate' else 'activo',
            is_active=action != 'activate', intentos_fallidos=3,
            bloqueado_por_intentos=True,
        )
        for index in range(2)
    ]
    sesiones = []
    for usuario in usuarios:
        session = SessionStore()
        session['_auth_user_id'] = str(usuario.pk)
        session.create()
        sesiones.append(session.session_key)
    ids = [usuario.pk for usuario in usuarios]
    campos = ('estado', 'is_active', 'intentos_fallidos', 'bloqueado_por_intentos')
    antes = list(Usuario.objects.filter(pk__in=ids).order_by('pk').values_list(*campos))
    logs_antes = LogAuditoria.objects.count()
    request = RequestFactory().post(
        '/api/bulk-toggle/', {'ids': ids, 'action': action}, content_type='application/json',
    )
    request.user = admin_user
    crear_logs = LogAuditoria.objects.bulk_create

    def fallar_despues_de_insertar(logs):
        crear_logs(logs)
        raise RuntimeError('fallo de auditoría RF-N30')

    with patch('usuarios.views.admin_api.LogAuditoria.objects.bulk_create', side_effect=fallar_despues_de_insertar):
        with pytest.raises(RuntimeError, match='fallo de auditoría RF-N30'):
            api_bulk_toggle(request)

    despues = list(Usuario.objects.filter(pk__in=ids).order_by('pk').values_list(*campos))
    assert (despues, Session.objects.filter(session_key__in=sesiones).count(), LogAuditoria.objects.count()) == (
        antes, len(sesiones), logs_antes,
    )
