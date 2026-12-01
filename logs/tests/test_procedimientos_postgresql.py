"""Contratos reales de mantenimiento; PostgreSQL debe ejecutar CALL, no ORM paralelo."""
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from notificaciones.models import Notificacion


def assert_call(queries, name):
    if connection.vendor == 'postgresql':
        calls = [q['sql'] for q in queries if q['sql'].lstrip().upper().startswith('CALL ')]
        assert len(calls) == 1, queries
        assert name in calls[0]


def test_depurar_servicio_ejecuta_procedimiento_y_preserva_corte(admin_user, monkeypatch):
    from notificaciones.services import depurar_notificaciones
    reference = timezone.now()
    monkeypatch.setattr('notificaciones.services.timezone.now', lambda: reference)
    old = Notificacion.objects.create(usuario=admin_user, mensaje='antigua', leida=True)
    boundary = Notificacion.objects.create(usuario=admin_user, mensaje='corte', leida=True)
    unread = Notificacion.objects.create(usuario=admin_user, mensaje='sin leer')
    Notificacion.objects.filter(pk=old.pk).update(fecha=reference - timedelta(days=91))
    Notificacion.objects.filter(pk=boundary.pk).update(fecha=reference - timedelta(days=90))
    Notificacion.objects.filter(pk=unread.pk).update(fecha=reference - timedelta(days=91))
    with CaptureQueriesContext(connection) as queries:
        assert depurar_notificaciones() == 1
    assert_call(queries, 'jobdevs_depurar_notificaciones')
    assert set(Notificacion.objects.values_list('pk', flat=True)) == {boundary.pk, unread.pk}


def test_depurar_dry_run_no_escribe(admin_user):
    from notificaciones.services import depurar_notificaciones
    n = Notificacion.objects.create(usuario=admin_user, mensaje='antigua')
    Notificacion.objects.filter(pk=n.pk).update(fecha=timezone.now() - timedelta(days=100))
    with CaptureQueriesContext(connection) as queries:
        assert depurar_notificaciones(incluir_no_leidas=True, dry_run=True) == 1
    assert_call(queries, 'jobdevs_depurar_notificaciones')
    assert Notificacion.objects.filter(pk=n.pk).exists()


def test_limpieza_personal_usa_procedimiento_y_aisla(dev_client, desarrollador_user, empresa_user):
    Notificacion.objects.create(usuario=desarrollador_user, mensaje='propia')
    other = Notificacion.objects.create(usuario=empresa_user, mensaje='ajena')
    with CaptureQueriesContext(connection) as queries:
        response = dev_client.post(reverse('notificaciones_limpiar'), HTTP_ACCEPT='application/json')
    assert response.status_code == 200
    assert response.json()['eliminadas'] == 1
    assert_call(queries, 'jobdevs_depurar_notificaciones')
    assert list(Notificacion.objects.values_list('pk', flat=True)) == [other.pk]


def test_celery_purga_usa_servicio_con_default_30(admin_user):
    from notificaciones.services import depurar_notificaciones
    from notificaciones.tasks import purgar_notificaciones_antiguas_task
    n = Notificacion.objects.create(usuario=admin_user, mensaje='40 días', leida=True)
    Notificacion.objects.filter(pk=n.pk).update(fecha=timezone.now() - timedelta(days=40))
    assert depurar_notificaciones() == 0
    with CaptureQueriesContext(connection) as queries:
        assert purgar_notificaciones_antiguas_task.apply().get() == 1
    assert_call(queries, 'jobdevs_depurar_notificaciones')


def test_invalidacion_sesiones_firmadas_usa_call_y_conserva_otras(admin_user, empresa_user, monkeypatch):
    from unittest.mock import Mock

    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.sessions.models import Session

    from usuarios.utils import invalidar_sesiones_activas_usuario

    def create_session(user, expired=False):
        store = SessionStore()
        store['_auth_user_id'] = str(user.pk)
        store.save()
        if expired:
            Session.objects.filter(session_key=store.session_key).update(
                expire_date=timezone.now() - timedelta(days=1),
            )
        return store.session_key

    own = create_session(admin_user)
    other = create_session(empresa_user)
    expired = create_session(admin_user, expired=True)
    corrupt = Session.objects.create(session_key='corrupt', session_data='not-signed',
                                     expire_date=timezone.now() + timedelta(days=1))
    disconnect = Mock()
    monkeypatch.setattr('mensajes.consumers.desconectar_websockets_usuario', disconnect)
    with CaptureQueriesContext(connection) as queries:
        assert invalidar_sesiones_activas_usuario(admin_user.pk) == 1
    assert_call(queries, 'jobdevs_eliminar_sesiones')
    assert set(Session.objects.values_list('session_key', flat=True)) == {other, expired, corrupt.pk}
    assert not Session.objects.filter(pk=own).exists()
    disconnect.assert_called_once_with({str(admin_user.pk)}, code=4401)


