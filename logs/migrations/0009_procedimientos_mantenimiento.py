"""Mantenimiento nativo sin cambiar los límites transaccionales de Django."""
from django.db import migrations


FORWARD_SQL = """
CREATE PROCEDURE public.jobdevs_depurar_notificaciones(
    IN p_modo text, IN p_dias integer, IN p_incluir_no_leidas boolean,
    IN p_usuario_id bigint, IN p_referencia timestamptz, IN p_dry_run boolean,
    INOUT p_total bigint
)
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_ids bigint[];
BEGIN
    IF p_modo IS NULL OR p_modo NOT IN ('antiguas', 'usuario')
       OR p_dry_run IS NULL OR p_incluir_no_leidas IS NULL
       OR (p_modo = 'antiguas' AND (p_dias IS NULL OR p_dias < 0
                                  OR p_referencia IS NULL OR p_usuario_id IS NOT NULL))
       OR (p_modo = 'usuario' AND (p_usuario_id IS NULL OR p_usuario_id <= 0)) THEN
        RAISE EXCEPTION 'Parámetros de depuración inválidos' USING ERRCODE = '22023';
    END IF;
    IF p_dry_run THEN
        SELECT count(*) INTO p_total FROM public.notificaciones n
        WHERE (p_modo = 'usuario' AND n.usuario_id = p_usuario_id)
           OR (p_modo = 'antiguas' AND n.fecha < p_referencia - p_dias * interval '1 day'
               AND (p_incluir_no_leidas OR n.leida));
        RETURN;
    END IF;
    -- Estabiliza el conjunto y bloquea nuevas referencias FK hasta terminar el CALL.
    SELECT array_agg(e.id) INTO v_ids FROM (
        SELECT n.id FROM public.notificaciones n
        WHERE (p_modo = 'usuario' AND n.usuario_id = p_usuario_id)
           OR (p_modo = 'antiguas' AND n.fecha < p_referencia - p_dias * interval '1 day'
               AND (p_incluir_no_leidas OR n.leida))
        ORDER BY n.id FOR UPDATE
    ) e;
    -- Django implementa SET_NULL mediante Collector, no mediante ON DELETE en SQL.
    UPDATE public.avisos_cumplimiento SET notificacion_id = NULL
    WHERE notificacion_id = ANY(v_ids);
    DELETE FROM public.notificaciones WHERE id = ANY(v_ids);
    GET DIAGNOSTICS p_total = ROW_COUNT;
END;
$$;

CREATE PROCEDURE public.jobdevs_eliminar_sesiones(IN p_claves text[], INOUT p_total bigint)
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF p_claves IS NULL OR array_position(p_claves, NULL) IS NOT NULL
       OR EXISTS (SELECT 1 FROM unnest(p_claves) k WHERE k = '') THEN
        RAISE EXCEPTION 'Claves de sesión inválidas' USING ERRCODE = '22023';
    END IF;
    DELETE FROM public.django_session WHERE session_key = ANY(p_claves);
    GET DIAGNOSTICS p_total = ROW_COUNT;
END;
$$;

CREATE PROCEDURE public.jobdevs_revocar_excepcion(IN p_excepcion_id bigint, INOUT p_total bigint)
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF p_excepcion_id IS NULL OR p_excepcion_id <= 0 THEN
        RAISE EXCEPTION 'Identificador de excepción inválido' USING ERRCODE = '22023';
    END IF;
    UPDATE public.excepciones_ficha_sena SET activa = FALSE WHERE id = p_excepcion_id;
    GET DIAGNOSTICS p_total = ROW_COUNT;
END;
$$;

CREATE PROCEDURE public.jobdevs_marcar_notificaciones_leidas(IN p_usuario_id bigint, INOUT p_total bigint)
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF p_usuario_id IS NULL OR p_usuario_id <= 0 THEN
        RAISE EXCEPTION 'Identificador de usuario inválido' USING ERRCODE = '22023';
    END IF;
    UPDATE public.notificaciones SET leida = TRUE WHERE usuario_id = p_usuario_id AND NOT leida;
    GET DIAGNOSTICS p_total = ROW_COUNT;
END;
$$;
"""

REVERSE_SQL = """
DROP PROCEDURE public.jobdevs_marcar_notificaciones_leidas(bigint, bigint);
DROP PROCEDURE public.jobdevs_revocar_excepcion(bigint, bigint);
DROP PROCEDURE public.jobdevs_eliminar_sesiones(text[], bigint);
DROP PROCEDURE public.jobdevs_depurar_notificaciones(text, integer, boolean, bigint, timestamptz, boolean, bigint);
"""


def install(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(FORWARD_SQL)


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ('logs', '0008_objetos_postgresql'),
        ('usuarios', '0023_perfildesarrollador_intentos_verificacion_and_more'),
        ('notificaciones', '0006_avisocumplimiento'),
        ('sessions', '0001_initial'),
    ]
    operations = [migrations.RunPython(install, uninstall)]
