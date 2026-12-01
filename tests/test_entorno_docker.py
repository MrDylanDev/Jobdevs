"""
Entorno — el arranque del contenedor web no puede depender del dueno del volumen
de estaticos: cualquier archivo ajeno en /app/staticfiles rompia collectstatic y
dejaba teir_web en crash-loop.
"""

import subprocess
from pathlib import Path

import pytest
from django.conf import settings

RAIZ = Path(settings.BASE_DIR)


@pytest.fixture(scope='module')
def entrypoint():
    return (RAIZ / 'docker' / 'entrypoint.sh').read_text(encoding='utf-8')


@pytest.fixture(scope='module')
def dockerfile():
    return (RAIZ / 'Dockerfile').read_text(encoding='utf-8')


class TestEndurecimientoImagen:
    def test_runtime_usa_libffi_sin_cabeceras_de_compilacion(self, dockerfile):
        runtime = dockerfile.split(' AS production', 1)[1]
        assert 'libffi-dev' not in runtime
        assert 'libffi8' in runtime

    def test_runtime_actualiza_paquetes_heredados_de_la_base(self, dockerfile):
        runtime = dockerfile.split(' AS production', 1)[1]
        assert 'apt-get upgrade -y --no-install-recommends' in runtime

    def test_no_instala_gnupg_si_solo_usa_clave_ascii_signed_by(self, dockerfile):
        runtime = dockerfile.split(' AS production', 1)[1]
        assert 'gnupg' not in runtime
        assert 'signed-by=' in runtime
        assert 'apt.postgresql.org.asc' in runtime

    def test_runtime_retira_instaladores_y_copias_vendorizadas(self, dockerfile):
        runtime = dockerfile.split(' AS production', 1)[1]
        assert 'python -m pip uninstall --yes pip' in runtime
        assert 'sysconfig.get_path("stdlib")' in runtime
        assert '"ensurepip"' in runtime
        assert 'shutil.rmtree' in runtime
        # No borrar solo el SBOM para ocultar las copias de código.
        assert 'bom.cdx.json' not in runtime

    def test_contexto_excluye_media_privada_y_respaldos(self):
        reglas = {
            line.strip() for line in (RAIZ / '.dockerignore').read_text(encoding='utf-8').splitlines()
            if line.strip() and not line.lstrip().startswith('#')
        }
        assert {'private_media/', 'backups/', '*.dump', '*.dump.sha256'} <= reglas


class TestArranqueDelContenedorWeb:
    def test_normaliza_el_dueno_del_volumen_como_root(self, entrypoint):
        assert 'if [ "$(id -u)" -eq 0 ]' in entrypoint
        assert 'appuser:appuser /app/staticfiles' in entrypoint

    def test_baja_privilegios_con_setpriv(self, entrypoint):
        assert 'exec setpriv --reuid=appuser --regid=appuser --init-groups "$0" "$@"' in entrypoint

    def test_home_apunta_al_home_de_appuser(self, entrypoint):
        assert 'export HOME=/app' in entrypoint, (
            'Con HOME=/root gunicorn no puede crear su control socket'
        )

    def test_guardia_de_escritura_antes_de_collectstatic(self, entrypoint):
        assert 'if [ ! -w /app/staticfiles ]' in entrypoint
        assert 'docker volume rm teir_static_files' in entrypoint, (
            'La guardia debe indicar el remedio'
        )
        posicion_guardia = entrypoint.index('if [ ! -w /app/staticfiles ]')
        posicion_collect = entrypoint.index('collectstatic --noinput')
        assert posicion_guardia < posicion_collect, 'La guardia va antes de collectstatic'

    def test_dockerfile_no_fija_usuario_para_permitir_el_ajuste(self, dockerfile):
        assert '\nUSER appuser' not in dockerfile, (
            'El entrypoint necesita arrancar como root para normalizar el volumen'
        )
        assert 'setpriv' in dockerfile

    def test_el_entrypoint_es_bash_valido(self):
        resultado = subprocess.run(
            ['bash', '-n', str(RAIZ / 'docker' / 'entrypoint.sh')],
            capture_output=True, text=True,
        )
        assert resultado.returncode == 0, resultado.stderr
