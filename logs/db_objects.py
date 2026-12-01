"""Adaptadores a objetos PostgreSQL instalados por migraciones.

No ocultan errores de instalación ni sustituyen permisos de los servicios.
SQLite mantiene sus consultas ORM; en PostgreSQL solo se ejecuta la ruta SQL.
"""
from django.db import DEFAULT_DB_ALIAS, connections


def metricas_proyecto(proyecto_id, capacidad=None, *, using=DEFAULT_DB_ALIAS):
    connection = connections[using]
    if connection.vendor != 'postgresql':
        return None
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT * FROM public.jobdevs_metricas_proyecto(%s, %s)',
            [proyecto_id, capacidad],
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return dict(zip([column[0] for column in cursor.description], row, strict=False))


def agregados_valoraciones(usuario_ids, rol_evaluador, *, using=DEFAULT_DB_ALIAS):
    """Solo sumas/conteos: la fórmula bayesiana permanece en proyectos.services."""
    connection = connections[using]
    if connection.vendor != 'postgresql':
        return None
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT destinatario_id, suma, cantidad FROM public.jobdevs_v_valoraciones '
            'WHERE rol_evaluador=%s AND destinatario_id=ANY(%s)',
            [rol_evaluador, list(usuario_ids)],
        )
        recibidas = {row[0]: {'suma': row[1], 'cantidad': row[2]} for row in cursor.fetchall()}
        cursor.execute(
            'SELECT COALESCE(sum(suma), 0)::bigint, COALESCE(sum(cantidad), 0)::bigint '
            'FROM public.jobdevs_v_valoraciones WHERE rol_evaluador=%s',
            [rol_evaluador],
        )
        suma, cantidad = cursor.fetchone()
    return recibidas, {'suma': suma, 'cantidad': cantidad}
