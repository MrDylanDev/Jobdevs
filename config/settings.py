

import importlib.util
import os
from pathlib import Path

from django.core.management.utils import get_random_secret_key
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY')
DEBUG = os.environ.get('DJANGO_DEBUG', 'False') == 'True'
ALLOWED_HOSTS = [h.strip() for h in os.environ.get('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',') if h.strip()]

if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = get_random_secret_key()
    else:
        raise ValueError("DJANGO_SECRET_KEY es obligatorio en producción. Verifica tu archivo .env")
elif not DEBUG and (
    len(SECRET_KEY) <= 50
    or SECRET_KEY.startswith('django-insecure-')
    or len(set(SECRET_KEY)) < 10
):
    raise ValueError(
        "DJANGO_SECRET_KEY en producción debe ser una clave criptográfica fuerte (> 50 caracteres, >= 10 caracteres únicos y sin prefijo 'django-insecure-')."
    )

# Control de auto-registro público (modo piloto=True, modo institucional SENA=False)
ALLOW_PUBLIC_REGISTRATION = os.environ.get('ALLOW_PUBLIC_REGISTRATION', 'True').lower() in (
    '1', 'true', 'yes', 'on',
)
DIAS_LIMITE_VERIFICACION_PILOTO = max(
    1,
    int(os.environ.get('DIAS_LIMITE_VERIFICACION_PILOTO', '3')),
)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'channels',
    'usuarios',
    'proyectos',
    'postulaciones',
    'contrataciones',
    'avances',
    'mensajes',
    'notificaciones',
    'favoritos',
    'logs',
    'disputas',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    # Sirve /static/ desde la propia app: en plataformas sin nginx (p. ej. Azure Container Apps)
    # nadie más lo hace. Con nginx delante sigue funcionando igual.
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.locale.LocaleMiddleware',
    # Después de LocaleMiddleware: fija el idioma por defecto en las URLs sin
    # prefijo, para que Accept-Language no decida el contenido de "/".
    'config.middleware_idioma.IdiomaPorDefectoSinPrefijo',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'usuarios.middleware.UsuarioActivoMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]


# Recarga automática del navegador solo en desarrollo si está instalado
if DEBUG and importlib.util.find_spec('django_browser_reload') is not None:
    INSTALLED_APPS += ['django_browser_reload']
    MIDDLEWARE += ['django_browser_reload.middleware.BrowserReloadMiddleware']

ROOT_URLCONF = 'config.urls'
ASGI_APPLICATION = 'config.asgi.application'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.template.context_processors.i18n',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

_db_engine = os.environ.get('DB_ENGINE', 'django.db.backends.postgresql')
if _db_engine in ('postgresql', 'postgres'):
    _db_engine = 'django.db.backends.postgresql'
elif _db_engine == 'mysql':
    _db_engine = 'django.db.backends.mysql'
elif _db_engine in ('sqlite', 'sqlite3'):
    _db_engine = 'django.db.backends.sqlite3'

DATABASES = {
    'default': {
        'ENGINE': _db_engine,
        'NAME': os.environ.get('DB_NAME', 'teir_db'),
        'USER': os.environ.get('DB_USER', 'postgres'),
        'PASSWORD': os.environ.get('DB_PASSWORD', 'postgres'),
        'HOST': os.environ.get('DB_HOST', '127.0.0.1'),
        'PORT': os.environ.get('DB_PORT', '5432'),
        # RNF-10: reutilización de conexiones (pooling a nivel de Django)
        # mantiene conexiones vivas entre requests y verifica su salud.
        'CONN_MAX_AGE': int(os.environ.get('DB_CONN_MAX_AGE', '60')),
        'CONN_HEALTH_CHECKS': True,
    }
}

# RNF-14 (Disponibilidad): respaldos y recuperación de la base de datos
# Directorio donde se escriben los respaldos (fuera de control de versiones).
BACKUP_DIR = Path(os.environ.get('DJANGO_BACKUP_DIR', BASE_DIR / 'backups'))
# Política de retención: capa diaria (se conservan todos), capa semanal
# (el más reciente de cada semana) y purga de lo más antiguo que el total.
BACKUP_RETENTION_DAILY_DAYS = int(os.environ.get('BACKUP_RETENTION_DAILY_DAYS', '7'))
BACKUP_RETENTION_TOTAL_DAYS = int(os.environ.get('BACKUP_RETENTION_TOTAL_DAYS', '30'))
# Objetivo del RNF-14: reconstruir el esquema en un servidor nuevo en < 5 minutos.
DB_RECOVERY_TARGET_SECONDS = int(os.environ.get('DB_RECOVERY_TARGET_SECONDS', '300'))

AUTHENTICATION_BACKENDS = [
    'usuarios.backends.UsuarioAuthBackend',
]

REDIS_URL = os.environ.get('REDIS_URL', 'redis://127.0.0.1:6379/0')
_cache_backend = os.environ.get(
    'DJANGO_CACHE_BACKEND',
    'redis' if (not DEBUG or _db_engine == 'django.db.backends.postgresql') else 'locmem',
)

if _cache_backend == 'redis':
    CACHES = {
        'default': {
            'BACKEND': 'django_redis.cache.RedisCache',
            'LOCATION': REDIS_URL,
            'OPTIONS': {
                'CLIENT_CLASS': 'django_redis.client.DefaultClient',
                'IGNORE_EXCEPTIONS': True,
            }
        }
    }
elif _cache_backend == 'db':
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
            'LOCATION': 'teir_cache_table',
        }
    }