def test_revocar_excepcion_usa_call_y_audita_una_vez_incluso_repetida(
    admin_client, admin_user, desarrollador_user,
):
    from logs.models import LogAuditoria
    from usuarios.models import ExcepcionFichaSena
    exception = ExcepcionFichaSena.objects.create(
        desarrollador=desarrollador_user.perfil_desarrollador,
        numero_ficha='3000123', justificacion='Temporal', autorizado_por=admin_user,
    )
    for _ in range(2):
        previous = LogAuditoria.objects.filter(tabla_afectada='excepciones_ficha_sena').count()
        with CaptureQueriesContext(connection) as queries:
            response = admin_client.post(reverse('admin_revocar_excepcion_ficha_sena', args=[exception.pk]))
        assert response.status_code == 302
        assert_call(queries, 'jobdevs_revocar_excepcion')
        exception.refresh_from_db()
        assert exception.activa is False
        assert LogAuditoria.objects.filter(tabla_afectada='excepciones_ficha_sena').count() == previous + 1


def test_marcar_leidas_usa_call_solo_propias_y_conteo_idempotente(
    dev_client, desarrollador_user, empresa_user,
):
    own = Notificacion.objects.create(usuario=desarrollador_user, mensaje='pendiente')
    Notificacion.objects.create(usuario=desarrollador_user, mensaje='leída', leida=True)
    other = Notificacion.objects.create(usuario=empresa_user, mensaje='ajena')
    for expected in (1, 0):
        with CaptureQueriesContext(connection) as queries:
            response = dev_client.post(reverse('notificaciones_marcar_todas_leidas'),
                                       HTTP_ACCEPT='application/json')
        assert response.status_code == 200
        assert response.json()['actualizadas'] == expected
        assert response.json()['unread_count'] == 0
        assert_call(queries, 'jobdevs_marcar_notificaciones_leidas')
    own.refresh_from_db()
    other.refresh_from_db()
    assert own.leida is True
    assert other.leida is False


@pytest.mark.parametrize('personal', [False, True])
def test_purga_preserva_aviso_cumplimiento_y_cuenta_solo_notificaciones(
    admin_user, empresa_user, personal,
):
    from notificaciones.models import AvisoCumplimiento
    from notificaciones.services import (
        depurar_notificaciones,
        limpiar_notificaciones_usuario,
    )
    from proyectos.models import Proyecto
    project = Proyecto.objects.create(empresa=empresa_user, titulo='Aviso', descripcion='Prueba',
                                      tipo_solucion='sitio_web')
    notification = Notificacion.objects.create(usuario=admin_user, proyecto=project,
                                               mensaje='Aviso', leida=True)
    Notificacion.objects.filter(pk=notification.pk).update(fecha=timezone.now() - timedelta(days=100))
    notice = AvisoCumplimiento.objects.create(proyecto=project, usuario=admin_user,
        fecha_cumplimiento=timezone.localdate(), etapa='proximo', notificacion=notification)
    if personal:
        assert limpiar_notificaciones_usuario(admin_user.pk) == 1
    else:
        assert depurar_notificaciones(dry_run=True) == 1
        notice.refresh_from_db()
        assert notice.notificacion_id == notification.pk
        assert depurar_notificaciones() == 1
    notice.refresh_from_db()
    assert notice.notificacion_id is None
    assert not Notificacion.objects.filter(pk=notification.pk).exists()
    assert AvisoCumplimiento.objects.filter(pk=notice.pk).exists()


