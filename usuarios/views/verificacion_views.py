"""Verification document delivery, presigned R2 uploads, and view re-exports."""

import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from ..models import PerfilDesarrollador, PerfilEmpresa
from ..services_storage import (
    esta_configurado_r2,
    generar_url_descarga_prefirmada,
    generar_url_subida_prefirmada,
)
from .verificacion_desarrollador import (
    _respuesta_verificacion_inline,
    admin_resolver_verificacion_desarrollador,
    solicitar_verificacion_desarrollador,
)
from .verificacion_empresa import (
    MAX_SOPORTE_BYTES,
    _validar_solicitud,
    admin_resolver_verificacion_empresa,
    solicitar_verificacion_empresa,
)

__all__ = [
    'MAX_SOPORTE_BYTES',
    '_respuesta_verificacion_inline',
    '_validar_solicitud',
    'admin_resolver_verificacion_desarrollador',
    'admin_resolver_verificacion_empresa',
    'api_generar_url_subida_prefirmada',
    'descargar_documento_soporte_desarrollador',
    'descargar_documento_soporte_empresa',
    'solicitar_verificacion_desarrollador',
    'solicitar_verificacion_empresa',
]


def _servir_documento_soporte(request, perfil):
    """Serve a private verification PDF via R2 presigned redirect or local FileResponse."""
    if request.user.rol != 'administrador' and request.user.pk != perfil.usuario_id:
        raise PermissionDenied
    if not perfil.documento_soporte:
        raise Http404('Documento no disponible.')
    if esta_configurado_r2():
        url_r2 = generar_url_descarga_prefirmada(perfil.documento_soporte.name)
        if url_r2:
            return redirect(url_r2)
    try:
        archivo = perfil.documento_soporte.open('rb')
    except FileNotFoundError as err:
        raise Http404('Documento no disponible.') from err
    return FileResponse(archivo, content_type='application/pdf')


@login_required
def descargar_documento_soporte_empresa(request, perfil_id):
    """Sirve el documento de soporte (privado) al administrador o a la empresa dueña."""
    perfil = get_object_or_404(PerfilEmpresa, id=perfil_id)
    return _servir_documento_soporte(request, perfil)


@login_required
def descargar_documento_soporte_desarrollador(request, perfil_id):
    """Sirve de forma privada el documento soporte SENA al administrador o al aprendiz titular."""
    perfil = get_object_or_404(PerfilDesarrollador, id=perfil_id)
    return _servir_documento_soporte(request, perfil)


PREFIJO_EVIDENCIAS_AVANCE = 'avances/evidencias'
MAX_EVIDENCIA_AVANCE_BYTES = 10 * 1024 * 1024  # 10 MB, igual que el límite del formulario


def _resolver_prefijo_subida(usuario, prefijo_solicitado):
    """Traduce el prefijo pedido por el cliente a uno permitido, o ``None`` si no lo es.

    Lista blanca: ``soportes/<rol del usuario>`` (por defecto) y, solo para
    desarrolladores, ``avances/evidencias`` (se aísla por usuario).
    """
    solicitado = str(prefijo_solicitado or '').strip('/')
    soportes = f"soportes/{usuario.rol}"
    if not solicitado or solicitado == soportes:
        return soportes
    if solicitado == PREFIJO_EVIDENCIAS_AVANCE and usuario.rol == 'desarrollador':
        return f"{PREFIJO_EVIDENCIAS_AVANCE}/{usuario.id}"
    return None


_FINALIDAD_R2_POR_ROL = {
    'empresa': 'verificacion_empresa',
    'desarrollador': 'verificacion_desarrollador',
}
_FINALIDADES_R2_VALIDAS = frozenset(_FINALIDAD_R2_POR_ROL.values())

