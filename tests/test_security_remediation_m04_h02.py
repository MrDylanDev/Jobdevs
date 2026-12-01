"""Pruebas TDD de remediación de seguridad para M-04 y H-02.

- M-04: Validación estricta de rol, finalidad, coherencia extensión/MIME,
  tamaño verificable (ContentLength firmado en S3v4), cuota por usuario y
  validación posterior mediante head_object antes de asociar objetos R2.
- H-02: Defaults seguros de transporte/cookies/HSTS cuando DEBUG=False,
  aislamiento loopback del compose local HTTP y overlay productivo TLS.
"""

import importlib
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from usuarios import services_storage

pytestmark = pytest.mark.django_db
URL_PRESIGNED = reverse('api_presigned_upload')
ROOT = Path(settings.BASE_DIR)

R2_CONFIG = {
    'CLOUDFLARE_R2_ACCOUNT_ID': 'cuenta123',
    'CLOUDFLARE_R2_ACCESS_KEY_ID': 'access-key',
    'CLOUDFLARE_R2_SECRET_ACCESS_KEY': 'secret-key',
    'CLOUDFLARE_R2_BUCKET_NAME': 'bucket-privado',
    'CLOUDFLARE_R2_ENDPOINT_URL': 'https://cuenta123.r2.cloudflarestorage.com',
}


class TestM04EndurecimientoSubidaR2:

    def setup_method(self):
        cache.clear()

    def test_rechaza_rol_no_autorizado(self, client, admin_user):
        client.force_login(admin_user)
        with mock.patch('usuarios.views.verificacion_views.esta_configurado_r2', return_value=True):
            resp = client.post(
                URL_PRESIGNED,
                data={
                    'nombre_archivo': 'soporte.pdf',
                    'content_type': 'application/pdf',
                    'content_length': 1024,
                },
            )
        assert resp.status_code == 403

    def test_rechaza_finalidad_cruzada_o_desconocida(self, dev_client):
        with mock.patch('usuarios.views.verificacion_views.esta_configurado_r2', return_value=True):
            resp_cruzada = dev_client.post(
                URL_PRESIGNED,
                data={
                    'nombre_archivo': 'soporte.pdf',
                    'content_type': 'application/pdf',
                    'content_length': 1024,
                    'finalidad': 'verificacion_empresa',
                },
            )
            resp_invalida = dev_client.post(
                URL_PRESIGNED,
                data={
                    'nombre_archivo': 'soporte.pdf',
                    'content_type': 'application/pdf',
                    'content_length': 1024,
                    'finalidad': 'finalidad_inventada',
                },
            )
        assert resp_cruzada.status_code == 403
        assert resp_invalida.status_code == 400

    @pytest.mark.parametrize('tamano', [None, '', 'abc', 0, -5, 50 * 1024 * 1024])
    def test_exige_y_valida_content_length(self, auth_client, tamano):
        payload = {'nombre_archivo': 'soporte.pdf', 'content_type': 'application/pdf'}
        if tamano is not None:
            payload['content_length'] = tamano
        with mock.patch('usuarios.views.verificacion_views.esta_configurado_r2', return_value=True):
            resp = auth_client.post(URL_PRESIGNED, data=payload)
        assert resp.status_code == 400

    def test_exige_coherencia_entre_extension_y_mime(self, auth_client):
        with mock.patch('usuarios.views.verificacion_views.esta_configurado_r2', return_value=True):
            resp = auth_client.post(
                URL_PRESIGNED,
                data={
                    'nombre_archivo': 'soporte.pdf',
                    'content_type': 'image/png',
                    'content_length': 2048,
                },
            )
        assert resp.status_code == 400

    @override_settings(**R2_CONFIG)
    def test_firma_content_length_y_aisla_prefijo_por_usuario(self, auth_client, empresa_user):
        cliente = mock.MagicMock()
        cliente.generate_presigned_url.return_value = 'https://r2.test/put?sig=signed'
        with mock.patch.object(services_storage.boto3, 'client', return_value=cliente):
            resp = auth_client.post(
                URL_PRESIGNED,
                data={
                    'nombre_archivo': 'rut_empresa.pdf',
                    'content_type': 'application/pdf',
                    'content_length': 4096,
                    'finalidad': 'verificacion_empresa',
                },
            )
        assert resp.status_code == 200
        upload = resp.json()['upload']
        assert upload['file_key'].startswith(f'soportes/empresa/{empresa_user.id}/')
        assert upload['content_length'] == 4096
        _, kwargs = cliente.generate_presigned_url.call_args
        assert kwargs['Params']['ContentLength'] == 4096
        assert kwargs['Params']['ContentType'] == 'application/pdf'

    @override_settings(**R2_CONFIG, R2_UPLOAD_QUOTA_POR_HORA=2)
    def test_aplica_cuota_de_emision_por_usuario(self, auth_client):
        cliente = mock.MagicMock()
        cliente.generate_presigned_url.return_value = 'https://r2.test/put?sig=signed'
        with mock.patch.object(services_storage.boto3, 'client', return_value=cliente):
            for _ in range(2):
                ok_resp = auth_client.post(
                    URL_PRESIGNED,
                    data={
                        'nombre_archivo': 'rut.pdf',
                        'content_type': 'application/pdf',
                        'content_length': 1024,
                    },
                )
                assert ok_resp.status_code == 200

            blocked_resp = auth_client.post(
                URL_PRESIGNED,
                data={
                    'nombre_archivo': 'rut.pdf',
                    'content_type': 'application/pdf',
                    'content_length': 1024,
                },
            )
        assert blocked_resp.status_code == 429
        assert 'Retry-After' in blocked_resp.headers

    @override_settings(**R2_CONFIG)
    def test_validar_objeto_r2_comprueba_head_object_prefijo_tamano_y_mime(self):
        cliente = mock.MagicMock()
        cliente.head_object.return_value = {
            'ContentLength': 2048,
            'ContentType': 'application/pdf',
            'ETag': '"etag-ok"',
        }
        with mock.patch.object(services_storage.boto3, 'client', return_value=cliente):
            ok = services_storage.validar_objeto_r2(
                'soportes/empresa/7/abc_rut.pdf',
                prefijo_esperado='soportes/empresa/7/',
            )
            assert ok['valido'] is True
            assert ok['content_length'] == 2048

            # Prefijo de otro usuario -> rechazado sin siquiera aceptar objeto ajeno
            ajeno = services_storage.validar_objeto_r2(
                'soportes/empresa/99/abc_rut.pdf',
                prefijo_esperado='soportes/empresa/7/',
            )
            assert ajeno['valido'] is False

            # Tamaño excedido -> rechazado
            cliente.head_object.return_value = {
                'ContentLength': 20 * 1024 * 1024,
                'ContentType': 'application/pdf',
            }
            grande = services_storage.validar_objeto_r2(
                'soportes/empresa/7/grande.pdf',
                prefijo_esperado='soportes/empresa/7/',
            )
            assert grande['valido'] is False

            # MIME no permitido -> rechazado
            cliente.head_object.return_value = {
                'ContentLength': 512,
                'ContentType': 'text/html',
            }
            mime_malo = services_storage.validar_objeto_r2(
                'soportes/empresa/7/malo.pdf',
                prefijo_esperado='soportes/empresa/7/',
            )
            assert mime_malo['valido'] is False


