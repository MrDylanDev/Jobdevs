"""Objetos PostgreSQL nativos; SQLite conserva la implementación ORM de pruebas."""
from django.db import migrations


FORWARD_SQL = """
CREATE VIEW public.jobdevs_v_hitos AS
SELECT p.id AS proyecto_id,
       h.total AS hitos_total, h.completados AS hitos_completados,
       h.revision AS hitos_en_revision,
       a.total AS avances_total, a.pendientes AS avances_pendientes
FROM public.proyectos p
CROSS JOIN LATERAL (
    SELECT count(*) AS total,
           count(*) FILTER (WHERE h.estado = 'completado') AS completados,
           count(*) FILTER (WHERE h.estado = 'en_revision') AS revision
    FROM public.entregables h WHERE h.proyecto_id = p.id
) h
CROSS JOIN LATERAL (
    SELECT count(*) AS total, count(*) FILTER (WHERE a.estado = 'pendiente') AS pendientes
    FROM public.avances a WHERE a.proyecto_id = p.id
) a;

CREATE FUNCTION public.jobdevs_metricas_proyecto(p_proyecto_id bigint, p_capacidad integer DEFAULT NULL)
RETURNS TABLE(ocupadas bigint, negociando bigint, disponibles bigint,
              hitos_total bigint, hitos_completados bigint, progreso numeric)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
    SELECT c.ocupadas, n.negociando,
           GREATEST(COALESCE(p_capacidad, p.vacantes)::bigint - c.ocupadas - n.negociando, 0::bigint),
           h.total, h.completados,
           CASE WHEN h.total = 0 THEN 0::numeric ELSE h.completados * 100::numeric / h.total END
    FROM public.proyectos p
    CROSS JOIN LATERAL (
        SELECT count(*) AS ocupadas FROM public.contrataciones c
        WHERE c.proyecto_id = p.id AND c.estado IN ('activa', 'en_disputa')
    ) c
    CROSS JOIN LATERAL (
        SELECT count(*) AS negociando FROM public.postulaciones n
        WHERE n.proyecto_id = p.id AND n.estado = 'en_negociacion'
    ) n
    CROSS JOIN LATERAL (
        SELECT h.hitos_total AS total, h.hitos_completados AS completados
        FROM public.jobdevs_v_hitos h WHERE h.proyecto_id = p.id
    ) h
    WHERE p.id = p_proyecto_id;
$$;

CREATE VIEW public.jobdevs_v_proyectos AS
SELECT p.id AS proyecto_id, p.empresa_id, p.estado, p.fecha_publicacion,
       p.vacantes, m.ocupadas, m.negociando, m.disponibles,
       m.hitos_total, m.hitos_completados, m.progreso,
       (SELECT count(*) FROM public.contrataciones c
        WHERE c.proyecto_id = p.id AND c.estado = 'activa') AS activos
FROM public.proyectos p
CROSS JOIN LATERAL public.jobdevs_metricas_proyecto(p.id, NULL) m;

CREATE VIEW public.jobdevs_v_valoraciones AS
SELECT rol_evaluador,
       CASE WHEN rol_evaluador = 'empresa' THEN desarrollador_id ELSE empresa_id END AS destinatario_id,
       sum(puntuacion)::bigint AS suma, count(*) AS cantidad
FROM public.valoraciones
WHERE rol_evaluador IN ('empresa', 'desarrollador')
GROUP BY rol_evaluador,
         CASE WHEN rol_evaluador = 'empresa' THEN desarrollador_id ELSE empresa_id END;
"""

REVERSE_SQL = """
DROP VIEW public.jobdevs_v_valoraciones;
DROP VIEW public.jobdevs_v_proyectos;
DROP FUNCTION public.jobdevs_metricas_proyecto(bigint, integer);
DROP VIEW public.jobdevs_v_hitos;
"""


def install(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(FORWARD_SQL)


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ('logs', '0007_logauditoria_logs_aud_fecha_idx_and_more'),
        ('proyectos', '0023_configuracionreputacion'),
        ('contrataciones', '0019_confirmacion_contraparte'),
        ('postulaciones', '0008_configuracionnegociacion'),
        ('avances', '0016_avance_uniq_avance_activo_por_entregable'),
    ]
    operations = [migrations.RunPython(install, uninstall)]
