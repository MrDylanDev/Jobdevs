"""Authentication domain services (brute-force lockout & attempt reset)."""

from __future__ import annotations

from django.db import transaction
from django.db.models import F, Q

from .models import Usuario

MAX_INTENTOS_LOGIN = 5


def limpiar_intentos_login(user: Usuario) -> None:
    """Reset failed login counters after a successful authentication."""
    if user.intentos_fallidos > 0 or getattr(user, 'bloqueado_por_intentos', False):
        user.intentos_fallidos = 0
        user.bloqueado_por_intentos = False
        user.save(update_fields=['intentos_fallidos', 'bloqueado_por_intentos'])


def registrar_intento_fallido_login(identificador: str) -> Usuario | None:
    """Atomically increment failed login count and suspend the account at the lockout threshold."""
    if not identificador:
        return None

    with transaction.atomic():
        user_to_check = (
            Usuario.objects.select_for_update()
            .filter(Q(email__iexact=identificador) | Q(username__iexact=identificador))
            .first()
        )
        if not user_to_check:
            return None

        Usuario.objects.filter(pk=user_to_check.pk).update(
            intentos_fallidos=F('intentos_fallidos') + 1
        )
        user_to_check.refresh_from_db(
            fields=['intentos_fallidos', 'estado', 'is_active', 'bloqueado_por_intentos']
        )
        if user_to_check.intentos_fallidos >= MAX_INTENTOS_LOGIN:
            if user_to_check.estado not in ('suspendido', 'inactivo'):
                user_to_check.bloqueado_por_intentos = True
            user_to_check.estado = 'suspendido'
            user_to_check.is_active = False
            user_to_check.save(
                update_fields=['estado', 'is_active', 'bloqueado_por_intentos']
            )
        return user_to_check
