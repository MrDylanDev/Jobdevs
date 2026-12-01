import json
from unittest.mock import patch

import pytest
from django.contrib.sessions.models import Session
from django.urls import reverse
from django.utils import timezone

from logs.models import LogAuditoria
from usuarios.models import Usuario

pytestmark = pytest.mark.django_db


@pytest.fixture
def target_user(db):
    return Usuario.objects.create_user(
        username='target-validation', email='target@example.com', nombre='Target',
        rol='desarrollador', estado='activo', password='Pass12345!'
    )


def put(admin_client, user, payload):
    return admin_client.put(
        reverse('api_actualizar_usuario', args=[user.id]),
        data=json.dumps(payload), content_type='application/json'
    )


@pytest.mark.parametrize('payload', [[], None, 'text', 42, True])
def test_rechaza_json_que_no_es_objeto_sin_mutar(admin_client, target_user, payload):
    before = target_user.email, target_user.rol, target_user.estado
    response = put(admin_client, target_user, payload)
    target_user.refresh_from_db()
    assert response.status_code == 400
    assert (target_user.email, target_user.rol, target_user.estado) == before


@pytest.mark.parametrize('payload', [
    {'email': 'not-an-email'}, {'email': 3}, {'nombre': None},
    {'rol': 'unknown'}, {'rol': []}, {'estado': 'unknown'}, {'estado': False},
    {'identificacion': 12}, {'tipo_documento': 5},
])
def test_rechaza_campos_invalidos_sin_mutar(admin_client, target_user, payload):
    before = target_user.email, target_user.nombre, target_user.rol, target_user.estado
    response = put(admin_client, target_user, payload)
    target_user.refresh_from_db()
    assert response.status_code == 400
    assert (target_user.email, target_user.nombre, target_user.rol, target_user.estado) == before


def test_falla_auditoria_revierte_cuenta_y_sesiones(admin_client, admin_user, target_user, client):
    Session.objects.create(session_key='target-session', session_data='e30=', expire_date=timezone.now() + timezone.timedelta(days=1))
    session_key = 'target-session'
    with patch.object(LogAuditoria.objects, 'create', side_effect=RuntimeError('audit failure')):
        with pytest.raises(RuntimeError):
            put(admin_client, target_user, {'estado': 'suspendido', 'nombre': 'Changed'})
    target_user.refresh_from_db()
    assert (target_user.estado, target_user.nombre, target_user.is_active) == ('activo', 'Target', True)
    assert Session.objects.filter(session_key=session_key).exists()
