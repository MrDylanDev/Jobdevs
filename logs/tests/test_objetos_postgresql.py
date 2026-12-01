"""Objetos reales PostgreSQL; no confundirlos con los triggers internos de FK."""
import os
import shutil
from decimal import Decimal

import pytest
from django.db import connection

from contrataciones.models import Contratacion
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto

pytestmark = pytest.mark.skipif(connection.vendor != 'postgresql', reason='Objetos nativos de PostgreSQL')


def test_metricas_proyecto_conservan_reservas_y_no_multiplican_hitos(empresa_user, desarrollador_user):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Métricas SQL', descripcion='Prueba',
        tipo_solucion='sitio_web', vacantes=4,
    )
    Contratacion.objects.create(proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user, estado='en_disputa')
    Postulacion.objects.create(proyecto=proyecto, desarrollador=desarrollador_user, estado='en_negociacion')
    Entregable.objects.create(proyecto=proyecto, titulo='Listo', estado='completado')
    Entregable.objects.create(proyecto=proyecto, titulo='Pendiente', estado='pendiente')
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regprocedure('public.jobdevs_metricas_proyecto(bigint,integer)')")
        assert cursor.fetchone()[0] is not None, 'Falta la función de métricas instalada mediante migración'
        cursor.execute('SELECT ocupadas, negociando, disponibles, hitos_total, hitos_completados, progreso FROM public.jobdevs_metricas_proyecto(%s, NULL)', [proyecto.pk])
        assert cursor.fetchone() == (1, 1, 2, 2, 1, Decimal('50'))
        # Respeta capacidad en memoria y evita usar un valor persistido obsoleto.
        cursor.execute('SELECT disponibles FROM public.jobdevs_metricas_proyecto(%s, %s)', [proyecto.pk, 1])
        assert cursor.fetchone() == (0,)


def test_vista_proyectos_incluye_proyectos_sin_relaciones(empresa_user):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Sin relaciones', descripcion='D',
        tipo_solucion='sitio_web', vacantes=2,
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('public.jobdevs_v_proyectos')")
        assert cursor.fetchone()[0] is not None, 'Falta la vista operativa de proyectos'
        cursor.execute('SELECT proyecto_id, empresa_id, activos, disponibles, hitos_total, progreso FROM public.jobdevs_v_proyectos WHERE proyecto_id=%s', [proyecto.pk])
        assert cursor.fetchone() == (proyecto.pk, empresa_user.pk, 0, 2, 0, Decimal('0'))


def test_vista_hitos_cuenta_avances_sin_duplicar_entregables(empresa_user, desarrollador_user):
    from avances.models import Avance

    proyecto = Proyecto.objects.create(empresa=empresa_user, titulo='Seguimiento', descripcion='D', tipo_solucion='sitio_web')
    hito = Entregable.objects.create(proyecto=proyecto, titulo='Hito', estado='completado')
    for estado in ['rechazado', 'rechazado', 'aceptado']:
        Avance.objects.create(proyecto=proyecto, entregable=hito, desarrollador=desarrollador_user, descripcion='Evidencia', estado=estado)
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('public.jobdevs_v_hitos')")
        assert cursor.fetchone()[0] is not None, 'Falta la vista de seguimiento de hitos'
        cursor.execute('SELECT hitos_total, hitos_completados, avances_total, avances_pendientes FROM public.jobdevs_v_hitos WHERE proyecto_id=%s', [proyecto.pk])
        assert cursor.fetchone() == (1, 1, 3, 0)