else:
    if not DEBUG:
        import warnings
        warnings.warn(
            'LocMemCache activo con DEBUG=False: el rate limit y la caché no se comparten entre workers.',
            RuntimeWarning,
            stacklevel=2,
        )
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        }
    }

# Django Channels - Channel Layer
if os.environ.get('USE_REDIS_CHANNEL_LAYER', '1' if _cache_backend == 'redis' else '0') == '1':
    CHANNEL_LAYERS = {
        'default': {
            'BACKEND': 'channels_redis.core.RedisChannelLayer',
            'CONFIG': {
                # redis-py >=8 usa socket_timeout=5 por defecto, que compite
                # con BZPOPMIN (5 s) de Channels y corta sockets inactivos.
                # Mantener timeout de conexión sin limitar la lectura bloqueante.
                'hosts': [{
                    'address': REDIS_URL,
                    'socket_timeout': None,
                    'socket_connect_timeout': 5,
                }],
            },
        },
    }
else:
    CHANNEL_LAYERS = {
        'default': {
            'BACKEND': 'channels.layers.InMemoryChannelLayer',
        },
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 8},
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
    {
        'NAME': 'usuarios.validators.ComplexPasswordValidator',
    },
]

PASSWORD_HASHERS = [
    'django.contrib.auth.hashers.PBKDF2PasswordHasher',
    'django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher',
    'django.contrib.auth.hashers.Argon2PasswordHasher',
    'django.contrib.auth.hashers.BCryptSHA256PasswordHasher',
]

LANGUAGE_CODE = 'es-co'

# Internacionalización: la landing y las pantallas de acceso se ofrecen en
# español (por defecto) e inglés. El español sigue en / y el inglés en /en/.
LANGUAGES = [
    # El código de la variante por defecto tiene que coincidir con LANGUAGE_CODE:
    # con prefix_default_language=False, la lengua por defecto no lleva prefijo.
    ('es-co', 'Español'),
    ('en', 'English'),
]
LOCALE_PATHS = [BASE_DIR / 'locale']
TIME_ZONE = 'America/Bogota'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage'},
}
# Servir /media/ desde la app, solo para demos sin nginx ni almacenamiento externo.
# Django lo desaconseja en producción real: ahí usa nginx o un almacenamiento de objetos.
SERVE_MEDIA_FROM_APP = os.environ.get('DJANGO_SERVE_MEDIA', 'False') == 'True'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
# WhiteNoise avisa en cada arranque si el directorio no existe (antes de collectstatic).
STATIC_ROOT.mkdir(parents=True, exist_ok=True)

# Media Files Settings
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'
PRIVATE_MEDIA_ROOT = Path(os.environ.get('DJANGO_PRIVATE_MEDIA_ROOT') or (BASE_DIR / 'private_media'))

