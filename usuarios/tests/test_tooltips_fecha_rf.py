"""Fecha real, sin inventar fechas ni contaminar badges vecinos (HTML/HTMX)."""
from datetime import timedelta

import pytest
from django.urls import reverse

from proyectos.models import Proyecto
from usuarios.models import PerfilDesarrollador, PerfilEmpresa
from usuarios.tests.test_cierre_badges_rf import FECHA, Badges, usuario

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize('tipo', ['empresa', 'desarrollador'])
@pytest.mark.parametrize('verificado', [False, True])
def test_tooltip_perfil_no_inventa_fecha(client, tipo, verificado):
    objetivo = usuario('fecha_no_inventada', tipo)
    modelo = PerfilEmpresa if tipo == 'empresa' else PerfilDesarrollador
    estado = ('verificada' if tipo == 'empresa' else 'verificado') if verificado else 'en_revision'
    modelo.objects.update_or_create(usuario=objetivo, defaults={
        'estado_verificacion': estado,
        # Fecha obsoleta en pendientes; fecha desconocida en verificados legados.
        'fecha_verificacion': None if verificado else FECHA,
    })
    client.force_login(usuario('lector_fecha_no_inventada', 'desarrollador'))
    respuesta = client.get(reverse(f'detalle_{tipo}', args=[objetivo.pk]))
    assert respuesta.status_code == 200
    badge, = Badges(respuesta.content.decode(), f'badge-{tipo}').badges
    assert badge['attrs']['title'] == badge['texto']
    assert '15/04/2026' not in badge['attrs']['title']


@pytest.mark.parametrize('htmx', [False, True])
def test_tooltip_catalogo_fecha_por_empresa_sin_contaminacion(client, htmx):
    for indice, estado in enumerate(['verificada', 'verificada', 'en_revision', 'verificada']):
        empresa = usuario(f'fecha_empresa_{indice}', 'empresa')
        PerfilEmpresa.objects.update_or_create(usuario=empresa, defaults={
            'estado_verificacion': estado,
            'fecha_verificacion': FECHA + timedelta(days=indice) if indice < 3 else None,
        })
        Proyecto.objects.create(empresa=empresa, titulo=f'Fecha propia {indice}', estado='publicado')
    client.force_login(usuario('lector_fechas_catalogo', 'desarrollador'))
    respuesta = client.get(reverse('listar_proyectos'), **({'HTTP_HX_REQUEST': 'true'} if htmx else {}))
    assert respuesta.status_code == 200
    badges = Badges(respuesta.content.decode(), 'badge-verificacion').badges
    assert len(badges) == 4
    assert [b['attrs']['title'] for b in badges] == [
        'Empresa Verificada', 'En Revisión',
        'Empresa Verificada · Verificada el 16/04/2026',
        'Empresa Verificada · Verificada el 15/04/2026',
    ]
