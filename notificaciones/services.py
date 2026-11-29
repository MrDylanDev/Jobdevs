"""Servicios de notificaciones.

SCRUM-316 (HU-A16): depuración unificada de notificaciones antiguas, reutilizable
por el comando de gestión y por el endpoint administrativo del panel.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from .models import Notificacion


def notificar_usuario(
    *,
    usuario: Any,
    mensaje: str,
    tipo: str = Notificacion.Tipo.OTRO,
    proyecto: Any = None,
) -> Notificacion:
    """Create a single in-app notification through the notificaciones service boundary."""
    return Notificacion.objects.create(
        usuario=usuario,
        proyecto=proyecto,
        tipo=tipo,
        mensaje=mensaje,
    )


def notificar_usuarios(
    *,
    usuarios: Iterable[Any],
    mensaje: str,
    tipo: str = Notificacion.Tipo.ALERTA,
    proyecto: Any = None,
) -> list[Notificacion]:
    """Bulk-create notifications for multiple recipients through the service boundary."""
    objetos = [
        Notificacion(
            usuario=destinatario,
            proyecto=proyecto,
            tipo=tipo,
            mensaje=mensaje,
        )
        for destinatario in usuarios
    ]
    if not objetos:
        return []
    return Notificacion.objects.bulk_create(objetos)


def depurar_notificaciones(
    *,
    dias: int = 90,
    incluir_no_leidas: bool = False,
    dry_run: bool = False,
) -> int:
    """Elimina notificaciones más antiguas que ``dias`` y retorna cuántas borró.

    - Con ``incluir_no_leidas=False`` (default) solo depura notificaciones leídas.
    - Con ``dry_run=True`` retorna el conteo sin eliminar registros.
    - Lanza ``ValueError`` si ``dias`` es negativo.
    """
    if dias < 0:
        raise ValueError("El parámetro días debe ser un entero positivo o cero.")

    cutoff = timezone.now() - timedelta(days=dias)
    qs = Notificacion.objects.filter(fecha__lt=cutoff)

    if not incluir_no_leidas:
        qs = qs.filter(leida=True)

    total = qs.count()
    if dry_run or total == 0:
        return total

    with transaction.atomic():
        deleted_count, _ = qs.delete()

    return deleted_count
