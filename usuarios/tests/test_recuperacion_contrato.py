import hashlib
import secrets
from datetime import timedelta

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.urls import reverse
from django.utils import timezone

from usuarios.models import Usuario


@pytest.fixture
def token_recuperacion(empresa_user):
    token = secrets.token_urlsafe(32)
    empresa_user.token_recuperacion = hashlib.sha256(token.encode("utf-8")).hexdigest()
    empresa_user.token_expiracion = timezone.now() + timedelta(hours=1)
    empresa_user.save(update_fields=["token_recuperacion", "token_expiracion"])
    return empresa_user, token


def test_token_sin_expiracion_es_rechazado(client, empresa_user):
    token = secrets.token_urlsafe(32)
    empresa_user.token_recuperacion = hashlib.sha256(token.encode("utf-8")).hexdigest()
    empresa_user.token_expiracion = None
    empresa_user.save(update_fields=["token_recuperacion", "token_expiracion"])

    response = client.get(reverse("restablecer", args=[token]))

    assert response.status_code == 302
    assert response.url == "/?login=1"


def test_token_vencido_es_rechazado_con_respuesta_generica(client, empresa_user):
    token = secrets.token_urlsafe(32)
    empresa_user.token_recuperacion = hashlib.sha256(token.encode("utf-8")).hexdigest()
    empresa_user.token_expiracion = timezone.now() - timedelta(seconds=1)
    empresa_user.save(update_fields=["token_recuperacion", "token_expiracion"])

    response = client.get(reverse("restablecer", args=[token]))

    assert response.status_code == 302
    assert response.url == "/?login=1"
    assert list(response.wsgi_request._messages)[0].message == "El enlace de recuperación es inválido o ya ha sido utilizado."


def test_token_sin_expiracion_y_token_desconocido_tienen_respuesta_generica(client, empresa_user):
    token = secrets.token_urlsafe(32)
    empresa_user.token_recuperacion = hashlib.sha256(token.encode("utf-8")).hexdigest()
    empresa_user.token_expiracion = None
    empresa_user.save(update_fields=["token_recuperacion", "token_expiracion"])

    missing_expiry = client.get(reverse("restablecer", args=[token]))
    unknown_token = client.get(reverse("restablecer", args=[secrets.token_urlsafe(32)]))

    assert missing_expiry.status_code == unknown_token.status_code == 302
    assert missing_expiry.url == "/?login=1"
    assert unknown_token.url == "/login/"
    assert list(missing_expiry.wsgi_request._messages)[0].message == list(unknown_token.wsgi_request._messages)[0].message


def test_token_reutilizado_no_permite_otro_cambio_de_contrasena(client, token_recuperacion):
    user, token = token_recuperacion
    url = reverse("restablecer", args=[token])
    data = {"password": "NewSecurePass123!", "password_confirm": "NewSecurePass123!"}

    first = client.post(url, data)
    second = client.post(url, {"password": "AnotherSecurePass456!", "password_confirm": "AnotherSecurePass456!"})

    assert first.status_code == second.status_code == 302
    user.refresh_from_db()
    assert user.check_password("NewSecurePass123!")
    assert user.token_recuperacion is None
    assert list(second.wsgi_request._messages)[-1].message == "El enlace de recuperación es inválido o ya ha sido utilizado."


def test_restaurar_contrasena_invalida_sesiones_previas_y_preserva_sesiones_ajenas(client, token_recuperacion):
    user, token = token_recuperacion
    other = Usuario.objects.create_user(
        username="otra_empresa", email="otra@test.jobdevs", nombre="Otra", rol="empresa", password="OtherPass123!"
    )
    old_user_session = client.session
    old_user_session["_auth_user_id"] = str(user.pk)
    old_user_session["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
    old_user_session.save()
    other_session = SessionStore(session_key="other-session-key")
    other_session["_auth_user_id"] = str(other.pk)
    other_session["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
    other_session.save()
    other_session_key = other_session.session_key

    response = client.post(
        reverse("restablecer", args=[token]),
        {"password": "NewSecurePass123!", "password_confirm": "NewSecurePass123!"},
    )

    assert response.status_code == 302
    assert not Session.objects.filter(session_key=old_user_session.session_key).exists()
    assert Session.objects.filter(session_key=other_session_key).exists()


def test_restaurar_no_reactiva_suspension_administrativa(client, token_recuperacion):
    user, token = token_recuperacion
    user.estado = "suspendido"
    user.is_active = False
    user.bloqueado_por_intentos = False
    user.save(update_fields=["estado", "is_active", "bloqueado_por_intentos"])

    response = client.post(
        reverse("restablecer", args=[token]),
        {"password": "NewSecurePass123!", "password_confirm": "NewSecurePass123!"},
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.check_password("NewSecurePass123!")
    assert user.estado == "suspendido"
    assert not user.is_active
