"""Validación SQL sin efectos secundarios.

No se intercepta DELETE de historial/logs para conservar las cascadas de Django.
No cubre DELETE SQL directo de esas tablas, TRUNCATE ni bypass del propietario.
"""
from django.db import migrations


FORWARD_SQL = """
CREATE FUNCTION public.jobdevs_proteger_registro()
RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    columna_actor text;
    actor_anterior bigint;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'El registro de % no puede eliminarse', TG_TABLE_NAME
            USING ERRCODE = '23514';
    END IF;
    IF NEW IS NOT DISTINCT FROM OLD THEN
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME IN ('historial_estado_proyecto', 'logs_auditoria') THEN
        columna_actor := CASE TG_TABLE_NAME
            WHEN 'historial_estado_proyecto' THEN 'cambiado_por'
            ELSE 'usuario_id'
        END;
        actor_anterior := (to_jsonb(OLD) ->> columna_actor)::bigint;
        -- Collector aplica SET_NULL antes del DELETE: validar al fin de la
        -- transacción, sin autorizar por profundidad ni variables de sesión.
        IF actor_anterior IS NOT NULL
           AND (to_jsonb(NEW) ->> columna_actor) IS NULL
           AND (to_jsonb(NEW) - columna_actor) = (to_jsonb(OLD) - columna_actor)
           AND NOT EXISTS (SELECT 1 FROM public.usuarios WHERE id = actor_anterior)
        THEN
            RETURN NEW;
        END IF;
    END IF;
    RAISE EXCEPTION 'El registro de % no puede modificarse', TG_TABLE_NAME
        USING ERRCODE = '23514';
END;
$$;

CREATE CONSTRAINT TRIGGER jobdevs_historial_inmutable
AFTER UPDATE ON public.historial_estado_proyecto
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION public.jobdevs_proteger_registro();

CREATE CONSTRAINT TRIGGER jobdevs_logs_inmutables
AFTER UPDATE ON public.logs_auditoria
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION public.jobdevs_proteger_registro();

CREATE TRIGGER jobdevs_regularizacion_inmutable
BEFORE UPDATE OR DELETE ON public.regularizaciones_cierre_proyecto
FOR EACH ROW EXECUTE FUNCTION public.jobdevs_proteger_registro();
"""

REVERSE_SQL = """
DROP TRIGGER jobdevs_regularizacion_inmutable ON public.regularizaciones_cierre_proyecto;
DROP TRIGGER jobdevs_logs_inmutables ON public.logs_auditoria;
DROP TRIGGER jobdevs_historial_inmutable ON public.historial_estado_proyecto;
DROP FUNCTION public.jobdevs_proteger_registro();
"""


def install(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(FORWARD_SQL, params=None)


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ('proyectos', '0024_db_integrity_constraints'),
        ('logs', '0008_objetos_postgresql'),
    ]
    operations = [migrations.RunPython(install, uninstall)]