def test_vista_valoraciones_separa_cohortes_con_sumas_exactas(empresa_user, desarrollador_user):
    from proyectos.models import Valoracion

    for indice, puntuacion in enumerate([1, 2]):
        proyecto = Proyecto.objects.create(empresa=empresa_user, titulo=f'Valoración {indice}', descripcion='D', tipo_solucion='sitio_web')
        Valoracion.objects.create(proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user, rol_evaluador='empresa', puntuacion=puntuacion)
        Valoracion.objects.create(proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user, rol_evaluador='desarrollador', puntuacion=5)
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('public.jobdevs_v_valoraciones')")
        assert cursor.fetchone()[0] is not None, 'Falta la vista de valoraciones por cohorte'
        cursor.execute('SELECT rol_evaluador, destinatario_id, suma, cantidad FROM public.jobdevs_v_valoraciones ORDER BY rol_evaluador')
        assert cursor.fetchall() == [('desarrollador', empresa_user.pk, 10, 2), ('empresa', desarrollador_user.pk, 3, 2)]


def test_propiedad_vacantes_usa_funcion_sin_repetir_consultas_orm(empresa_user, desarrollador_user):
    from django.test.utils import CaptureQueriesContext

    proyecto = Proyecto.objects.create(empresa=empresa_user, titulo='Cupo SQL', descripcion='D', tipo_solucion='sitio_web', vacantes=3)
    Postulacion.objects.create(proyecto=proyecto, desarrollador=desarrollador_user, estado='en_negociacion')
    proyecto.vacantes = 4
    with CaptureQueriesContext(connection) as queries:
        assert proyecto.vacantes_disponibles == 3
    assert len(queries) == 1
    assert 'jobdevs_metricas_proyecto' in queries[0]['sql']
    proyecto.disponibles_anotadas = 2
    with CaptureQueriesContext(connection) as queries:
        assert proyecto.vacantes_disponibles == 2
    assert len(queries) == 0


def test_reporte_proyectos_consume_vista_y_audita_una_sola_vez(admin_client, admin_user, empresa_user):
    from django.test.utils import CaptureQueriesContext
    from django.urls import reverse

    from logs.models import LogAuditoria

    Proyecto.objects.create(empresa=empresa_user, titulo='Reporte SQL', descripcion='D', tipo_solucion='sitio_web')
    antes = LogAuditoria.objects.count()
    with CaptureQueriesContext(connection) as queries:
        response = admin_client.get(reverse('reporte_proyectos_csv'))
    assert response.status_code == 200
    assert 'Reporte SQL' in response.content.decode('utf-8-sig')
    assert LogAuditoria.objects.count() == antes + 1
    assert any('jobdevs_v_proyectos' in q['sql'] for q in queries)


def test_reputacion_consume_vista_sin_reimplementar_formula(empresa_user, desarrollador_user):
    from fractions import Fraction

    from django.test.utils import CaptureQueriesContext

    from proyectos import services
    from proyectos.models import Valoracion

    for indice, puntuacion in enumerate([1, 2]):
        proyecto = Proyecto.objects.create(empresa=empresa_user, titulo=f'Cohorte {indice}', descripcion='D', tipo_solucion='sitio_web')
        Valoracion.objects.create(proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user, rol_evaluador='empresa', puntuacion=puntuacion)
        Valoracion.objects.create(proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user, rol_evaluador='desarrollador', puntuacion=5)
    with CaptureQueriesContext(connection) as queries:
        metricas = services.obtener_metricas_reputacion_desarrollador(desarrollador_user.pk)
    assert metricas['cantidad'] == 2
    assert Fraction(str(metricas['promedio_simple'])) == Fraction(3, 2)
    assert Fraction(str(metricas['promedio_global'])) == Fraction(3, 2)
    assert len(queries) == 3
    assert sum('jobdevs_v_valoraciones' in q['sql'] for q in queries) == 2


