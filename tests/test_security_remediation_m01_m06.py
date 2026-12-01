"""Pruebas TDD de remediación M-01 (rate limit/cooldown auth) y M-06 (redacción de tokens en logs)."""

import hashlib
import logging
from datetime import timedelta
from pathlib import Path

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db
ROOT = Path(__file__).resolve().parent.parent


class TestM01RateLimitYCooldownAuth:
    def test_login_post_retorna_429_al_exceder_limite_por_ip(self, client):
        url = reverse('login')
        statuses = []
        for i in range(22):
            resp = client.post(url, {'username': f'desconocido_{i}', 'password': 'BadPassword!'})
            statuses.append(resp.status_code)
        assert 429 in statuses
        resp_429 = client.post(url, {'username': 'otro', 'password': 'BadPassword!'})
        assert resp_429.status_code == 429
        assert int(resp_429['Retry-After']) >= 1

    def test_recuperar_post_retorna_429_al_exceder_limite_por_ip(self, client):
        url = reverse('recuperar')
        statuses = []
        for i in range(12):
            resp = client.post(
                url,
                {'email': f'nobody_{i}@example.test'},
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
            statuses.append(resp.status_code)
        assert 429 in statuses

    def test_recuperar_aplica_cooldown_y_no_sobrescribe_token_ni_envia_doble_correo(
        self, client, empresa_user
    ):
        url = reverse('recuperar')
        r1 = client.post(
            url,
            {'email': empresa_user.email},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert r1.status_code == 200
        empresa_user.refresh_from_db()
        primer_hash = empresa_user.token_recuperacion
        assert primer_hash
        assert len(mail.outbox) == 1

        # Segunda solicitud inmediata no debe invalidar el token legítimo ni reenviar correo,
        # y debe devolver exactamente la misma respuesta genérica no enumerativa.
        r2 = client.post(
            url,
            {'email': empresa_user.email},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert r2.status_code == 200
        assert r2.json() == r1.json()
        empresa_user.refresh_from_db()
        assert empresa_user.token_recuperacion == primer_hash
        assert len(mail.outbox) == 1


class TestM06RedaccionTokenRecuperacionEnLogs:
    def test_filtro_logging_redacta_token_en_msg_y_args(self):
        from config.log_filters import SensitiveTokenRedactionFilter

        token_sintetico = 'SYNTHETIC_RESET_TOKEN_9876543210ABCDEF'
        flt = SensitiveTokenRedactionFilter()

        rec_msg = logging.LogRecord(
            name='django.request',
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=f'GET /restablecer/{token_sintetico}/ HTTP/1.1 200',
            args=(),
            exc_info=None,
        )
        assert flt.filter(rec_msg) is True
        assert token_sintetico not in rec_msg.getMessage()
        assert '/restablecer/[REDACTED]/' in rec_msg.getMessage()

        rec_args = logging.LogRecord(
            name='uvicorn.access',
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=('127.0.0.1', 'GET', f'/en/restablecer/{token_sintetico}/', '1.1', 200),
            exc_info=None,
        )
        assert flt.filter(rec_args) is True
        rendered = rec_args.getMessage()
        assert token_sintetico not in rendered
        assert '/en/restablecer/[REDACTED]/' in rendered

    def test_restablecer_view_establece_referrer_no_referrer_y_cache_no_store(
        self, client, empresa_user
    ):
        token = 'SYNTHETIC_HEADER_CHECK_TOKEN_123456'
        empresa_user.token_recuperacion = hashlib.sha256(token.encode()).hexdigest()
        empresa_user.token_expiracion = timezone.now() + timedelta(hours=1)
        empresa_user.save(update_fields=['token_recuperacion', 'token_expiracion'])

        resp = client.get(reverse('restablecer', args=[token]))
        assert resp.status_code == 200
        assert resp.headers.get('Referrer-Policy') == 'no-referrer'
        assert 'no-store' in resp.headers.get('Cache-Control', '').lower()

    def test_nginx_y_gunicorn_redactan_ruta_restablecer(self):
        nginx = (ROOT / 'docker/nginx/nginx.conf').read_text(encoding='utf-8')
        assert '$sanitized_request_uri' in nginx
        assert 'restablecer/[REDACTED]' in nginx
        assert 'log_format jobdevs_sanitized' in nginx
        assert 'limit_req_zone' in nginx

        entrypoint = (ROOT / 'docker/entrypoint.sh').read_text(encoding='utf-8')
        assert 'config/gunicorn.conf.py' in entrypoint
        assert (ROOT / 'config/gunicorn.conf.py').exists()
