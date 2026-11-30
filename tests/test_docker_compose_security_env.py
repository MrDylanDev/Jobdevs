"""Guard: the HTTP-only compose stack must declare its HTTPS-related env explicitly.

config.settings turns SSL redirect, Secure cookies and HSTS on by default when
DEBUG=False. docker-compose.yml publishes nginx over plain HTTP, so without
explicit overrides the stack would redirect to an unreachable https:// origin.
"""

from pathlib import Path

COMPOSE = Path(__file__).resolve().parent.parent / 'docker-compose.yml'

REQUIRED_WEB_ENV = (
    'DJANGO_SECURE_SSL_REDIRECT',
    'DJANGO_SECURE_PROXY_SSL_HEADER',
    'DJANGO_SESSION_COOKIE_SECURE',
    'DJANGO_CSRF_COOKIE_SECURE',
    'DJANGO_SECURE_HSTS_SECONDS',
)


def _web_service_block():
    text = COMPOSE.read_text(encoding='utf-8')
    inicio = text.index('\n  web:\n')
    fin = text.index('\n  # ----', inicio)
    return text[inicio:fin]


def test_compose_web_declares_https_env_explicitly():
    bloque = _web_service_block()
    faltantes = [var for var in REQUIRED_WEB_ENV if f'- {var}=' not in bloque]
    assert not faltantes, f'docker-compose.yml (web) no declara: {faltantes}'
