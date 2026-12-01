"""Shared helpers for audit logs and report export views."""

from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.utils.dateparse import parse_date

from logs.csv_utils import sanitizar_celda_csv as _csv_safe  # noqa: F401
from logs.services import registrar_auditoria

MAX_EXPORT_AUDITORIA = 5000


def _exigir_admin(request):
    if request.user.rol != 'administrador':
        raise PermissionDenied


def _parsear_rango_fechas(fecha_desde, fecha_hasta):
    """Valida fechas AAAA-MM-DD y devuelve (desde, hasta, error_response)."""
    try:
        desde = parse_date(fecha_desde) if fecha_desde else None
        hasta = parse_date(fecha_hasta) if fecha_hasta else None
    except ValueError:
        return None, None, JsonResponse(
            {'error': 'Las fechas deben usar el formato AAAA-MM-DD.'},
            status=400,
        )
    if (fecha_desde and desde is None) or (fecha_hasta and hasta is None):
        return None, None, JsonResponse(
            {'error': 'Las fechas deben usar el formato AAAA-MM-DD.'},
            status=400,
        )
    if desde is not None and hasta is not None and desde > hasta:
        return None, None, JsonResponse(
            {'error': 'La fecha desde no puede ser posterior a la fecha hasta.'},
            status=400,
        )
    return desde, hasta, None




def _registrar_auditoria_reporte(user, nombre, filtros=None):
    detalle = ''
    if filtros:
        activos = ', '.join(f'{k}={v}' for k, v in filtros.items() if v)
        if activos:
            detalle = f' [{activos}]'
    return registrar_auditoria(
        usuario=user,
        accion=f'Generó {nombre}{detalle}',
        tabla_afectada='reportes',
    )
