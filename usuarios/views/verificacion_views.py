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


@login_required
@require_POST
def api_generar_url_subida_prefirmada(request):
    """Genera una URL prefirmada de subida directa a Cloudflare R2 para soportes de verificación."""
    if not esta_configurado_r2():
        return JsonResponse({
            'r2_disponible': False,
            'mensaje': (
                'Almacenamiento Cloudflare R2 no configurado en este entorno. '
                'Utilice el flujo multipart tradicional.'
            ),
        }, status=503)

    try:
        data = json.loads(request.body) if request.body else request.POST
    except (json.JSONDecodeError, UnicodeDecodeError):
        data = request.POST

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
        'upload': resultado,
    })
