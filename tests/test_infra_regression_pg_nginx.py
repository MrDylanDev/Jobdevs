"""Regresiones halladas al verificar contra infraestructura real (PostgreSQL 16 + Nginx).

- Nginx: un ``add_header`` dentro de un ``location`` anula los headers heredados
  del ``server``; cada location que declare alguno debe repetir los de seguridad.
- PostgreSQL: ``SELECT ... FOR UPDATE`` falla sobre el lado nullable de un
  LEFT JOIN; SQLite lo ignora, por lo que se protege con una guarda estática.
"""
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CONF_TLS = RAIZ / 'docker' / 'nginx' / 'nginx.tls.conf'

HEADERS_SEGURIDAD = ('X-Frame-Options', 'X-Content-Type-Options')


def _locations(texto):
    patron = re.compile(r'location\s+([^\{]+)\{([^\}]*)\}', re.S)
    return [(m.group(1).strip(), m.group(2)) for m in patron.finditer(texto)]


def test_locations_con_add_header_repiten_headers_de_seguridad():
    texto = CONF_TLS.read_text(encoding='utf-8')
    faltantes = []
    for nombre, cuerpo in _locations(texto):
        headers = re.findall(r'add_header\s+([\w-]+)', cuerpo)
        # /health/ solo fija Content-Type de un "OK" interno
        relevantes = [h for h in headers if h.lower() != 'content-type']
        if not relevantes:
            continue
        for requerido in HEADERS_SEGURIDAD:
            if requerido not in headers:
                faltantes.append(f'{nombre}: falta {requerido}')
    assert not faltantes, faltantes


def test_media_y_static_conservan_hsts_y_nosniff():
    texto = CONF_TLS.read_text(encoding='utf-8')
    bloques = dict(_locations(texto))
    for ruta in ('/static/', '/media/'):
        cuerpo = bloques[ruta]
        assert 'Strict-Transport-Security' in cuerpo, ruta
        assert 'X-Content-Type-Options "nosniff"' in cuerpo, ruta


def test_proxy_no_duplica_headers_de_seguridad_del_upstream():
    for nombre in ('nginx.conf', 'nginx.tls.conf'):
        texto = (CONF_TLS.parent / nombre).read_text(encoding='utf-8')
        for header in (*HEADERS_SEGURIDAD, 'Referrer-Policy'):
            assert f'proxy_hide_header {header};' in texto, (nombre, header)
    assert 'proxy_hide_header Strict-Transport-Security;' in CONF_TLS.read_text(encoding='utf-8')


def test_locations_http_no_pierden_headers_de_seguridad():
    texto = (CONF_TLS.parent / 'nginx.conf').read_text(encoding='utf-8')
    for nombre, cuerpo in _locations(texto):
        headers = re.findall(r'add_header\s+([\w-]+)', cuerpo)
        if any(h.lower() != 'content-type' for h in headers):
            for requerido in HEADERS_SEGURIDAD:
                assert requerido in headers, (nombre, requerido)


def test_channel_layer_redis_explicitamente_permite_lectura_bloqueante():
    import os
    import subprocess
    import sys

    env = {
        key: value for key, value in os.environ.items()
        if key in ('PATH', 'HOME', 'LANG', 'TMPDIR')
    }
    env.update(
        PYTHON_DOTENV_DISABLED='1',
        DJANGO_DEBUG='True',
        USE_REDIS_CHANNEL_LAYER='1',
        DJANGO_CACHE_BACKEND='redis',
    )
    code = (
        'from config.settings import CHANNEL_LAYERS; '
        'host = CHANNEL_LAYERS["default"]["CONFIG"]["hosts"][0]; '
        'assert isinstance(host, dict), "Implicit Redis 8 socket_timeout=5 races Channels blocking receive"; '
        'assert "socket_timeout" in host and host["socket_timeout"] is None; '
        'assert host["socket_connect_timeout"] == 5'
    )
    result = subprocess.run(
        [sys.executable, '-c', code], cwd=RAIZ, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_restablecer_no_filtra_token_en_error_log_de_nginx():
    for nombre in ('nginx.conf', 'nginx.tls.conf'):
        texto = (CONF_TLS.parent / nombre).read_text(encoding='utf-8')
        for ruta, cuerpo in _locations(texto):
            if 'restablecer' in ruta:
                # limit_req/upstream escriben request_uri crudo en error_log;
                # el access_log saneado conserva auditoría de estado/volumen.
                assert 'error_log /dev/null;' in cuerpo, nombre


def test_registrar_avance_bloquea_entregable_solo_en_su_tabla():
    fuente = (RAIZ / 'avances' / 'services.py').read_text(encoding='utf-8')
    assert "Entregable.objects.select_for_update(of=('self',))" in fuente
    assert not re.search(
        r'Entregable\.objects\.select_for_update\(\)\s*\.select_related', fuente
    )
