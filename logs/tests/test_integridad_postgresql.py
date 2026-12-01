"""Protecciones SQL: actualizaciones, no una garantía universal contra DELETE/TRUNCATE."""
import pytest
from django.db import IntegrityError, connection, transaction

from logs.models import LogAuditoria
from proyectos.models import (
    HistorialEstadoProyecto,
    Proyecto,
    RegularizacionCierreProyecto,
)
from usuarios.models import Usuario

pytestmark = [pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def solo_postgresql():
    if connection.vendor != 'postgresql':
        pytest.skip('Requiere PostgreSQL real')


@pytest.fixture
def registro(empresa_user, admin_user):
    proyecto = Proyecto.objects.create(empresa=empresa_user, titulo='Protegido', descripcion='SQL', tipo_solucion='otro')
    return HistorialEstadoProyecto.objects.create(proyecto=proyecto, estado_anterior='publicado', estado_nuevo='en_desarrollo', cambiado_por=admin_user)


def test_sql_rechaza_reescritura_historial(registro):
    with pytest.raises(IntegrityError) as error:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute('UPDATE historial_estado_proyecto SET estado_nuevo = %s WHERE id = %s', ['finalizado', registro.pk])
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    assert error.value.__cause__.sqlstate == '23514'
    registro.refresh_from_db()
    assert registro.estado_nuevo == 'en_desarrollo'


def test_sql_rechaza_reescritura_log(admin_user):
    log = LogAuditoria.objects.create(usuario=admin_user, accion='Original')
    with pytest.raises(IntegrityError) as error:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute('UPDATE logs_auditoria SET accion = %s WHERE id = %s', ['Alterado', log.pk])
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    assert error.value.__cause__.sqlstate == '23514'


@pytest.mark.parametrize('tabla,columna', [('historial_estado_proyecto', 'cambiado_por'), ('logs_auditoria', 'usuario_id')])
@pytest.mark.parametrize('rol', ['administrador', 'empresa', 'desarrollador'])
def test_collector_set_null_solo_al_eliminar_actor(registro, tabla, columna, rol):
    actor = Usuario.objects.create_user(username='actor', email='actor@example.org', nombre='Actor', rol=rol)
    entrada = (HistorialEstadoProyecto.objects.create(proyecto=registro.proyecto, estado_nuevo='publicado', cambiado_por=actor)
               if tabla == 'historial_estado_proyecto' else LogAuditoria.objects.create(usuario=actor, accion='Original'))
    with pytest.raises(IntegrityError) as error:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'UPDATE {tabla} SET {columna} = NULL WHERE id = %s', [entrada.pk])
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    assert error.value.__cause__.sqlstate == '23514'
    with transaction.atomic():
        actor.delete()
    entrada.refresh_from_db()
    assert getattr(entrada, 'cambiado_por_id' if columna == 'cambiado_por' else 'usuario_id') is None


@pytest.fixture
def regularizacion(registro, admin_user):
    from django.utils import timezone
    return RegularizacionCierreProyecto.objects.create(proyecto=registro.proyecto, fecha_cierre=timezone.now(), motivo='Evidencia', registrado_por=admin_user)


@pytest.mark.parametrize('sentencia', ['UPDATE regularizaciones_cierre_proyecto SET motivo = %s WHERE id = %s', 'DELETE FROM regularizaciones_cierre_proyecto WHERE motivo = %s AND id = %s'])
def test_regularizacion_no_reescribible_ni_borrable(regularizacion, sentencia):
    with pytest.raises(IntegrityError) as error:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sentencia, ['Evidencia', regularizacion.pk] if sentencia.startswith('DELETE') else ['Alterado', regularizacion.pk])
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    assert error.value.__cause__.sqlstate == '23514'


# Identificadores SQL cerrados y controlados por la prueba.
CAMPOS = {
    'historial_estado_proyecto': {'id': 'id + 1000000', 'proyecto_id': '%s', 'estado_anterior': "'otro'", 'estado_nuevo': "'otro'", 'cambiado_por': '%s', 'fecha': "fecha - interval '1 day'"},
    'logs_auditoria': {'id': 'id + 1000000', 'usuario_id': '%s', 'accion': "'otro'", 'tabla_afectada': "'otro'", 'registro_id': '999', 'valor_anterior': "'otro'", 'valor_nuevo': "'otro'", 'fecha_hora': "fecha_hora - interval '1 day'"},
    'regularizaciones_cierre_proyecto': {'id': 'id + 1000000', 'proyecto_id': '%s', 'fecha_cierre': "fecha_cierre - interval '1 day'", 'motivo': "'otro'", 'referencia_evidencia': "'otro'", 'registrado_por_id': '%s', 'registrado_en': "registrado_en - interval '1 day'"},
}


