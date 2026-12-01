"""Servicio de almacenamiento privado con Cloudflare R2 y URLs prefirmadas (S2).

Expone una interfaz mínima para que las vistas y la API puedan solicitar URLs
temporales de subida/descarga sin acoplarse a un proveedor concreto:

- ``esta_configurado_r2()``: indica si hay credenciales completas y boto3.
- ``generar_url_subida_prefirmada()``: URL temporal para ``put_object``.
- ``generar_url_descarga_prefirmada()``: URL temporal para ``get_object``.

Todas las funciones degradan de forma transparente: si R2 no está configurado,
boto3 no está instalado o el proveedor falla, retornan ``None`` para que el
llamador use el almacenamiento local (``MEDIA_ROOT``) en su lugar.
"""

import logging
import re
import uuid

from django.conf import settings

try:  # pragma: no cover - la ausencia de boto3 es un escenario de fallback
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:  # pragma: no cover
    boto3 = None

    class Config:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            self.signature_version = kwargs.get('signature_version')

    class BotoCoreError(Exception):  # type: ignore[no-redef]
        pass

    class ClientError(Exception):  # type: ignore[no-redef]
        pass

logger = logging.getLogger(__name__)

_CARACTERES_INVALIDOS = re.compile(r'[^A-Za-z0-9._-]')

R2_MAX_FILE_SIZE_BYTES_DEFAULT = 5 * 1024 * 1024  # 5 MB
R2_ALLOWED_CONTENT_TYPES = frozenset({
    'application/pdf',
    'image/png',
    'image/jpeg',
})

_REQUERIDOS_R2 = (
    'CLOUDFLARE_R2_ACCOUNT_ID',
    'CLOUDFLARE_R2_ACCESS_KEY_ID',
    'CLOUDFLARE_R2_SECRET_ACCESS_KEY',
    'CLOUDFLARE_R2_BUCKET_NAME',
    'CLOUDFLARE_R2_ENDPOINT_URL',
)


def obtener_tamano_maximo_r2() -> int:
    """Retorna el tamaño máximo permitido en bytes para subidas directas a R2 (M-04)."""
    return int(getattr(settings, 'R2_MAX_FILE_SIZE_BYTES', R2_MAX_FILE_SIZE_BYTES_DEFAULT))


def esta_configurado_r2() -> bool:
    """Retorna ``True`` solo si boto3 está disponible y R2 está completo."""
    if boto3 is None:
        return False
    return all(
        str(getattr(settings, nombre, '') or '').strip()
        for nombre in _REQUERIDOS_R2
    )


def _sanitizar_nombre_archivo(nombre_archivo: str) -> str:
    """Limpia un nombre de archivo para usarlo como sufijo de la key S3."""
    # Se descartan componentes de ruta para evitar traversal (../, /abs, etc.).
    base = str(nombre_archivo or '').replace('\\', '/').rsplit('/', 1)[-1]
    limpio = _CARACTERES_INVALIDOS.sub('_', base).lstrip('._-')
    return limpio or 'archivo'


def obtener_cliente_r2():
    """Construye un cliente S3 apuntando al endpoint de Cloudflare R2."""
    if not esta_configurado_r2():
        return None
    return boto3.client(
        's3',
        endpoint_url=settings.CLOUDFLARE_R2_ENDPOINT_URL,
        aws_access_key_id=settings.CLOUDFLARE_R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.CLOUDFLARE_R2_SECRET_ACCESS_KEY,
        region_name='auto',
        config=Config(signature_version='s3v4'),
    )


def generar_url_subida_prefirmada(
    nombre_archivo: str,
    content_type: str = 'application/pdf',
    prefijo: str = 'soportes',
    expiracion_segundos: int | None = None,
    tamano_bytes: int | None = None,
) -> dict | None:
    """Genera una URL prefirmada de subida (``put_object``) a Cloudflare R2.

    Si se indica ``tamano_bytes`` se firma ``ContentLength``: R2 rechaza cualquier
    subida cuyo tamaño real difiera del declarado y validado por el servidor.
    El tamaño debe estar entre 1 y el máximo configurado (M-04).
    Retorna un dict con ``url``, ``file_key``, ``content_type`` y ``expira_en``,
    o ``None`` si R2 no está configurado o el proveedor falla.
    """
    if not esta_configurado_r2():
        logger.warning(
            "Cloudflare R2 no está configurado; se usará almacenamiento local."
        )
        return None

    max_size = obtener_tamano_maximo_r2()
    tamano_validado = None
    if tamano_bytes is not None:
        tamano_validado = int(tamano_bytes)
        if tamano_validado <= 0 or tamano_validado > max_size:
            raise ValueError(
                f"El tamaño del archivo debe estar entre 1 y {max_size} bytes."
            )

    expiracion = int(
        expiracion_segundos
        if expiracion_segundos is not None
        else getattr(settings, 'R2_UPLOAD_URL_EXPIRACION_SEGUNDOS', 300)
    )

    nombre_limpio = _sanitizar_nombre_archivo(nombre_archivo)
    prefijo_normalizado = str(prefijo or '').strip('/') or 'soportes'
    file_key = f"{prefijo_normalizado}/{uuid.uuid4().hex[:12]}_{nombre_limpio}"

    params = {
        'Bucket': settings.CLOUDFLARE_R2_BUCKET_NAME,
        'Key': file_key,
        'ContentType': content_type,
    }
    if tamano_validado is not None:
        params['ContentLength'] = tamano_validado

    try:
        cliente = obtener_cliente_r2()
        url = cliente.generate_presigned_url(
            'put_object',
            Params=params,
            ExpiresIn=expiracion,
        )
    except (ClientError, BotoCoreError) as exc:
        logger.warning("Fallo generando URL de subida R2: %s", exc)
        return None
    except Exception as exc:  # noqa: BLE001 - degradación transparente
        logger.exception("Error inesperado generando URL de subida R2: %s", exc)
        return None

    resultado = {
        'url': url,
        'file_key': file_key,
        'content_type': content_type,
        'expira_en': expiracion,
    }
    if tamano_validado is not None:
        resultado['content_length'] = tamano_validado
        resultado['max_size_bytes'] = max_size
    return resultado


