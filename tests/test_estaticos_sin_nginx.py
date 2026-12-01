"""Los estáticos se sirven desde la app (WhiteNoise) para plataformas sin nginx."""
import importlib.util

import pytest
from django.conf import settings
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from django.urls import Resolver404, resolve
from django.views.static import serve
from whitenoise.middleware import WhiteNoiseMiddleware


def test_whitenoise_va_justo_despues_de_securitymiddleware():
    middleware = settings.MIDDLEWARE
    posicion = middleware.index('django.middleware.security.SecurityMiddleware')
    assert middleware[posicion + 1] == 'whitenoise.middleware.WhiteNoiseMiddleware'


def test_los_estaticos_usan_el_almacenamiento_de_whitenoise():
    backend = settings.STORAGES['staticfiles']['BACKEND']
    assert backend == 'whitenoise.storage.CompressedStaticFilesStorage'
    assert settings.STORAGES['default']['BACKEND'] == 'django.core.files.storage.FileSystemStorage'


def _cargar_urls_aislado():
    """Carga config/urls.py como módulo aparte, sin alterar el config.urls real de otras pruebas."""
    ruta = settings.BASE_DIR / 'config' / 'urls.py'
    spec = importlib.util.spec_from_file_location('urls_prueba_media', ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_media_desde_la_app_esta_apagado_por_defecto():
    assert settings.SERVE_MEDIA_FROM_APP is False
    with override_settings(DEBUG=False, SERVE_MEDIA_FROM_APP=False):
        urls = _cargar_urls_aislado()
        with pytest.raises(Resolver404):
            resolve('/media/logos/ejemplo.png', urlconf=urls)


def test_media_desde_la_app_se_activa_solo_con_la_variable():
    with override_settings(DEBUG=False, SERVE_MEDIA_FROM_APP=True):
        urls = _cargar_urls_aislado()
        coincidencia = resolve('/media/logos/ejemplo.png', urlconf=urls)
    assert coincidencia.func is serve
    assert coincidencia.kwargs['path'] == 'logos/ejemplo.png'


@pytest.mark.django_db
def test_whitenoise_sirve_un_estatico_recolectado(tmp_path):
    destino = tmp_path / 'staticfiles'
    with override_settings(STATIC_ROOT=str(destino)):
        call_command('collectstatic', interactive=False, verbosity=0)
        middleware = WhiteNoiseMiddleware(lambda request: HttpResponse(status=404))
        peticion = RequestFactory().get('/static/IMG/JobDevs_logo_vector_transparente.svg')
        respuesta = middleware(peticion)
        contenido = b''.join(respuesta.streaming_content) if respuesta.streaming else respuesta.content
    assert respuesta.status_code == 200
    assert respuesta['Content-Type'].startswith('image/svg+xml')
    assert b'<svg' in contenido