class TestH02EndurecimientoTransporteYDespliegue:

    def test_produccion_activa_defaults_seguros_sin_variables_tls_explicitas(self, monkeypatch):
        import config.settings as settings_mod

        strong_key = 'xK9#mP2$vL7@nQ4!wR8&zT1*yB6^cF3+dG5_hJ0-kN2=pS4_qW9#mZ3!aX7'
        monkeypatch.setenv('DJANGO_DEBUG', 'False')
        monkeypatch.setenv('DJANGO_SECRET_KEY', strong_key)
        for var in (
            'DJANGO_SECURE_SSL_REDIRECT',
            'DJANGO_SESSION_COOKIE_SECURE',
            'DJANGO_CSRF_COOKIE_SECURE',
            'DJANGO_SECURE_HSTS_SECONDS',
            'DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS',
        ):
            monkeypatch.delenv(var, raising=False)

        try:
            importlib.reload(settings_mod)
            assert settings_mod.SECURE_SSL_REDIRECT is True
            assert settings_mod.SESSION_COOKIE_SECURE is True
            assert settings_mod.CSRF_COOKIE_SECURE is True
            assert settings_mod.SECURE_HSTS_SECONDS >= 31536000
            assert settings_mod.SECURE_HSTS_INCLUDE_SUBDOMAINS is True
        finally:
            monkeypatch.setenv('DJANGO_DEBUG', 'True')
            monkeypatch.setenv('DJANGO_SECRET_KEY', 'django-insecure-test-key-jobdevs-postgresql-migration')
            importlib.reload(settings_mod)

    def test_overlay_tls_produccion_y_aislamiento_http_local(self):
        compose_local = (ROOT / 'docker-compose.yml').read_text(encoding='utf-8')
        assert '127.0.0.1:80:80' in compose_local

        compose_prod_path = ROOT / 'docker-compose.prod.yml'
        nginx_tls_path = ROOT / 'docker' / 'nginx' / 'nginx.tls.conf'
        assert compose_prod_path.exists()
        assert nginx_tls_path.exists()

        compose_prod = compose_prod_path.read_text(encoding='utf-8')
        assert '443:443' in compose_prod
        assert 'nginx.tls.conf' in compose_prod
        assert 'DJANGO_SECURE_SSL_REDIRECT=True' in compose_prod
        assert 'DJANGO_SECURE_PROXY_SSL_HEADER=True' in compose_prod

        nginx_tls = nginx_tls_path.read_text(encoding='utf-8')
        assert 'listen 443 ssl' in nginx_tls
        assert 'return 301 https://$host$request_uri;' in nginx_tls
        assert 'Strict-Transport-Security' in nginx_tls
        assert 'proxy_set_header X-Forwarded-Proto https;' in nginx_tls
        assert '/media/avances/' in nginx_tls
        assert 'jobdevs_sanitized' in nginx_tls
