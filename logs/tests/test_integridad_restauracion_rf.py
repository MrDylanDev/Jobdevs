"""RF-N28: cotejar el checksum del respaldo antes de ejecutar SQL."""
import os
import shutil
import sqlite3

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from logs import backups
from logs.management.commands.verify_db_recovery import Command


@pytest.fixture
def respaldo_con_checksum(tmp_path):
    dump = tmp_path / 'respaldo.dump'
    dump.write_text("CREATE TABLE demo (id INTEGER PRIMARY KEY); INSERT INTO demo VALUES (7);", encoding='utf-8')
    sidecar = dump.with_name(backups.checksum_filename(dump.name))
    sidecar.write_text(f'{backups.sha256_of(dump)}  {dump.name}\n', encoding='utf-8')
    return dump, sidecar


@pytest.mark.parametrize('problema', ['alterado', 'ausente', 'vacio', 'hash_invalido', 'otro_nombre', 'varias_lineas'])
def test_no_restaura_respaldo_sin_integridad_comprobable(respaldo_con_checksum, tmp_path, problema):
    dump, sidecar = respaldo_con_checksum
    if problema == 'alterado':
        dump.write_text('CREATE TABLE alterada (id INTEGER);', encoding='utf-8')
    elif problema == 'ausente':
        sidecar.unlink()
    elif problema == 'vacio':
        sidecar.write_text('', encoding='utf-8')
    elif problema == 'hash_invalido':
        sidecar.write_text('no-es-sha256  respaldo.dump\n', encoding='utf-8')
    elif problema == 'otro_nombre':
        sidecar.write_text(f'{backups.sha256_of(dump)}  otro.dump\n', encoding='utf-8')
    else:
        sidecar.write_text(sidecar.read_text() * 2, encoding='utf-8')
    destino = tmp_path / 'recuperada.sqlite3'
    with pytest.raises(CommandError, match='SHA-256|checksum'):
        Command()._restaurar({}, 'sqlite', str(destino), dump)
    assert not destino.exists(), 'No ejecutar el SQL antes de comprobar integridad.'


def test_restaura_respaldo_con_checksum_correcto(respaldo_con_checksum, tmp_path):
    dump, _ = respaldo_con_checksum
    destino = tmp_path / 'recuperada.sqlite3'
    duracion = Command()._restaurar({}, 'sqlite', str(destino), dump)
    assert duracion >= 0
    with sqlite3.connect(destino) as con:
        assert con.execute('SELECT id FROM demo').fetchall() == [(7,)]


def test_checksum_incorrecto_se_rechaza_antes_de_crear_base(respaldo_con_checksum, monkeypatch, tmp_path):
    dump, _ = respaldo_con_checksum
    dump.write_text('CREATE TABLE alterada (id INTEGER);', encoding='utf-8')
    llamadas = []
    monkeypatch.setattr(Command, '_crear_base_nueva', lambda *args: llamadas.append(args) or str(tmp_path / 'creada.sqlite3'))
    with pytest.raises(CommandError, match='SHA-256|checksum'):
        call_command('verify_db_recovery', dump=str(dump), skip_migration_check=True)
    assert llamadas == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != 'postgresql'
    or not shutil.which(os.environ.get('PG_DUMP_BIN', 'pg_dump'))
    or not shutil.which(os.environ.get('PG_RESTORE_BIN', 'pg_restore')),
    reason='Requiere PostgreSQL aislado y clientes pg_dump/pg_restore',
)
def test_backup_postgresql_restaura_datos_reales_y_rechaza_dump_alterado(tmp_path):
    import psycopg

    from usuarios.models import Usuario

    usuario = Usuario.objects.create_user(
        username='respaldo_integridad', email='respaldo_integridad@example.test',
        nombre='Centinela respaldo', rol='empresa', estado='activo',
    )
    call_command('backup_db', output_dir=str(tmp_path))
    dump, = tmp_path.glob('*.dump')
    assert dump.read_bytes().startswith(b'PGDMP')
    sidecar = dump.with_name(backups.checksum_filename(dump.name))
    assert backups.sha256_of(dump) in sidecar.read_text()

    comando = Command()
    configuracion = connection.settings_dict.copy()
    scratch = comando._crear_base_nueva(configuracion, 'postgresql')
    try:
        comando._restaurar(configuracion, 'postgresql', scratch, dump)
        with psycopg.connect(
            dbname=scratch, user=configuracion['USER'],
            password=configuracion['PASSWORD'], host=configuracion['HOST'],
            port=configuracion['PORT'], connect_timeout=10,
        ) as restaurada:
            fila = restaurada.execute(
                'SELECT username, nombre FROM usuarios WHERE id = %s', [usuario.pk],
            ).fetchone()
        assert fila == ('respaldo_integridad', 'Centinela respaldo')
        with dump.open('ab') as archivo:
            archivo.write(b'alteracion-de-prueba')
        with pytest.raises(CommandError, match='SHA-256'):
            comando._restaurar(configuracion, 'postgresql', scratch, dump)
    finally:
        comando._limpiar(configuracion, 'postgresql', scratch, conservar=False)
