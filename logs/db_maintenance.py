"""CALL en PostgreSQL; alternativas ORM únicamente para otros motores.

No se captura un fallo SQL para reintentar con ORM: cada operación se ejecuta
exactamente una vez y pertenece a la transacción del consumidor.
"""
from datetime import timedelta

from django.db import connection, transaction


def _call(name, parameters):
    # name procede exclusivamente de constantes de este módulo, nunca del request.
    placeholders = ', '.join(['%s'] * (len(parameters) + 1))
    with connection.cursor() as cursor:
        cursor.execute(f'CALL public.{name}({placeholders})', [*parameters, 0])
        return cursor.fetchone()[0]


def depurar_notificaciones(*, modo, dias, incluir_no_leidas, usuario_id, referencia, dry_run):
    if (
        modo not in ('antiguas', 'usuario')
        or not isinstance(dry_run, bool)
        or not isinstance(incluir_no_leidas, bool)
        or (modo == 'antiguas' and (
            not isinstance(dias, int) or isinstance(dias, bool) or dias < 0
            or referencia is None or usuario_id is not None
        ))
        or (modo == 'usuario' and (
            not isinstance(usuario_id, int) or isinstance(usuario_id, bool) or usuario_id <= 0
        ))
    ):
        raise ValueError('Parámetros de depuración inválidos')
    if connection.vendor == 'postgresql':
        return _call('jobdevs_depurar_notificaciones', [
            modo, dias, incluir_no_leidas, usuario_id, referencia, dry_run,
        ])

    from notificaciones.models import Notificacion
    qs = Notificacion.objects.all()
    if modo == 'usuario':
        qs = qs.filter(usuario_id=usuario_id)
    else:
        qs = qs.filter(fecha__lt=referencia - timedelta(days=dias))
        if not incluir_no_leidas:
            qs = qs.filter(leida=True)
    if dry_run:
        return qs.count()
    with transaction.atomic():
        _, counts = qs.delete()
    return counts.get(Notificacion._meta.label, 0)


def eliminar_sesiones(claves):
    if claves is None or isinstance(claves, (str, bytes)):
        raise ValueError('Claves de sesión inválidas')
    claves = list(claves)
    if any(not isinstance(key, str) or not key for key in claves):
        raise ValueError('Claves de sesión inválidas')
    if connection.vendor == 'postgresql':
        return _call('jobdevs_eliminar_sesiones', [claves])
    from django.contrib.sessions.models import Session
    deleted, _ = Session.objects.filter(session_key__in=claves).delete()
    return deleted


def revocar_excepcion(excepcion_id):
    if not isinstance(excepcion_id, int) or isinstance(excepcion_id, bool) or excepcion_id <= 0:
        raise ValueError('Identificador de excepción inválido')
    if connection.vendor == 'postgresql':
        return _call('jobdevs_revocar_excepcion', [excepcion_id])
    from usuarios.models import ExcepcionFichaSena
    return ExcepcionFichaSena.objects.filter(pk=excepcion_id).update(activa=False)


def marcar_notificaciones_leidas(usuario_id):
    if not isinstance(usuario_id, int) or isinstance(usuario_id, bool) or usuario_id <= 0:
        raise ValueError('Identificador de usuario inválido')
    if connection.vendor == 'postgresql':
        return _call('jobdevs_marcar_notificaciones_leidas', [usuario_id])
    from notificaciones.models import Notificacion
    return Notificacion.objects.filter(usuario_id=usuario_id, leida=False).update(leida=True)