def test_comando_verifica_los_doce_objetos_sin_escribir():
    import json
    from io import StringIO

    from django.core.management import call_command, get_commands
    from django.test.utils import CaptureQueriesContext

    assert 'verificar_objetos_sql' in get_commands(), 'Falta el verificador operativo de objetos SQL'
    output = StringIO()
    with CaptureQueriesContext(connection) as queries:
        call_command('verificar_objetos_sql', stdout=output)
    report = json.loads(output.getvalue())
    assert report['ok'] is True
    assert report['counts'] == {'views': 3, 'functions': 2, 'procedures': 4, 'triggers': 3}
    assert not any(q['sql'].lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE', 'CALL')) for q in queries)


def test_verificador_detecta_trigger_deshabilitado():
    from io import StringIO

    from django.core.management import call_command
    from django.core.management.base import CommandError

    with connection.cursor() as cursor:
        cursor.execute('ALTER TABLE public.logs_auditoria DISABLE TRIGGER jobdevs_logs_inmutables')
    try:
        with pytest.raises(CommandError, match='incompleta o alterada'):
            call_command('verificar_objetos_sql', stdout=StringIO())
    finally:
        with connection.cursor() as cursor:
            cursor.execute('ALTER TABLE public.logs_auditoria ENABLE TRIGGER jobdevs_logs_inmutables')


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    not shutil.which(os.environ.get('PG_DUMP_BIN', 'pg_dump'))
    or not shutil.which(os.environ.get('PG_RESTORE_BIN', 'pg_restore')),
    reason='Requiere clientes PostgreSQL reales para respaldo/restauración',
)
def test_respaldo_restaura_los_doce_objetos_y_su_comportamiento(tmp_path, empresa_user, admin_user):
    import psycopg
    from django.core.management import call_command
    from django.utils import timezone

    from logs.management.commands.verify_db_recovery import Command
    from proyectos.models import RegularizacionCierreProyecto

    proyecto = Proyecto.objects.create(empresa=empresa_user, titulo='Restaurado', descripcion='D', tipo_solucion='sitio_web', vacantes=3)
    Entregable.objects.create(proyecto=proyecto, titulo='Completado', estado='completado')
    proyecto.registrar_cambio_estado('en_desarrollo', admin_user, estado_anterior='publicado')
    RegularizacionCierreProyecto.objects.create(proyecto=proyecto, fecha_cierre=timezone.now(), motivo='Referencia para verificar restauración', registrado_por=admin_user)
    call_command('backup_db', output_dir=str(tmp_path))
    dump, = tmp_path.glob('*.dump')
    command = Command()
    config = connection.settings_dict.copy()
    restored_name = command._crear_base_nueva(config, 'postgresql')
    try:
        command._restaurar(config, 'postgresql', restored_name, dump)
        with psycopg.connect(dbname=restored_name, user=config['USER'], password=config['PASSWORD'], host=config['HOST'], port=config['PORT']) as restored:
            rows = restored.execute("SELECT prokind, count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.proname LIKE 'jobdevs_%' GROUP BY prokind").fetchall()
            assert dict(rows) == {'f': 2, 'p': 4}
            assert restored.execute("SELECT count(*) FROM pg_views WHERE schemaname='public' AND viewname LIKE 'jobdevs_%'").fetchone() == (3,)
            assert restored.execute("SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgname LIKE 'jobdevs_%' AND tgenabled IN ('O','A')").fetchone() == (3,)
            assert restored.execute('SELECT disponibles, progreso FROM public.jobdevs_v_proyectos WHERE proyecto_id=%s', [proyecto.pk]).fetchone() == (3, Decimal('100'))
            assert restored.execute('CALL public.jobdevs_marcar_notificaciones_leidas(%s, 0)', [admin_user.pk]).fetchone() == (0,)
            with pytest.raises(psycopg.errors.CheckViolation):
                with restored.transaction():
                    restored.execute("UPDATE historial_estado_proyecto SET estado_nuevo='alterado' WHERE proyecto_id=%s", [proyecto.pk])
                    restored.execute('SET CONSTRAINTS ALL IMMEDIATE')
            assert restored.execute('SELECT estado_nuevo FROM historial_estado_proyecto WHERE proyecto_id=%s', [proyecto.pk]).fetchone() == ('en_desarrollo',)
            with pytest.raises(psycopg.errors.CheckViolation):
                with restored.transaction():
                    restored.execute('DELETE FROM regularizaciones_cierre_proyecto WHERE proyecto_id=%s', [proyecto.pk])
    finally:
        command._limpiar(config, 'postgresql', restored_name, conservar=False)