@login_required
@require_POST
def api_generar_url_subida_prefirmada(request):
    """Genera una URL prefirmada de subida directa a Cloudflare R2 para soportes de verificación."""
    from django.conf import settings as django_settings
    from django.core.cache import cache

    if not esta_configurado_r2():
        return JsonResponse({
            'r2_disponible': False,
            'mensaje': (
                'Almacenamiento Cloudflare R2 no configurado en este entorno. '
                'Utilice el flujo multipart tradicional.'
            ),
        }, status=503)

    finalidad_permitida = _FINALIDAD_R2_POR_ROL.get(request.user.rol)
    if not finalidad_permitida:
        return JsonResponse(
            {'error': 'Tu rol no está autorizado para solicitar subidas directas de verificación.'},
            status=403,
        )

    try:
        data = json.loads(request.body) if request.body else request.POST
    except (json.JSONDecodeError, UnicodeDecodeError):
        data = request.POST

    finalidad = str(data.get('finalidad', '') or '').strip().lower() or finalidad_permitida
    if finalidad not in _FINALIDADES_R2_VALIDAS:
        return JsonResponse({'error': 'Finalidad de subida no válida.'}, status=400)
    if finalidad != finalidad_permitida:
        return JsonResponse(
            {'error': 'No estás autorizado para solicitar subidas con esa finalidad.'},
            status=403,
        )

    nombre_archivo = str(data.get('nombre_archivo', '') or '').strip()
    content_type = str(data.get('content_type', 'application/pdf') or '').strip().lower()

    if not nombre_archivo:
        return JsonResponse({'error': 'nombre_archivo es requerido.'}, status=400)

    ext = nombre_archivo.rsplit('.', 1)[-1].lower() if '.' in nombre_archivo else ''
    if ext not in ('pdf', 'png', 'jpg', 'jpeg', 'zip'):
        return JsonResponse(
            {'error': 'Extensión de archivo no permitida. Solo se admiten PDF, PNG, JPG y ZIP.'},
            status=400,
        )

    content_types_permitidos = (
        'application/pdf',
        'image/png',
        'image/jpeg',
        'application/zip',
        'application/x-zip-compressed',
    )
    # Algunos navegadores reportan los ZIP como octet-stream: solo se acepta para esa extensión.
    es_zip_generico = content_type == 'application/octet-stream' and ext == 'zip'
    if content_type not in content_types_permitidos and not es_zip_generico:
        return JsonResponse({'error': 'Tipo MIME no admitido.'}, status=400)
    mime_por_extension = {
        'pdf': ('application/pdf',),
        'png': ('image/png',),
        'jpg': ('image/jpeg',),
        'jpeg': ('image/jpeg',),
        'zip': ('application/zip', 'application/x-zip-compressed', 'application/octet-stream'),
    }
    if content_type not in mime_por_extension.get(ext, ()):
        return JsonResponse(
            {'error': 'El tipo MIME no coincide con la extensión del archivo.'},
            status=400,
        )

    prefijo = _resolver_prefijo_subida(request.user, data.get('prefijo'))
    if prefijo is None:
        return JsonResponse({'error': 'Prefijo de subida no permitido.'}, status=400)

    try:
        tamano = int(data.get('tamano'))
    except (TypeError, ValueError):
        return JsonResponse({'error': 'tamano es requerido y debe ser un entero.'}, status=400)
    if tamano <= 0:
        return JsonResponse({'error': 'El archivo está vacío.'}, status=400)
    maximo = MAX_EVIDENCIA_AVANCE_BYTES if prefijo.startswith(PREFIJO_EVIDENCIAS_AVANCE) else MAX_SOPORTE_BYTES
    if tamano > maximo:
        return JsonResponse(
            {'error': f'El archivo supera el máximo de {maximo // (1024 * 1024)} MB.'},
            status=400,
        )

    cuota_max = int(getattr(django_settings, 'R2_UPLOAD_QUOTA_POR_HORA', 10))
    cuota_ventana = 3600
    cuota_key = f'r2_upload_quota:{request.user.id}'
    usados = cache.get(cuota_key, 0)
    if usados >= cuota_max:
        resp_429 = JsonResponse(
            {'error': 'Has superado la cuota temporal de solicitudes de subida. Intenta más tarde.'},
            status=429,
        )
        resp_429['Retry-After'] = str(cuota_ventana)
        return resp_429
    cache.set(cuota_key, usados + 1, cuota_ventana)

    resultado = generar_url_subida_prefirmada(
        nombre_archivo=nombre_archivo,
        content_type=content_type,
        prefijo=prefijo,
        tamano_bytes=tamano,
    )

    if not resultado:
        return JsonResponse({'error': 'No se pudo generar la URL de subida.'}, status=500)

    return JsonResponse({
        'r2_disponible': True,
        'finalidad': finalidad,
        'upload': resultado,
    })