def test_operaciones_respetan_rollback_externo(admin_user, desarrollador_user):
    from django.contrib.sessions.models import Session

    from logs import db_maintenance
    from notificaciones.services import limpiar_notificaciones_usuario
    from usuarios.models import ExcepcionFichaSena
    notification = Notificacion.objects.create(usuario=admin_user, mensaje='Rollback')
    session = Session.objects.create(session_key='rollback-session', session_data='',
                                     expire_date=timezone.now() + timedelta(days=1))
    exception = ExcepcionFichaSena.objects.create(
        desarrollador=desarrollador_user.perfil_desarrollador, numero_ficha='3000123',
        justificacion='Prueba', autorizado_por=admin_user,
    )
    with pytest.raises(RuntimeError, match='rollback'):
        with transaction.atomic():
            assert db_maintenance.marcar_notificaciones_leidas(admin_user.pk) == 1
            assert db_maintenance.eliminar_sesiones([session.pk]) == 1
            assert db_maintenance.revocar_excepcion(exception.pk) == 1
            assert limpiar_notificaciones_usuario(admin_user.pk) == 1
            raise RuntimeError('rollback')
    notification.refresh_from_db()
    exception.refresh_from_db()
    assert notification.leida is False
    assert exception.activa is True
    assert Session.objects.filter(pk=session.pk).exists()


def test_sesiones_solo_claves_identificadas_conteo_duplicados_y_vacias(admin_user):
    from django.contrib.sessions.models import Session

    from logs.db_maintenance import eliminar_sesiones
    for key in ['target', 'unrelated']:
        Session.objects.create(session_key=key, session_data='',
                               expire_date=timezone.now() + timedelta(days=1))
    assert eliminar_sesiones([]) == 0
    assert eliminar_sesiones(['target', 'target', 'missing']) == 1
    assert list(Session.objects.values_list('session_key', flat=True)) == ['unrelated']


@pytest.mark.parametrize('name,parameters', [
    ('depurar_notificaciones', dict(modo='todos', dias=0, incluir_no_leidas=True,
        usuario_id=None, referencia=timezone.now(), dry_run=False)),
    ('depurar_notificaciones', dict(modo='usuario', dias=0, incluir_no_leidas=True,
        usuario_id=None, referencia=timezone.now(), dry_run=False)),
    ('depurar_notificaciones', dict(modo='antiguas', dias=-1, incluir_no_leidas=True,
        usuario_id=None, referencia=timezone.now(), dry_run=False)),
    ('eliminar_sesiones', dict(claves=None)),
    ('eliminar_sesiones', dict(claves=['good', None])),
    ('eliminar_sesiones', dict(claves='not-an-array')),
    ('revocar_excepcion', dict(excepcion_id=None)),
    ('revocar_excepcion', dict(excepcion_id=0)),
    ('marcar_notificaciones_leidas', dict(usuario_id=None)),
    ('marcar_notificaciones_leidas', dict(usuario_id=-1)),
])
def test_parametros_invalidos_no_modifican_nada(admin_user, name, parameters):
    from logs import db_maintenance
    n = Notificacion.objects.create(usuario=admin_user, mensaje='Conservar')
    with pytest.raises(ValueError):
        getattr(db_maintenance, name)(**parameters)
    n.refresh_from_db()
    assert n.leida is False


@pytest.mark.parametrize('sql,parameters', [
    ('CALL public.jobdevs_depurar_notificaciones(%s,%s,%s,%s,%s,%s,%s)',
     ['todos', 0, True, None, timezone.now(), False, 0]),
    ('CALL public.jobdevs_depurar_notificaciones(%s,%s,%s,%s,%s,%s,%s)',
     ['usuario', 0, True, None, timezone.now(), False, 0]),
    ('CALL public.jobdevs_depurar_notificaciones(%s,%s,%s,%s,%s,%s,%s)',
     ['antiguas', -1, True, None, timezone.now(), False, 0]),
    ('CALL public.jobdevs_eliminar_sesiones(%s,%s)', [None, 0]),
    ('CALL public.jobdevs_eliminar_sesiones(%s,%s)', [['valid', None], 0]),
    ('CALL public.jobdevs_revocar_excepcion(%s,%s)', [None, 0]),
    ('CALL public.jobdevs_marcar_notificaciones_leidas(%s,%s)', [None, 0]),
])
def test_sql_directo_rechaza_parametros_peligrosos(admin_user, sql, parameters):
    if connection.vendor != 'postgresql':
        pytest.skip('Contrato nativo PostgreSQL')
    from django.db import DatabaseError
    n = Notificacion.objects.create(usuario=admin_user, mensaje='Conservar')
    with pytest.raises(DatabaseError):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, parameters)
    n.refresh_from_db()
    assert n.leida is False


