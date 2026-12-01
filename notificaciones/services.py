"""Servicios de notificaciones.

SCRUM-316 (HU-A16): depuración unificada de notificaciones antiguas, reutilizable
por el comando de gestión y por el endpoint administrativo del panel.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.utils import timezone

from logs import db_maintenance

from .models import Notificacion


def notificar_usuario(
    *,
    mensaje: str,
    usuario: Any = None,
    usuario_id: int | None = None,
    tipo: str = Notificacion.Tipo.OTRO,
    proyecto: Any = None,
    proyecto_id: int | None = None,
) -> Notificacion:
    """Create a single in-app notification through the notificaciones service boundary."""
    if usuario is None and usuario_id is None:
        raise ValueError("Debe indicar 'usuario' o 'usuario_id'.")
    kwargs: dict[str, Any] = {
        "tipo": tipo,
        "mensaje": mensaje,
    }
    if usuario is not None:
        kwargs["usuario"] = usuario
    else:
        kwargs["usuario_id"] = usuario_id
    if proyecto is not None:
        kwargs["proyecto"] = proyecto
    elif proyecto_id is not None:
        kwargs["proyecto_id"] = proyecto_id
    return Notificacion.objects.create(**kwargs)


def notificar_usuarios(
    *,
    mensaje: str,
    usuarios: Iterable[Any] | None = None,
    usuario_ids: Iterable[int] | None = None,
    tipo: str = Notificacion.Tipo.ALERTA,
    proyecto: Any = None,
    proyecto_id: int | None = None,
) -> list[Notificacion]:
    """Bulk-create notifications for multiple recipients through the service boundary."""
    base_kwargs: dict[str, Any] = {
        "tipo": tipo,
        "mensaje": mensaje,
    }
    if proyecto is not None:
        base_kwargs["proyecto"] = proyecto
    elif proyecto_id is not None:
        base_kwargs["proyecto_id"] = proyecto_id

    if usuarios is not None:
        objetos = [
            Notificacion(usuario=destinatario, **base_kwargs)
            for destinatario in usuarios
        ]
    elif usuario_ids is not None:
        objetos = [
            Notificacion(usuario_id=uid, **base_kwargs)
            for uid in usuario_ids
        ]
    else:
        raise ValueError("Debe indicar 'usuarios' o 'usuario_ids'.")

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

    return db_maintenance.depurar_notificaciones(
        modo='antiguas', dias=dias, incluir_no_leidas=incluir_no_leidas,
        usuario_id=None, referencia=timezone.now(), dry_run=dry_run,
    )


def limpiar_notificaciones_usuario(usuario_id) -> int:
    """Limpieza personal explícita, sin ampliar la retención administrativa."""
    return db_maintenance.depurar_notificaciones(
        modo='usuario', dias=0, incluir_no_leidas=True,
        usuario_id=usuario_id, referencia=timezone.now(), dry_run=False,
    )
