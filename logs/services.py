"""Domain service facade for audit log persistence across apps."""

from __future__ import annotations

from typing import Any

from .models import LogAuditoria


def registrar_auditoria(
    *,
    usuario: Any,
    accion: str,
    tabla_afectada: str,
    registro_id: int | None = None,
    valor_anterior: str | None = None,
    valor_nuevo: str | None = None,
) -> LogAuditoria:
    """Create a normalized audit log entry without coupling callers to LogAuditoria internals."""
    return LogAuditoria.objects.create(
        usuario=usuario,
        accion=accion[:300],
        tabla_afectada=tabla_afectada[:100],
        registro_id=registro_id,
        valor_anterior=valor_anterior,
        valor_nuevo=valor_nuevo,
    )
