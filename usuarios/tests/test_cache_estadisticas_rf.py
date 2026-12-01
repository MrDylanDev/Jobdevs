"""RF-N27: coherencia de claves reales, no solo de IDs de administradores."""
import pytest
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse


@pytest.fixture(autouse=True)
def limpiar_cache_estadisticas():
    cache.clear()
    yield
    cache.clear()


def test_helper_invalida_estadisticas_sin_borrar_claves_ajenas():
    from usuarios.views.admin_api import invalidar_cache_administradores

    for key in ('admin_id', 'admin_ids_list', 'admin:global_stats'):
        cache.set(key, 'anterior', 60)
    cache.set('otra:clave', 'conservar', 60)
    invalidar_cache_administradores()
    assert all(cache.get(key) is None for key in ('admin_id', 'admin_ids_list', 'admin:global_stats'))
    assert cache.get('otra:clave') == 'conservar'


@pytest.mark.parametrize('operacion', ['crear', 'actualizar', 'eliminar', 'bulk_activate', 'bulk_suspend', 'toggle'])
def test_mutaciones_de_no_administradores_invalidan_estadisticas(
    operacion, admin_client, desarrollador_user, django_capture_on_commit_callbacks,
):
    usuario = desarrollador_user
    cache.set('admin:global_stats', {'desarrolladores': 'desactualizado'}, 60)
    with override_settings(TESTING=False), django_capture_on_commit_callbacks(execute=True):
        if operacion == 'crear':
            response = admin_client.post(reverse('api_crear_usuario'), {
                'username': 'nuevo_cache', 'email': 'nuevo_cache@example.test',
                'password': 'TestPass123!', 'rol': 'desarrollador',
            }, content_type='application/json')
            esperado = 201
        elif operacion == 'actualizar':
            response = admin_client.put(reverse('api_actualizar_usuario', args=[usuario.pk]), {
                'estado': 'suspendido',
            }, content_type='application/json')
            esperado = 200
        elif operacion == 'eliminar':
            response = admin_client.delete(reverse('api_eliminar_usuario', args=[usuario.pk]))
            esperado = 200
        elif operacion.startswith('bulk_'):
            response = admin_client.post(reverse('api_bulk_toggle'), {
                'ids': [usuario.pk], 'action': operacion.removeprefix('bulk_'),
            }, content_type='application/json')
            esperado = 200
        else:
            response = admin_client.post(reverse('admin_toggle_usuario', args=[usuario.pk]))
            esperado = 302
        assert response.status_code == esperado, response.content
    assert cache.get('admin:global_stats') is None


def test_commit_reinvalida_estadistica_repoblada_durante_la_transaccion(
    admin_client, desarrollador_user, django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        response = admin_client.post(reverse('api_bulk_toggle'), {
            'ids': [desarrollador_user.pk], 'action': 'suspend',
        }, content_type='application/json')
        assert response.status_code == 200
        cache.set('admin:global_stats', 'repoblado antes del commit', 60)
    assert callbacks, 'La invalidación debe repetirse tras confirmar la transacción.'
    assert cache.get('admin:global_stats') is None