# Observabilidad: logs técnicos del servidor (SCRUM-317 / HU-A18)
# Los logs rotativos viven fuera de control de versiones (var/ está en .gitignore).
LOGS_DIR = BASE_DIR / 'var' / 'log'
LOGS_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE_APP = Path(os.environ.get('DJANGO_LOG_FILE', LOGS_DIR / 'jobdevs.log'))

DD_TRACE_ENABLED = os.environ.get('DD_TRACE_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes')
LOG_FORMAT = os.environ.get('LOG_FORMAT', 'json' if DD_TRACE_ENABLED else 'verbose').strip().lower()
if LOG_FORMAT not in ('verbose', 'json'):
    LOG_FORMAT = 'verbose'

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {
        'redact_sensitive_tokens': {
            '()': 'config.log_filters.SensitiveTokenRedactionFilter',
        },
        'datadog_trace': {
            '()': 'config.logging_utils.DatadogTraceFilter',
        },
    },
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {name} {module} {message}',
            'style': '{',
        },
        'json': {
            '()': 'config.logging_utils.JsonLogFormatter',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': LOG_FORMAT,
            # La redaccion va primero: ningun token llega al JSON ni al formato verbose.
            'filters': ['redact_sensitive_tokens', 'datadog_trace'],
        },
        'file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOG_FILE_APP),
            'maxBytes': 5 * 1024 * 1024,
            'backupCount': 3,
            'formatter': LOG_FORMAT,
            # La redaccion va primero: ningun token llega al JSON ni al formato verbose.
            'filters': ['redact_sensitive_tokens', 'datadog_trace'],
            'encoding': 'utf-8',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': os.environ.get('ROOT_LOG_LEVEL', 'WARNING'),
    },
    'loggers': {
        'django': {
            'handlers': ['file', 'console'],
            'level': os.environ.get('DJANGO_LOG_LEVEL', 'INFO'),
            'propagate': False,
        },
        'usuarios': {
            'handlers': ['file', 'console'],
            'level': os.environ.get('USUARIOS_LOG_LEVEL', 'INFO'),
            'propagate': False,
        },
        'config': {
            'handlers': ['file', 'console'],
            'level': os.environ.get('DJANGO_LOG_LEVEL', 'INFO'),
            'propagate': False,
        },
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_USER_MODEL = 'usuarios.Usuario'

SESSION_COOKIE_AGE = 3600  # 1 hora
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True  # Expira al cerrar navegador
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
_csrf_origins = os.environ.get('DJANGO_CSRF_TRUSTED_ORIGINS')
if _csrf_origins:
    CSRF_TRUSTED_ORIGINS = [o.strip() for o in _csrf_origins.split(',') if o.strip()]
elif DEBUG:
    CSRF_TRUSTED_ORIGINS = [
        'http://localhost',
        'http://127.0.0.1',
        'http://localhost:8000',
        'http://127.0.0.1:8000',
    ]
else:
    CSRF_TRUSTED_ORIGINS = []

# Hardening de Seguridad HTTP, SSL/TLS, Cookies y Cargas (SCRUM-475)
# Capa 1: Transporte y Red (SSL/TLS & HSTS) — seguros por defecto cuando DEBUG=False (override por env)
_prod_default = 'False' if DEBUG else 'True'
SECURE_SSL_REDIRECT = os.environ.get('DJANGO_SECURE_SSL_REDIRECT', _prod_default) == 'True'
if os.environ.get('DJANGO_SECURE_PROXY_SSL_HEADER', _prod_default) == 'True':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
_hsts_raw = os.environ.get('DJANGO_SECURE_HSTS_SECONDS')
SECURE_HSTS_SECONDS = int(_hsts_raw) if _hsts_raw not in (None, '') else (0 if DEBUG else 31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get('DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS', _prod_default) == 'True'
SECURE_HSTS_PRELOAD = os.environ.get('DJANGO_SECURE_HSTS_PRELOAD', 'False') == 'True'

# Capa 2: Cabeceras HTTP del Navegador
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin'

# Capa 3: Cookies seguras en HTTPS — activas por defecto cuando DEBUG=False (override por env)
SESSION_COOKIE_SECURE = os.environ.get('DJANGO_SESSION_COOKIE_SECURE', _prod_default) == 'True'
CSRF_COOKIE_SECURE = os.environ.get('DJANGO_CSRF_COOKIE_SECURE', _prod_default) == 'True'

# Capa 7: Cuotas de memoria y permisos seguros de archivos subidos
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024  # 10 MB
FILE_UPLOAD_MAX_MEMORY_SIZE = 2621440  # 2.5 MB (default de Django)
FILE_UPLOAD_PERMISSIONS = 0o644
FILE_UPLOAD_DIRECTORY_PERMISSIONS = 0o755

from django.contrib.messages import constants as messages

MESSAGE_TAGS = {
    messages.DEBUG: 'secondary',
    messages.INFO: 'info',
    messages.SUCCESS: 'success',
    messages.WARNING: 'warning',
    messages.ERROR: 'danger',
}

# Configuración de redirección de login
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'inicio'
LOGOUT_REDIRECT_URL = 'login'

# Configuración de Email
# En desarrollo: los emails se imprimen en la consola del servidor
# En producción: configurar EMAIL_HOST, EMAIL_PORT, etc. en .env
EMAIL_BACKEND = os.environ.get(
    'EMAIL_BACKEND',
    'django.core.mail.backends.console.EmailBackend'
)
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'smtp.gmail.com')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', 587))
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', 'True') == 'True'
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'JobDevs <noreply@jobdevs.edu.co>')

