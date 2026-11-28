"""Activity log query and technical log viewer endpoints."""

from collections import deque

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.utils import timezone

from config.http import espera_json
from logs.models import LogAuditoria
from usuarios.decorators import requiere_rol

from ._helpers import _exigir_admin, _parsear_rango_fechas


@login_required
def historial_actividad(request):
    """Consulta filtrable adicional de la bitácora para administración."""
    _exigir_admin(request)

    logs = LogAuditoria.objects.select_related('usuario').order_by('-fecha_hora')
    usuario = request.GET.get('usuario', '').strip()
    tipo = request.GET.get('tipo', '').strip()
    accion = request.GET.get('accion', '').strip()
    desde_texto = request.GET.get('desde', '').strip()
    hasta_texto = request.GET.get('hasta', '').strip()

    if usuario:
        if usuario.isdigit():
            logs = logs.filter(usuario_id=int(usuario))
        else:
            logs = logs.filter(usuario__username__icontains=usuario)
    if tipo:
        logs = logs.filter(tabla_afectada__iexact=tipo)
    if accion:
        logs = logs.filter(accion__icontains=accion)

    desde, hasta, error_fechas = _parsear_rango_fechas(desde_texto, hasta_texto)
    if error_fechas is not None:
        return error_fechas
    if desde:
        logs = logs.filter(fecha_hora__date__gte=desde)
    if hasta:
        logs = logs.filter(fecha_hora__date__lte=hasta)

    total = logs.count()
    resultados = list(logs[:200])
    return JsonResponse({
        'total': total,
        'resultados': [
            {
                'id': log.id,
                'usuario': log.usuario.username if log.usuario else 'Sistema',
                'accion': log.accion,
                'tipo': log.tabla_afectada,
                'registro_id': log.registro_id,
                'valor_anterior': log.valor_anterior,
                'valor_nuevo': log.valor_nuevo,
                'fecha_hora': timezone.localtime(log.fecha_hora).isoformat(),
            }
            for log in resultados
        ],
    })


@login_required
@requiere_rol('administrador', raise_exception=True)
def visor_logs_tecnicos(request):
    """SCRUM-317 (HU-A18): últimas líneas del log técnico, solo administradores."""

    try:
        lineas = int(request.GET.get('lineas', 100))
    except (TypeError, ValueError):
        lineas = 100
    lineas = max(20, min(lineas, 500))

    LogAuditoria.objects.create(
        usuario=request.user,
        accion=f"Consultó visor de logs técnicos ({lineas} líneas)",
        tabla_afectada='logs_tecnicos',
    )

    archivo = settings.LOG_FILE_APP
    try:
        with open(archivo, encoding='utf-8', errors='replace') as f:
            lineas_leidas = [linea.rstrip('\n') for linea in deque(f, maxlen=lineas)]
    except OSError:
        lineas_leidas = ["(Archivo de log técnico jobdevs.log inicializándose...)"]

    if espera_json(request, allow_format_param=True):
        return JsonResponse({
            'lineas': lineas_leidas,
            'total': len(lineas_leidas),
            'archivo': 'jobdevs.log',
        })

    return HttpResponse(
        "\n".join(lineas_leidas),
        content_type='text/plain; charset=utf-8',
    )
