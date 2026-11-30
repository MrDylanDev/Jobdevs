import secrets
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse
from django.utils import timezone

User = get_user_model()


class TestLoginView:
    """Tests for login_view at /login/"""

    def test_login_page_loads(self, client):
        """GET /login/ redirects to landing with login modal."""
        response = client.get(reverse('login'))
        assert response.status_code == 302
        assert response.url == '/?login=1'

    def test_login_success_empresa(self, client, empresa_user):
        """Valid empresa credentials redirect automatically to dashboard_empresa without role selection."""
        response = client.post(reverse('login'), {
            'username': 'empresa_test',
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_empresa')

    def test_login_con_correo_exitoso_empresa(self, client, empresa_user):
        """SCRUM-164: Iniciar sesión usando el correo electrónico corporativo."""
        response = client.post(reverse('login'), {
            'username': empresa_user.email,
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_empresa')

    def test_login_con_correo_exitoso_desarrollador(self, client, desarrollador_user):
        """SCRUM-164: Iniciar sesión usando el correo electrónico del desarrollador."""
        response = client.post(reverse('login'), {
            'username': desarrollador_user.email,
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_desarrollador')

    def test_login_con_correo_insensible_a_mayusculas(self, client, desarrollador_user):
        """SCRUM-164: El login por correo es insensible a mayúsculas/minúsculas."""
        response = client.post(reverse('login'), {
            'username': desarrollador_user.email.upper(),
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_desarrollador')

    def test_login_con_parametro_email(self, client, empresa_user):
        """SCRUM-164: Login enviando 'email' en lugar de 'username'."""
        response = client.post(reverse('login'), {
            'email': empresa_user.email,
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_empresa')

    def test_login_con_correo_incorrecto_incrementa_intentos(self, client, desarrollador_user):
        """SCRUM-164: Intentos fallidos usando correo se acumulan correctamente en la cuenta."""
        response = client.post(reverse('login'), {
            'username': desarrollador_user.email,
            'password': 'ClaveErronea!',
        }, follow=True)
        assert response.status_code == 200
        desarrollador_user.refresh_from_db()
        assert desarrollador_user.intentos_fallidos == 1
        messages = [m.message for m in response.context['messages']]
        assert "Correo o contraseña incorrectos." in messages

    def test_login_success_desarrollador(self, client, desarrollador_user):
        """Valid dev credentials redirect automatically to dashboard_desarrollador without role selection."""
        response = client.post(reverse('login'), {
            'username': 'dev_test',
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_desarrollador')

    def test_login_success_admin(self, client, admin_user):
        """Valid admin credentials redirect automatically to dashboard_admin."""
        response = client.post(reverse('login'), {
            'username': 'admin_test',
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_admin')

    def test_login_admin_open_redirect_prevented(self, client, admin_user):
        """Admin login with external next URL must not redirect to untrusted domain (Open Redirect)."""
        response = client.post(reverse('login'), {
            'username': 'admin_test',
            'password': 'TestPass123!',
            'next': 'https://evil.com/phishing',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_admin')
        assert 'evil.com' not in response.url

    def test_login_wrong_password(self, client, empresa_user):
        """Wrong password redirects to inicio with error."""
        response = client.post(reverse('login'), {
            'username': 'empresa_test',
            'password': 'WrongPassword!',
        })
        assert response.status_code == 302
        assert response.url == reverse('inicio')

    def test_login_wrong_password_message_identical_for_existing_and_nonexistent(self, client, empresa_user):
        """Failed attempt on existing vs nonexistent user must return identical message text (anti-enumeration)."""
        res_existing = client.post(reverse('login'), {
            'username': 'empresa_test',
            'password': 'WrongPassword!',
        }, follow=True)
        msg_existing = [m.message for m in res_existing.context['messages']]

        res_nonexistent = client.post(reverse('login'), {
            'username': 'no_existe_usuario',
            'password': 'WrongPassword!',
        }, follow=True)
        msg_nonexistent = [m.message for m in res_nonexistent.context['messages']]

        assert msg_existing == msg_nonexistent == ["Correo o contraseña incorrectos."]

    def test_login_lockout_threshold_does_not_reveal_status(self, client, empresa_user):
        """Reaching 5 failed attempts locks out account but returns identical generic error (anti-enumeration)."""
        empresa_user.intentos_fallidos = 4
        empresa_user.save(update_fields=['intentos_fallidos'])

        response = client.post(reverse('login'), {
            'username': 'empresa_test',
            'password': 'WrongPassword!',
        }, follow=True)

        empresa_user.refresh_from_db()
        assert empresa_user.intentos_fallidos == 5
        assert empresa_user.estado == 'suspendido'
        assert not empresa_user.is_active

        messages = [m.message for m in response.context['messages']]
        assert not any('suspendida' in m.lower() for m in messages)
        assert any('incorrectos' in m.lower() for m in messages)

    def test_cinco_fallos_consecutivos_suspenden_y_bloquean_login(self, client, empresa_user):
        for intento in range(1, 6):
            response = client.post(reverse('login'), {
                'username': empresa_user.username,
                'password': 'WrongPassword!',
            })
            assert response.status_code == 302
            empresa_user.refresh_from_db()
            assert empresa_user.intentos_fallidos == intento
            assert empresa_user.estado == ('suspendido' if intento == 5 else 'activo')
        assert not empresa_user.is_active
        response = client.post(reverse('login'), {
            'username': empresa_user.username,
            'password': 'TestPass123!',
        })
        assert response.url == reverse('inicio')

    def test_cookie_de_login_es_de_sesion_del_navegador(self, client, empresa_user):
        response = client.post(reverse('login'), {
            'username': empresa_user.username,
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        cookie = response.cookies['sessionid']
        assert cookie['expires'] == ''
        assert cookie['max-age'] == ''

    def test_suspended_user_session_restoration_rejected(self, client, empresa_user):
        """If a logged in user becomes suspended, session restoration must reject them on protected views."""
        client.force_login(empresa_user)
        res1 = client.get(reverse('dashboard_empresa'))
        assert res1.status_code == 200

        empresa_user.is_active = False
        empresa_user.estado = 'suspendido'
        empresa_user.save(update_fields=['is_active', 'estado'])

        res2 = client.get(reverse('dashboard_empresa'))
        assert res2.status_code == 302

    def test_backend_get_user_rejects_inactive_user(self, db):
        """UsuarioAuthBackend.get_user must return None for inactive or suspended users."""
        from usuarios.backends import UsuarioAuthBackend
        backend = UsuarioAuthBackend()
        user = User.objects.create_user(
            username='inactive_sess',
            email='inactive_sess@test.jobdevs',
            nombre='Inactive Sess',
            rol='desarrollador',
            estado='suspendido',
            is_active=False,
            password='TestPass123!',
        )
        assert backend.get_user(user.id) is None

    def test_login_automatic_role_routing_ignores_extra_role_param(self, client, empresa_user):
        """Even if legacy client sends rol_seleccionado='desarrollador', user lands on their real role dashboard."""
        response = client.post(reverse('login'), {
            'username': 'empresa_test',
            'password': 'TestPass123!',
            'rol_seleccionado': 'desarrollador',
        })
        assert response.status_code == 302
        assert response.url == reverse('dashboard_empresa')

    def test_login_suspended_user_blocked(self, client, suspended_user):
        """Suspended user cannot log in."""
        response = client.post(reverse('login'), {
            'username': 'suspended_test',
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('inicio')

    def test_login_suspended_user_wrong_password_does_not_reveal_status(self, client, suspended_user):
        """Entering wrong password for a suspended user must NOT reveal that the account is suspended (anti-enumeration)."""
        response = client.post(reverse('login'), {
            'username': 'suspended_test',
            'password': 'WrongPassword!',
        }, follow=True)
        messages = [m.message for m in response.context['messages']]
        assert not any('suspendida' in m.lower() for m in messages)
        assert any('incorrectos' in m.lower() for m in messages)

    def test_login_inactive_user_wrong_password_does_not_reveal_status(self, db, client):
        """Entering wrong password for an inactive user must NOT reveal status (anti-enumeration)."""
        User.objects.create_user(
            username='inactive_enum_test',
            email='inactive_enum@test.jobdevs',
            nombre='Inactive Enum',
            rol='desarrollador',
            estado='inactivo',
            password='TestPass123!',
        )
        response = client.post(reverse('login'), {
            'username': 'inactive_enum_test',
            'password': 'WrongPassword!',
        }, follow=True)
        messages = [m.message for m in response.context['messages']]
        assert not any('inactiva' in m.lower() for m in messages)
        assert any('incorrectos' in m.lower() for m in messages)

    def test_login_inactive_user_blocked(self, db, client):
        """Inactive user cannot log in."""
        User.objects.create_user(
            username='inactive_test',
            email='inactive@test.jobdevs',
            nombre='Inactive',
            rol='desarrollador',
            estado='inactivo',
            password='TestPass123!',
        )
        response = client.post(reverse('login'), {
            'username': 'inactive_test',
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('inicio')

    def test_login_nonexistent_user(self, client):
        """Login with username that doesn't exist."""
        response = client.post(reverse('login'), {
            'username': 'no_existe',
            'password': 'TestPass123!',
        })
        assert response.status_code == 302
        assert response.url == reverse('inicio')

    def test_login_increments_failed_attempts(self, client, empresa_user):
        """Failed login increments intentos_fallidos."""
        empresa_user.refresh_from_db()
        initial = empresa_user.intentos_fallidos
        client.post(reverse('login'), {
            'username': 'empresa_test',
            'password': 'WrongPassword!',
        })
        empresa_user.refresh_from_db()
        assert empresa_user.intentos_fallidos == initial + 1

    def test_login_post_rate_limited_after_20_requests(self, client):
        """POST /login/ returns 429 with Retry-After once rate limit is exceeded."""
        from django.core.cache import cache

        cache.clear()
        for _ in range(20):
            resp = client.post(
                reverse('login'),
                {'username': 'nobody', 'password': 'bad'},
                REMOTE_ADDR='10.0.0.55',
            )
            assert resp.status_code == 302
        blocked = client.post(
            reverse('login'),
            {'username': 'nobody', 'password': 'bad'},
            REMOTE_ADDR='10.0.0.55',
        )
        assert blocked.status_code == 429
        assert 'Retry-After' in blocked
        # GET redirect is not blocked by POST rate limit
        get_resp = client.get(reverse('login'), REMOTE_ADDR='10.0.0.55')
        assert get_resp.status_code == 302


class TestLogoutView:
    """Tests for logout_view at /logout/"""

    def test_logout_get_not_allowed(self, auth_client):
        """GET /logout/ is rejected to prevent CSRF-triggered logouts."""
        response = auth_client.get(reverse('logout'))
        assert response.status_code == 405

    def test_logout_redirects_to_inicio(self, auth_client):
        """POST logout clears session and redirects."""
        response = auth_client.post(reverse('logout'))
        assert response.status_code == 302
        assert response.url == reverse('inicio')

    def test_logout_clears_session(self, auth_client, client):
        """After POST logout, dashboard is inaccessible."""
        auth_client.post(reverse('logout'))
        response = client.get(reverse('dashboard_empresa'))
        assert response.status_code == 302  # Redirects to login


class TestRecoveryView:
    """Tests for recuperar_view at /recuperar/"""

    @pytest.fixture(autouse=True)
    def _clear_rate_limit_cache(self):
        from django.core.cache import cache

        cache.clear()

    def test_recovery_post_rate_limited_after_10_requests(self, client):
        """POST /recuperar/ returns 429 after 10 requests in 60s."""
        for _ in range(10):
            resp = client.post(
                reverse('recuperar'),
                {'email': 'nobody@example.com'},
                REMOTE_ADDR='10.0.0.66',
            )
            assert resp.status_code == 302
        blocked = client.post(
            reverse('recuperar'),
            {'email': 'nobody@example.com'},
            REMOTE_ADDR='10.0.0.66',
        )
        assert blocked.status_code == 429
        assert 'Retry-After' in blocked

    def test_recovery_get_redirects_to_landing(self, client):
        """GET /recuperar/ redirects to landing with login param."""
        response = client.get(reverse('recuperar'))
        assert response.status_code == 302
        assert response.url == '/?login=1'

    def test_recovery_post_valid_email(self, client, empresa_user):
        """POST with valid email sends recovery email and redirects."""
        response = client.post(reverse('recuperar'), {
            'email': 'empresa@test.jobdevs',
        })
        assert response.status_code == 302
        assert response.url == '/?login=1'
        assert len(mail.outbox) == 1
        assert 'Restablecer' in mail.outbox[0].subject

    def test_recovery_post_sets_token(self, client, empresa_user):
        """Valid recovery request sets token and expiration."""
        client.post(reverse('recuperar'), {
            'email': 'empresa@test.jobdevs',
        })
        empresa_user.refresh_from_db()
        assert empresa_user.token_recuperacion is not None
        assert empresa_user.token_expiracion is not None

    def test_recovery_token_almacenado_como_sha256(self, client, empresa_user):
        """SCRUM-174: El token en la BD es el hash SHA-256 del token plano enviado en el email."""
        import hashlib
        import re
        client.post(reverse('recuperar'), {'email': 'empresa@test.jobdevs'})
        empresa_user.refresh_from_db()
        email_body = mail.outbox[0].body
        # Extraer token del enlace /restablecer/<token>/
        match = re.search(r'/restablecer/([^/\s]+)/', email_body)
        assert match is not None
        token_plano = match.group(1)
        expected_hash = hashlib.sha256(token_plano.encode('utf-8')).hexdigest()
        assert empresa_user.token_recuperacion == expected_hash
        assert empresa_user.token_recuperacion != token_plano


    def test_recovery_post_unknown_email_no_leak(self, client):
        """POST with unknown email still shows success (security)."""
        response = client.post(reverse('recuperar'), {
            'email': 'no_existe@test.jobdevs',
        })
        assert response.status_code == 302
        assert len(mail.outbox) == 0

    def test_recovery_ajax_post_returns_json(self, client, empresa_user):
        """Petición AJAX devuelve JSON 200 sin redirigir ni ensuciar mensajes de sesión."""
        response = client.post(
            reverse('recuperar'),
            {'email': 'empresa@test.jobdevs'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert response.status_code == 200
        data = response.json()
        assert data.get('ok') is True
        assert len(mail.outbox) == 1

    def test_recovery_celery_fallback_sends_email_synchronously(self, client, empresa_user, monkeypatch):
        """Si Celery o Redis no están disponibles, hace fallback síncrono."""
        def raise_broker_error(*args, **kwargs):
            raise ConnectionError("No se pudo conectar con Redis")

        from notificaciones import tasks
        monkeypatch.setattr(tasks.enviar_email_transaccional_task, 'delay', raise_broker_error)

        response = client.post(reverse('recuperar'), {'email': 'empresa@test.jobdevs'})
        assert response.status_code == 302
        assert len(mail.outbox) == 1
        assert 'Restablecer' in mail.outbox[0].subject

    def test_recuperar_htmx_valid_email_returns_partial_without_doctype(self, client, empresa_user):
        """S3: POST con HX-Request devuelve el parcial _recuperar_respuesta.html sin DOCTYPE y envia correo."""
        response = client.post(
            reverse('recuperar'),
            {'email': empresa_user.email},
            HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!doctype html>' not in html.lower()
        assert 'publico/partials/_recuperar_respuesta.html' in [t.name for t in response.templates]
        assert 'instrucciones para restablecer tu contraseña' in html
        assert 'data-back-to-login' in html
        assert len(mail.outbox) == 1
        empresa_user.refresh_from_db()
        assert empresa_user.token_recuperacion is not None

    def test_recuperar_htmx_unknown_email_no_leak(self, client):
        """S3: POST HTMX con correo inexistente devuelve confirmacion generica sin enviar correo."""
        response = client.post(
            reverse('recuperar'),
            {'email': 'no_existe@test.jobdevs'},
            HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!doctype html>' not in html.lower()
        assert 'instrucciones para restablecer tu contraseña' in html
        assert len(mail.outbox) == 0

    def test_recuperar_htmx_empty_email_returns_error_partial(self, client):
        """S3: POST HTMX sin correo devuelve estado de error en el parcial sin enviar correo."""
        response = client.post(
            reverse('recuperar'),
            {'email': '   '},
            HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!doctype html>' not in html.lower()
        assert 'role="alert"' in html
        assert 'data-back-to-login' in html
        assert len(mail.outbox) == 0

    def test_recuperar_htmx_partial_autoescapes_html(self):
        """S3: El parcial _recuperar_respuesta.html aplica auto-escaping de Django."""
        from django.template.loader import render_to_string

        rendered = render_to_string(
            'publico/partials/_recuperar_respuesta.html',
            {'mensaje': '<script>alert(1)</script>', 'es_error': False},
        )
        assert '<script>alert(1)</script>' not in rendered
        assert '&lt;script&gt;alert(1)&lt;/script&gt;' in rendered

    def test_recuperar_htmx_with_json_accept_preserves_json_contract(self, client, empresa_user):
        """S3: Si se solicita JSON explicitamente junto con HX-Request, se preserva el contrato JSON."""
        response = client.post(
            reverse('recuperar'),
            {'email': empresa_user.email},
            HTTP_HX_REQUEST='true',
            HTTP_ACCEPT='application/json',
        )
        assert response.status_code == 200
        data = response.json()
        assert data.get('ok') is True
        assert len(mail.outbox) == 1

    def test_landing_recuperar_loads_htmx_and_wires_form(self, client):
        """S3: GET / carga htmx.min.js y htmx_bridge.js y cablea #recoveryFormInner con HTMX."""
        response = client.get(reverse('inicio'))
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert 'vendor/htmx/htmx.min.js' in html
        assert 'dashboard/script/htmx_bridge.js' in html
        assert 'hx-post="' in html
        assert 'hx-target="#recoveryForm"' in html
        assert 'hx-swap="innerHTML"' in html
        assert 'hx-disabled-elt="find button[type=\'submit\']"' in html


class TestRestablecerView:
    """Tests for restablecer_view at /restablecer/<token>/"""

    @pytest.fixture
    def user_with_token(self, empresa_user):
        """Empresa user with a valid recovery token (stored as SHA-256)."""
        import hashlib
        token = secrets.token_urlsafe(32)
        empresa_user.token_recuperacion = hashlib.sha256(token.encode('utf-8')).hexdigest()
        empresa_user.token_expiracion = timezone.now() + timedelta(hours=1)
        empresa_user.save()
        return empresa_user, token

    def test_restablecer_valid_token_loads_form(self, client, user_with_token):
        """GET with valid token returns the reset form."""
        user, token = user_with_token
        response = client.get(reverse('restablecer', args=[token]))
        assert response.status_code == 200

    def test_restablecer_expired_token_redirects(self, client, empresa_user):
        """Expired token redirects to landing."""
        import hashlib
        token = secrets.token_urlsafe(32)
        empresa_user.token_recuperacion = hashlib.sha256(token.encode('utf-8')).hexdigest()
        empresa_user.token_expiracion = timezone.now() - timedelta(hours=1)
        empresa_user.save()
        response = client.get(reverse('restablecer', args=[token]))
        assert response.status_code == 302
        assert response.url == '/?login=1'

    def test_flujo_completo_recuperar_y_restablecer(self, client, empresa_user):
        """SCRUM-174: Flujo E2E desde solicitud de correo hasta restablecimiento con hash SHA-256."""
        import re
        client.post(reverse('recuperar'), {'email': 'empresa@test.jobdevs'})
        assert len(mail.outbox) == 1
        match = re.search(r'/restablecer/([^/\s]+)/', mail.outbox[0].body)
        assert match is not None
        token_plano = match.group(1)

        # GET al formulario con el token del email
        resp_get = client.get(reverse('restablecer', args=[token_plano]))
        assert resp_get.status_code == 200

        # POST para cambiar contraseña
        resp_post = client.post(
            reverse('restablecer', args=[token_plano]),
            {'password': 'BrandNewPass123!', 'password_confirm': 'BrandNewPass123!'}
        )
        assert resp_post.status_code == 302
        empresa_user.refresh_from_db()
        assert empresa_user.check_password('BrandNewPass123!')
        assert empresa_user.token_recuperacion is None

    def test_restablecer_invalid_token_redirects(self, client):
        """Invalid/unknown token redirects to login."""
        response = client.get(reverse('restablecer', args=['invalid-token']))
        assert response.status_code == 302

    def test_restablecer_post_changes_password(self, client, user_with_token):
        """POST with valid token and matching passwords resets password."""
        user, token = user_with_token
        response = client.post(
            reverse('restablecer', args=[token]),
            {'password': 'NewPass456!', 'password_confirm': 'NewPass456!'}
        )
        assert response.status_code == 302
        user.refresh_from_db()
        assert user.check_password('NewPass456!')
        assert user.token_recuperacion is None

    def test_restablecer_mismatched_passwords(self, client, user_with_token):
        """Non-matching passwords show form again with error."""
        user, token = user_with_token
        response = client.post(
            reverse('restablecer', args=[token]),
            {'password': 'NewPass456!', 'password_confirm': 'Different!'}
        )
        assert response.status_code == 200

    def test_restablecer_short_password(self, client, user_with_token):
        """Password shorter than 8 chars is rejected."""
        user, token = user_with_token
        response = client.post(
            reverse('restablecer', args=[token]),
            {'password': 'Ab1!', 'password_confirm': 'Ab1!'}
        )
        assert response.status_code == 200

    def test_restablecer_rejects_simple_passwords(self, client, user_with_token, settings):
        """Restablecer must enforce password complexity validators (not just length >= 8)."""
        settings.AUTH_PASSWORD_VALIDATORS = [
            {'NAME': 'usuarios.validators.ComplexPasswordValidator'}
        ]
        user, token = user_with_token
        # 'aaaaaaaa' has 8 characters, but lacks uppercase and digits
        response = client.post(
            reverse('restablecer', args=[token]),
            {'password': 'aaaaaaaa', 'password_confirm': 'aaaaaaaa'}
        )
        assert response.status_code == 200
        user.refresh_from_db()
        assert not user.check_password('aaaaaaaa')

    def test_restablecer_admin_suspended_user_does_not_autoreactivate(self, client, user_with_token):
        """Admin-suspended user must not self-reactivate by resetting their password."""
        user, token = user_with_token
        user.estado = 'suspendido'
        user.is_active = False
        user.intentos_fallidos = 0  # Suspended by admin, not by failed attempts
        user.save(update_fields=['estado', 'is_active', 'intentos_fallidos'])

        response = client.post(
            reverse('restablecer', args=[token]),
            {'password': 'NewSecurePass123!', 'password_confirm': 'NewSecurePass123!'}
        )
        assert response.status_code == 302
        user.refresh_from_db()
        assert user.check_password('NewSecurePass123!')
        assert user.estado == 'suspendido'
        assert not user.is_active

    def test_restablecer_admin_suspended_user_with_failed_attempts_still_does_not_autoreactivate(self, client, user_with_token):
        """Admin-suspended user who also gets failed attempts must NOT self-reactivate via password reset."""
        user, token = user_with_token
        user.estado = 'suspendido'
        user.is_active = False
        user.bloqueado_por_intentos = False  # Suspended by admin
        user.intentos_fallidos = 10  # Multiple failed logins after ban
        user.save(update_fields=['estado', 'is_active', 'bloqueado_por_intentos', 'intentos_fallidos'])

        response = client.post(
            reverse('restablecer', args=[token]),
            {'password': 'NewSecurePass123!', 'password_confirm': 'NewSecurePass123!'}
        )
        assert response.status_code == 302
        user.refresh_from_db()
        assert user.check_password('NewSecurePass123!')
        assert user.estado == 'suspendido'
        assert not user.is_active

    def test_restablecer_lockout_suspended_user_does_autoreactivate(self, client, user_with_token):
        """User locked out by 5 failed attempts is reactivated upon successful password reset."""
        user, token = user_with_token
        user.estado = 'suspendido'
        user.is_active = False
        user.bloqueado_por_intentos = True  # Specifically locked out by failed attempts
        user.intentos_fallidos = 5
        user.save(update_fields=['estado', 'is_active', 'bloqueado_por_intentos', 'intentos_fallidos'])

        response = client.post(
            reverse('restablecer', args=[token]),
            {'password': 'NewSecurePass123!', 'password_confirm': 'NewSecurePass123!'}
        )
        assert response.status_code == 302
        user.refresh_from_db()
        assert user.check_password('NewSecurePass123!')
        assert user.estado == 'activo'
        assert user.is_active
        assert not user.bloqueado_por_intentos
        assert user.intentos_fallidos == 0

    def test_restablecer_tras_suspension_administrativa_con_bloqueo_previo_por_intentos_no_reactiva(self, client, admin_client, user_with_token):
        """SCRUM-463: Un usuario bloqueado por intentos y luego suspendido por admin vía API
        NO debe autoreactivarse al restablecer contraseña."""
        import json
        user, token = user_with_token
        user.intentos_fallidos = 5
        user.bloqueado_por_intentos = True
        user.estado = 'suspendido'
        user.is_active = False
        user.save()

        # El admin lo suspende por bulk toggle
        admin_client.post(
            reverse('api_bulk_toggle'),
            data=json.dumps({'ids': [user.id], 'action': 'suspend'}),
            content_type='application/json'
        )

        user.refresh_from_db()
        assert not user.bloqueado_por_intentos, "La suspensión administrativa debe limpiar bloqueado_por_intentos"

        # El usuario solicita restablecer contraseña
        response = client.post(
            reverse('restablecer', args=[token]),
            {'password': 'NewSecurePass123!', 'password_confirm': 'NewSecurePass123!'}
        )
        assert response.status_code == 302
        user.refresh_from_db()
        assert user.check_password('NewSecurePass123!')
        assert user.estado == 'suspendido'
        assert not user.is_active

    def test_restablecer_tras_editar_usuario_a_suspendido_no_reactiva(self, client, admin_client, user_with_token):
        """SCRUM-463: Si un usuario tenía bloqueado_por_intentos=True y el admin edita su estado a 'suspendido' o 'inactivo',
        bloqueado_por_intentos debe limpiarse para no permitir bypass en reset."""
        import json
        user, token = user_with_token
        user.bloqueado_por_intentos = True
        user.save(update_fields=['bloqueado_por_intentos'])

        admin_client.put(
            reverse('api_actualizar_usuario', args=[user.id]),
            data=json.dumps({'estado': 'suspendido'}),
            content_type='application/json'
        )

        user.refresh_from_db()
        assert not user.bloqueado_por_intentos, "Editar estado a suspendido debe limpiar bloqueado_por_intentos"

        client.post(
            reverse('restablecer', args=[token]),
            {'password': 'NewSecurePass123!', 'password_confirm': 'NewSecurePass123!'}
        )
        user.refresh_from_db()
        assert user.estado == 'suspendido'
        assert not user.is_active



class TestApiSesion:
    """Comprobación ligera usada por el cliente del chat."""

    def test_anonimo_devuelve_401(self, client):
        response = client.get(reverse('api_sesion'))

        assert response.status_code == 401
        assert response.json()['ok'] is False

    def test_autenticado_devuelve_200(self, client, desarrollador_user):
        client.force_login(desarrollador_user)

        response = client.get(reverse('api_sesion'))

        assert response.status_code == 200
        assert response.json() == {
            'ok': True,
            'usuario_id': desarrollador_user.id,
        }

    def test_solo_acepta_get(self, client, desarrollador_user):
        client.force_login(desarrollador_user)

        response = client.post(reverse('api_sesion'))

        assert response.status_code == 405