def test_catalogo_y_reversibilidad_procedimientos():
    if connection.vendor != 'postgresql':
        pytest.skip('Catálogo nativo PostgreSQL')
    import importlib
    migration = importlib.import_module('logs.migrations.0009_procedimientos_mantenimiento')
    expected = {
        'jobdevs_depurar_notificaciones', 'jobdevs_eliminar_sesiones',
        'jobdevs_revocar_excepcion', 'jobdevs_marcar_notificaciones_leidas',
    }
    query = """SELECT proname, prokind, prosecdef, proconfig FROM pg_proc
               WHERE pronamespace = 'public'::regnamespace AND proname = ANY(%s)"""
    with connection.cursor() as cursor:
        cursor.execute(query, [list(expected)])
        rows = cursor.fetchall()
        assert {row[0] for row in rows} == expected
        assert len(rows) == 4
        assert all(row[1:] == ('p', False, ['search_path=public, pg_temp']) for row in rows)
        cursor.execute(migration.REVERSE_SQL)
        cursor.execute(query, [list(expected)])
        assert cursor.fetchall() == []
        cursor.execute(migration.FORWARD_SQL)
        cursor.execute(query, [list(expected)])
        assert {row[0] for row in cursor.fetchall()} == expected


def test_revocacion_fallo_auditoria_revierte_cambio_y_no_duplica_log(
    admin_client, admin_user, desarrollador_user, monkeypatch,
):
    from logs.models import LogAuditoria
    from usuarios.models import ExcepcionFichaSena
    exception = ExcepcionFichaSena.objects.create(
        desarrollador=desarrollador_user.perfil_desarrollador, numero_ficha='3000123',
        justificacion='Temporal', autorizado_por=admin_user,
    )
    def fail_audit(**kwargs):
        raise RuntimeError('auditoría falló')
    monkeypatch.setattr(LogAuditoria.objects, 'create', fail_audit)
    with pytest.raises(RuntimeError, match='auditoría falló'):
        admin_client.post(reverse('admin_revocar_excepcion_ficha_sena', args=[exception.pk]))
    exception.refresh_from_db()
    assert exception.activa is True
    assert not LogAuditoria.objects.filter(tabla_afectada='excepciones_ficha_sena').exists()


def test_revocacion_inexistente_sigue_404_sin_auditoria(admin_client):
    from logs.models import LogAuditoria
    response = admin_client.post(reverse('admin_revocar_excepcion_ficha_sena', args=[9999999]))
    assert response.status_code == 404
    assert not LogAuditoria.objects.filter(tabla_afectada='excepciones_ficha_sena').exists()


def test_actualizacion_excepcion_repetida_y_ausente_retorna_filas(admin_user, desarrollador_user):
    from logs.db_maintenance import revocar_excepcion
    from usuarios.models import ExcepcionFichaSena
    exception = ExcepcionFichaSena.objects.create(
        desarrollador=desarrollador_user.perfil_desarrollador, numero_ficha='3000123',
        justificacion='Temporal', autorizado_por=admin_user,
    )
    assert revocar_excepcion(exception.pk) == 1
    assert revocar_excepcion(exception.pk) == 1
    assert revocar_excepcion(9999999) == 0


def test_dry_run_permitido_en_transaccion_solo_lectura():
    if connection.vendor != 'postgresql':
        pytest.skip('Transacciones nativas PostgreSQL')
    import psycopg
    parameters = connection.get_connection_params()
    with psycopg.connect(**parameters) as read_only:
        read_only.read_only = True
        with read_only.cursor() as cursor:
            cursor.execute('CALL public.jobdevs_depurar_notificaciones(%s,%s,%s,%s,%s,%s,%s)',
                           ['antiguas', 90, True, None, timezone.now(), True, 0])
            assert cursor.fetchone()[0] == 0


@pytest.mark.django_db(transaction=True)
def test_dos_purgas_concurrentes_no_duplican_conteos(admin_user):
    if connection.vendor != 'postgresql':
        pytest.skip('Bloqueo de filas PostgreSQL')
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import connections

    from notificaciones.services import depurar_notificaciones
    notifications = [Notificacion(usuario=admin_user, mensaje=f'Antigua {i}', leida=True)
                     for i in range(10)]
    Notificacion.objects.bulk_create(notifications)
    Notificacion.objects.filter(usuario=admin_user).update(fecha=timezone.now() - timedelta(days=100))
    barrier = Barrier(2)
    def purge():
        try:
            barrier.wait(timeout=10)
            return depurar_notificaciones()
        finally:
            connections.close_all()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(purge) for _ in range(2)]
        totals = [future.result(timeout=15) for future in futures]
    assert sorted(totals) == [0, 10]
    assert not Notificacion.objects.filter(usuario=admin_user).exists()
