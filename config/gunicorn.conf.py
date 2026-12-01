"""Configuración de Gunicorn/Uvicorn con redacción de tokens de recuperación (M-06)."""

logconfig_dict = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {
        'redact_sensitive_tokens': {
            '()': 'config.log_filters.SensitiveTokenRedactionFilter',
        },
    },
    'formatters': {
        'generic': {
            'format': '%(asctime)s [%(process)d] [%(levelname)s] %(name)s: %(message)s',
            'datefmt': '[%Y-%m-%d %H:%M:%S %z]',
            'class': 'logging.Formatter',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'generic',
            'filters': ['redact_sensitive_tokens'],
            'stream': 'ext://sys.stdout',
        },
        'error_console': {
            'class': 'logging.StreamHandler',
            'formatter': 'generic',
            'filters': ['redact_sensitive_tokens'],
            'stream': 'ext://sys.stderr',
        },
    },
    'loggers': {
        'gunicorn.error': {
            'level': 'INFO',
            'handlers': ['error_console'],
            'propagate': False,
        },
        'gunicorn.access': {
            'level': 'INFO',
            'handlers': ['console'],
            'propagate': False,
        },
        'uvicorn.error': {
            'level': 'INFO',
            'handlers': ['error_console'],
            'propagate': False,
        },
        'uvicorn.access': {
            'level': 'INFO',
            'handlers': ['console'],
            'propagate': False,
        },
    },
}
