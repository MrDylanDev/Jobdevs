"""Opt-in Datadog APM (ddtrace) bootstrap for ASGI and Celery processes."""

import logging
import os

logger = logging.getLogger(__name__)

_INITIALIZED = False


def is_datadog_enabled() -> bool:
    """Return True when DD_TRACE_ENABLED is truthy in the environment."""
    return os.environ.get('DD_TRACE_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes')


def init_datadog() -> bool:
    """Initialize ddtrace instrumentation when explicitly enabled and installed.

    Safe no-op when disabled or when ``ddtrace`` is not installed in the image.
    """
    global _INITIALIZED
    if _INITIALIZED:
        return True
    if not is_datadog_enabled():
        return False

    try:
        from ddtrace import patch
    except ImportError:
        logger.warning(
            'DD_TRACE_ENABLED está activo pero ddtrace no está instalado. '
            'Construye la imagen con --build-arg INSTALL_DATADOG=true o instala ddtrace.'
        )
        return False

    patch(
        django=True,
        psycopg=True,
        redis=True,
        celery=True,
        httpx=True,
        logging=True,
    )
    _INITIALIZED = True
    logger.info(
        'Datadog APM inicializado (service=%s, env=%s, version=%s).',
        os.environ.get('DD_SERVICE', 'jobdevs'),
        os.environ.get('DD_ENV', 'development'),
        os.environ.get('DD_VERSION', '1.0.0'),
    )
    return True
