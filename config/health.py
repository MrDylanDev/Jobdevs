"""Liveness and readiness probes for orchestrators and Datadog Agent checks.

- ``/healthz/``: the process is up and serving requests. No dependency checks, so a
  broken database never makes an orchestrator restart a healthy web process.
- ``/readyz/``: the process can do useful work. Verifies database, cache and the
  Celery broker. Responses never include exception details; failures are logged
  server-side and surfaced as ``"error"`` per component with HTTP 503.
"""

import logging
import uuid

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

logger = logging.getLogger(__name__)

BROKER_TIMEOUT_SECONDS = 2


def _check_database():
    with connection.cursor() as cursor:
        cursor.execute('SELECT 1')
        cursor.fetchone()


def _check_cache():
    """Round-trip a value: django-redis runs with IGNORE_EXCEPTIONS, so a dead Redis
    returns ``None`` silently and only a write/read comparison can detect it."""
    clave = f'healthcheck:{uuid.uuid4().hex}'
    cache.set(clave, 'ok', 5)
    try:
        if cache.get(clave) != 'ok':
            raise RuntimeError('cache round-trip failed')
    finally:
        cache.delete(clave)


def _check_broker():
    from config.celery import app as celery_app

    with celery_app.connection_for_write() as conexion:
        conexion.ensure_connection(max_retries=1, timeout=BROKER_TIMEOUT_SECONDS)


def _checks():
    return {
        'database': _check_database,
        'cache': _check_cache,
        'broker': _check_broker,
    }


@never_cache
@require_safe
def healthz(request):
    return JsonResponse({'status': 'ok'})


@never_cache
@require_safe
def readyz(request):
    resultados = {}
    for nombre, comprobar in _checks().items():
        try:
            comprobar()
            resultados[nombre] = 'ok'
        except Exception:
            logger.exception('Readiness check falló: %s', nombre)
            resultados[nombre] = 'error'

    listo = all(estado == 'ok' for estado in resultados.values())
    return JsonResponse(
        {'status': 'ok' if listo else 'unavailable', 'checks': resultados},
        status=200 if listo else 503,
    )