# Reglas de negocio del panel administrador
# SCRUM-315 (HU-A07): días sin avances tras los cuales un proyecto en desarrollo
# se marca como inactivo en las alertas del panel de administración.
PROYECTO_DIAS_ALERTA_RETRASO = int(os.environ.get('PROYECTO_DIAS_ALERTA_RETRASO', '15'))

# Celery Configuration (SCRUM-196 / SCRUM-197)
CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', REDIS_URL)
CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', REDIS_URL)
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60

# Celery Beat Periodic Tasks (SCRUM-200)
from celery.schedules import crontab

CELERY_BEAT_SCHEDULE = {
    'purgar-notificaciones-medianoche': {
        'task': 'notificaciones.purgar_notificaciones_antiguas',
        'schedule': crontab(hour=0, minute=0),
        'kwargs': {'dias': 30, 'incluir_no_leidas': False},
    },
    'expirar-negociaciones-vencidas': {
        'task': 'postulaciones.expirar_negociaciones_vencidas',
        'schedule': crontab(minute='*/30'),
    },
    'avisos-cumplimiento-diario': {
        'task': 'notificaciones.enviar_avisos_cumplimiento',
        'schedule': crontab(hour=0, minute=0),
    },
    'depurar-cuentas-sin-verificar-diario': {
        'task': 'usuarios.depurar_cuentas_sin_verificar',
        'schedule': crontab(hour=3, minute=0),
    },
}

# Cloudflare R2 — Almacenamiento privado con URLs prefirmadas
# Soporte para almacenamiento de documentos privados en Cloudflare R2 mediante
# URLs prefirmadas temporales. Si las credenciales no están configuradas, el
# servicio degrada de forma transparente al almacenamiento local (MEDIA_ROOT).
CLOUDFLARE_R2_ACCOUNT_ID = os.environ.get('CLOUDFLARE_R2_ACCOUNT_ID', '')
CLOUDFLARE_R2_ACCESS_KEY_ID = os.environ.get('CLOUDFLARE_R2_ACCESS_KEY_ID', '')
CLOUDFLARE_R2_SECRET_ACCESS_KEY = os.environ.get('CLOUDFLARE_R2_SECRET_ACCESS_KEY', '')
CLOUDFLARE_R2_BUCKET_NAME = os.environ.get('CLOUDFLARE_R2_BUCKET_NAME', '')
CLOUDFLARE_R2_ENDPOINT_URL = os.environ.get(
    'CLOUDFLARE_R2_ENDPOINT_URL',
    f"https://{CLOUDFLARE_R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
    if CLOUDFLARE_R2_ACCOUNT_ID else '',
)
R2_UPLOAD_URL_EXPIRACION_SEGUNDOS = int(
    os.environ.get('R2_UPLOAD_URL_EXPIRACION_SEGUNDOS', '300')
)
R2_DOWNLOAD_URL_EXPIRACION_SEGUNDOS = int(
    os.environ.get('R2_DOWNLOAD_URL_EXPIRACION_SEGUNDOS', '900')
)
