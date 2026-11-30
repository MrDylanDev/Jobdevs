"""Re-exports for logs views to preserve backwards-compatible imports."""

from ._helpers import (
    MAX_EXPORT_AUDITORIA,
    _csv_safe,
    _exigir_admin,
    _parsear_rango_fechas,
    _registrar_auditoria_reporte,
)
from .actividad_views import historial_actividad, visor_logs_tecnicos
from .reportes_views import (
    reporte_aprendices_csv,
    reporte_auditoria_csv,
    reporte_empresas_csv,
    reporte_mensual_pdf,
    reporte_proyectos_csv,
    reporte_vista_impresion,
)

__all__ = [
    'MAX_EXPORT_AUDITORIA',
    '_csv_safe',
    '_exigir_admin',
    '_parsear_rango_fechas',
    '_registrar_auditoria_reporte',
    'historial_actividad',
    'reporte_aprendices_csv',
    'reporte_auditoria_csv',
    'reporte_empresas_csv',
    'reporte_mensual_pdf',
    'reporte_proyectos_csv',
    'reporte_vista_impresion',
    'visor_logs_tecnicos',
]
