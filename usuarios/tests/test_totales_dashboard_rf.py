"""Los totales no heredan subconjuntos activos ni filtros del directorio."""
import pytest
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from proyectos.models import Proyecto
from usuarios.models import Usuario
from usuarios.views.admin_dashboard import _contexto_sec_proyectos

pytestmark = pytest.mark.django_db


def test_totales_proyectos_tambien_en_contexto_parcial(empresa_user):
    for estado, _ in Proyecto.ESTADO:
        Proyecto.objects.create(empresa=empresa_user, titulo=estado, estado=estado)
    contexto = _contexto_sec_proyectos()
    assert contexto['total_proyectos'] == len(Proyecto.ESTADO)
    assert (contexto['p_pub'], contexto['p_des'], contexto['p_fin']) == (1, 1, 1)


def test_cache_previo_sin_totales_no_rompe_dashboard(admin_client, empresa_user):
    Proyecto.objects.create(empresa=empresa_user, titulo='Revisión', estado='en_revision')
    anterior = (
        {'total_empresas': 1, 'total_devs': 0, 'inactivos': 0, 'suspendidos': 0},
        {'p_pub': 0, 'p_des': 0, 'p_fin': 0}, 0, 0, 0,
    )
    cache.set('admin:global_stats', anterior, 60)
    try:
        with override_settings(TESTING=False):
            respuesta = admin_client.get(reverse('dashboard_admin'), {'user_q': 'ninguno', 'proy_estado': 'publicado'})
        assert respuesta.status_code == 200
        assert respuesta.context['total_usuarios'] == Usuario.objects.count()
        assert respuesta.context['total_proyectos'] == 1
        assert len(respuesta.context['usuarios_todos']) == 0
        assert len(respuesta.context['proyectos_todos']) == 0
    finally:
        cache.delete('admin:global_stats')