@pytest.fixture
def entradas(registro, regularizacion, admin_user):
    return {'historial_estado_proyecto': registro, 'logs_auditoria': LogAuditoria.objects.create(usuario=admin_user, accion='Original'), 'regularizaciones_cierre_proyecto': regularizacion}


@pytest.mark.parametrize('tabla,campo', [(t, c) for t, campos in CAMPOS.items() for c in campos])
def test_sql_cada_columna_incluida_pk(entradas, empresa_user, tabla, campo):
    entrada = entradas[tabla]
    expresion = CAMPOS[tabla][campo]
    valor = (Proyecto.objects.create(empresa=empresa_user, titulo='Otro', descripcion='SQL', tipo_solucion='otro').pk if campo == 'proyecto_id' else empresa_user.pk)
    params = [valor, entrada.pk] if expresion == '%s' else [entrada.pk]
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT to_jsonb(t) FROM {tabla} t WHERE id = %s', [entrada.pk])
        anterior = cursor.fetchone()[0]
    with pytest.raises(IntegrityError) as error:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'UPDATE {tabla} SET {campo} = {expresion} WHERE id = %s', params)
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    assert error.value.__cause__.sqlstate == '23514'
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT to_jsonb(t) FROM {tabla} t WHERE id = %s', [entrada.pk])
        assert cursor.fetchone()[0] == anterior


@pytest.mark.parametrize('tabla', list(CAMPOS))
def test_noop_permitido_sin_efectos_secundarios(entradas, tabla):
    total_historial, total_logs = HistorialEstadoProyecto.objects.count(), LogAuditoria.objects.count()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'UPDATE {tabla} SET id = id')
        cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    assert HistorialEstadoProyecto.objects.count() == total_historial
    assert LogAuditoria.objects.count() == total_logs


@pytest.mark.parametrize('tabla,campo', [('historial_estado_proyecto', 'estado_nuevo'), ('logs_auditoria', 'accion'), ('regularizaciones_cierre_proyecto', 'motivo')])
def test_sql_masivo_es_atomico(entradas, tabla, campo, empresa_user, admin_user):
    from django.utils import timezone
    otro = Proyecto.objects.create(empresa=empresa_user, titulo='Masivo', descripcion='SQL', tipo_solucion='otro')
    HistorialEstadoProyecto.objects.create(proyecto=otro, estado_nuevo='publicado', cambiado_por=admin_user)
    LogAuditoria.objects.create(usuario=admin_user, accion='Segundo')
    RegularizacionCierreProyecto.objects.create(proyecto=otro, fecha_cierre=timezone.now(), motivo='Segundo', registrado_por=admin_user)
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT id, {campo} FROM {tabla} ORDER BY id')
        anterior = cursor.fetchall()
        assert len(anterior) >= 2
    with pytest.raises(IntegrityError):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'UPDATE {tabla} SET {campo} = %s', ['masivo'])
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT id, {campo} FROM {tabla} ORDER BY id')
        assert cursor.fetchall() == anterior


@pytest.mark.parametrize('tabla,columna,campo', [('historial_estado_proyecto', 'cambiado_por', 'estado_nuevo'), ('logs_auditoria', 'usuario_id', 'accion')])
def test_borrar_actor_no_autoriza_cambiar_payload(registro, admin_user, tabla, columna, campo):
    log = LogAuditoria.objects.create(usuario=admin_user, accion='Original')
    entrada = registro if tabla == 'historial_estado_proyecto' else log
    actor_pk = admin_user.pk
    with pytest.raises(IntegrityError) as error:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'UPDATE {tabla} SET {columna} = NULL, {campo} = %s WHERE id = %s', ['alterado', entrada.pk])
            admin_user.delete()
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    assert error.value.__cause__.sqlstate == '23514'
    assert Usuario.objects.filter(pk=actor_pk).exists()


@pytest.mark.parametrize('tabla,columna', [('historial_estado_proyecto', 'cambiado_por'), ('logs_auditoria', 'usuario_id')])
def test_actor_nulo_no_se_reasigna(registro, admin_user, tabla, columna):
    entrada = (HistorialEstadoProyecto.objects.create(proyecto=registro.proyecto, estado_nuevo='publicado') if tabla == 'historial_estado_proyecto' else LogAuditoria.objects.create(accion='Sistema'))
    with pytest.raises(IntegrityError):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f'UPDATE {tabla} SET {columna} = %s WHERE id = %s', [admin_user.pk, entrada.pk])
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')


@pytest.mark.parametrize('rol', ['administrador', 'empresa', 'desarrollador'])
def test_cascada_proyecto_compatible(registro, rol):
    registro.cambiado_por.rol = rol
    registro.cambiado_por.save(update_fields=['rol'])
    pk = registro.pk
    with transaction.atomic():
        registro.proyecto.delete()
    assert not HistorialEstadoProyecto.objects.filter(pk=pk).exists()