def validar_objeto_r2(
    file_key: str,
    *,
    prefijo_esperado: str | None = None,
    content_types_permitidos=None,
    max_size_bytes: int | None = None,
) -> dict:
    """Verifica existencia, prefijo, tamaño y MIME de un objeto en R2 vía head_object (M-04)."""
    clave = str(file_key or '').strip()
    if not clave or clave.startswith('/') or '..' in clave.split('/') or '\x00' in clave:
        return {'valido': False, 'error': 'Clave de objeto R2 inválida.'}

    if prefijo_esperado:
        prefijo = str(prefijo_esperado).lstrip('/')
        if not prefijo.endswith('/'):
            prefijo += '/'
        if not clave.startswith(prefijo):
            return {'valido': False, 'error': 'El objeto no pertenece al prefijo autorizado.'}

    if not esta_configurado_r2():
        return {'valido': False, 'error': 'Cloudflare R2 no está configurado.'}

    max_size = int(max_size_bytes) if max_size_bytes is not None else obtener_tamano_maximo_r2()
    permitidos = (
        frozenset(str(ct).lower() for ct in content_types_permitidos)
        if content_types_permitidos is not None
        else R2_ALLOWED_CONTENT_TYPES
    )

    try:
        cliente = obtener_cliente_r2()
        head = cliente.head_object(
            Bucket=settings.CLOUDFLARE_R2_BUCKET_NAME,
            Key=clave,
        )
    except (ClientError, BotoCoreError) as exc:
        logger.warning("head_object falló para %s: %s", clave, exc)
        return {'valido': False, 'error': 'El objeto no existe o no es accesible en R2.'}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error inesperado validando objeto R2 %s: %s", clave, exc)
        return {'valido': False, 'error': 'No se pudo validar el objeto en R2.'}

    content_length = int(head.get('ContentLength') or 0)
    if content_length <= 0 or content_length > max_size:
        return {
            'valido': False,
            'error': f'El tamaño del objeto ({content_length} B) excede el límite permitido ({max_size} B).',
        }

    raw_ct = str(head.get('ContentType') or '').split(';', 1)[0].strip().lower()
    if raw_ct not in permitidos:
        return {'valido': False, 'error': f'Tipo MIME real no admitido: {raw_ct or "desconocido"}.'}

    return {
        'valido': True,
        'file_key': clave,
        'content_length': content_length,
        'content_type': raw_ct,
        'etag': head.get('ETag'),
    }


def generar_url_descarga_prefirmada(
    file_key: str,
    expiracion_segundos: int | None = None,
) -> str | None:
    """Genera una URL prefirmada de descarga (``get_object``) de Cloudflare R2.

    Retorna la URL firmada o ``None`` si R2 no está configurado o falla.
    """
    if not esta_configurado_r2():
        logger.warning(
            "Cloudflare R2 no está configurado; se usará almacenamiento local."
        )
        return None

    expiracion = int(
        expiracion_segundos
        if expiracion_segundos is not None
        else getattr(settings, 'R2_DOWNLOAD_URL_EXPIRACION_SEGUNDOS', 900)
    )

    try:
        cliente = obtener_cliente_r2()
        return cliente.generate_presigned_url(
            'get_object',
            Params={
                'Bucket': settings.CLOUDFLARE_R2_BUCKET_NAME,
                'Key': file_key,
            },
            ExpiresIn=expiracion,
        )
    except (ClientError, BotoCoreError) as exc:
        logger.warning("Fallo generando URL de descarga R2: %s", exc)
        return None
    except Exception as exc:  # noqa: BLE001 - degradación transparente
        logger.exception("Error inesperado generando URL de descarga R2: %s", exc)
        return None