def test_regularizacion_protege_padres(regularizacion):
    from django.db.models.deletion import ProtectedError
    with pytest.raises(ProtectedError):
        regularizacion.proyecto.delete()
    with pytest.raises(ProtectedError):
        regularizacion.registrado_por.delete()
    for tabla, pk in [('proyectos', regularizacion.proyecto_id), ('usuarios', regularizacion.registrado_por_id)]:
        with pytest.raises(IntegrityError):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(f'DELETE FROM {tabla} WHERE id = %s', [pk])
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
    assert RegularizacionCierreProyecto.objects.filter(pk=regularizacion.pk).exists()


def test_commit_real_rechaza_y_rollback_revierte_inserts(registro):
    total = LogAuditoria.objects.count()
    with pytest.raises(IntegrityError):
        with transaction.atomic(), connection.cursor() as cursor:
            LogAuditoria.objects.create(accion='No debe persistir')
            cursor.execute("UPDATE historial_estado_proyecto SET estado_nuevo = 'alterado' WHERE id = %s", [registro.pk])
            # Sin SET CONSTRAINTS: prueba el disparo diferido en COMMIT real.
    assert LogAuditoria.objects.count() == total
    registro.refresh_from_db()
    assert registro.estado_nuevo == 'en_desarrollo'


def test_consumidor_registrar_cambio_agrega_una_vez(registro, admin_user):
    total_historial, total_logs = HistorialEstadoProyecto.objects.count(), LogAuditoria.objects.count()
    with transaction.atomic():
        registro.proyecto.registrar_cambio_estado('en_revision', admin_user)
    assert HistorialEstadoProyecto.objects.count() == total_historial + 1
    assert LogAuditoria.objects.count() == total_logs + 1


def test_inserts_sql_directo_permitidos(registro, empresa_user, admin_user):
    from django.utils import timezone
    otro = Proyecto.objects.create(empresa=empresa_user, titulo='Insert SQL', descripcion='SQL', tipo_solucion='otro')
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("INSERT INTO historial_estado_proyecto (proyecto_id, estado_anterior, estado_nuevo, cambiado_por, fecha) VALUES (%s, NULL, 'publicado', %s, %s) RETURNING id", [otro.pk, admin_user.pk, timezone.now()])
        historial_pk = cursor.fetchone()[0]
        cursor.execute("INSERT INTO logs_auditoria (usuario_id, accion, fecha_hora) VALUES (%s, 'Insert SQL', %s) RETURNING id", [admin_user.pk, timezone.now()])
        log_pk = cursor.fetchone()[0]
        cursor.execute("INSERT INTO regularizaciones_cierre_proyecto (proyecto_id, fecha_cierre, motivo, referencia_evidencia, registrado_por_id, registrado_en) VALUES (%s, %s, 'Insert SQL', '', %s, %s) RETURNING id", [otro.pk, timezone.now(), admin_user.pk, timezone.now()])
        regularizacion_pk = cursor.fetchone()[0]
    assert HistorialEstadoProyecto.objects.filter(pk=historial_pk).exists()
    assert LogAuditoria.objects.filter(pk=log_pk).exists()
    assert RegularizacionCierreProyecto.objects.filter(pk=regularizacion_pk).exists()


def test_catalogo_y_reversion_migracion():
    from django.db.migrations.executor import MigrationExecutor
    executor = MigrationExecutor(connection)
    finales = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([('proyectos', '0023_configuracionreputacion')])
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regprocedure('public.jobdevs_proteger_registro()')")
            assert cursor.fetchone()[0] is None
            cursor.execute("SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgname IN ('jobdevs_historial_inmutable', 'jobdevs_logs_inmutables', 'jobdevs_regularizacion_inmutable')")
            assert cursor.fetchone()[0] == 0
    finally:
        MigrationExecutor(connection).migrate(finales)
    with connection.cursor() as cursor:
        cursor.execute("""SELECT t.tgname, t.tgdeferrable, t.tginitdeferred, p.proname, pg_get_triggerdef(t.oid)
                          FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
                          WHERE NOT t.tgisinternal AND p.proname = 'jobdevs_proteger_registro' ORDER BY t.tgname""")
        filas = cursor.fetchall()
        assert len(filas) == 3
        assert {f[3] for f in filas} == {'jobdevs_proteger_registro'}
        assert [(f[1], f[2]) for f in filas] == [(True, True), (True, True), (False, False)]
        assert 'AFTER UPDATE' in filas[0][4]
        assert 'AFTER UPDATE' in filas[1][4]
        assert 'BEFORE DELETE OR UPDATE' in filas[2][4]
        cursor.execute("SELECT prosecdef, provolatile, pg_get_functiondef(oid) FROM pg_proc WHERE oid = 'public.jobdevs_proteger_registro()'::regprocedure")
        seguridad, volatilidad, definicion = cursor.fetchone()
        assert seguridad is False
        assert volatilidad == 'v'
        assert 'pg_trigger_depth' not in definicion
        assert 'set_config' not in definicion
