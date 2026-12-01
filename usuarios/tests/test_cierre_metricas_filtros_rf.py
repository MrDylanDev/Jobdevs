"""RF 1.3.1 / 1.3.3: valores exactos, unión paginada y filtros AND."""
from datetime import UTC, datetime

import pytest
from django.urls import reverse

from proyectos.models import Proyecto
from usuarios.models import Usuario

pytestmark = pytest.mark.django_db


def nuevo(nombre, rol='desarrollador', estado='activo', **kwargs):
    return Usuario.objects.create_user(username=nombre, nombre=nombre,
                                      email=f'{nombre}@rf.invalid', rol=rol, estado=estado,
                                      is_active=(estado == 'activo'), **kwargs)


@pytest.fixture
def mezcla(admin_user):
    for i, estado in enumerate(['activo', 'activo', 'inactivo', 'suspendido']):
        nuevo(f'empresa_metrica_{i}', 'empresa', estado)
    for i, estado in enumerate(['activo', 'activo', 'activo', 'inactivo', 'suspendido']):
        nuevo(f'dev_metrica_{i}', estado=estado)
    empresa = Usuario.objects.get(username='empresa_metrica_0')
    estados = ['publicado', 'publicado', 'en_desarrollo', 'en_desarrollo', 'en_desarrollo',
               'finalizado', 'en_revision', 'inactivo', 'rechazado', 'en_disputa']
    for i, estado in enumerate(estados):
        Proyecto.objects.create(empresa=empresa, titulo=f'Proyecto métrica {i}', estado=estado,
                                tipo_solucion='sitio_web')
    return admin_user


def test_rf_131_desglose_numerico_exacto_estados(client, mezcla):
    client.force_login(mezcla)
    r = client.get(reverse('dashboard_admin'))
    assert r.status_code == 200
    c = r.context
    assert {k: c[k] for k in ['p_pub', 'p_des', 'p_fin']} == {'p_pub': 2, 'p_des': 3, 'p_fin': 1}
    # Los totales por rol incluyen todas las cuentas, no solo las habilitadas.
    assert c['total_empresas'] == 4
    assert c['total_devs'] == 5
    assert c['empresas_activas'] == 2
    assert c['desarrolladores_activos'] == 3
    assert c['usuarios_inactivos'] == 2
    assert c['usuarios_suspendidos'] == 2


def test_rf_131_total_proyectos_incluye_todos_los_estados(client, mezcla):
    """Total proyectos no debe omitir revisión, disputa, inactivo ni rechazado."""
    client.force_login(mezcla)
    r = client.get(reverse('dashboard_admin'))
    assert r.status_code == 200
    assert r.context['total_proyectos'] == 10


def test_rf_131_total_usuarios_incluye_inactivos_suspendidos_y_admin(client, admin_user):
    existentes = Usuario.objects.count()
    nuevo('actor_total_activo')
    nuevo('actor_total_inactivo', estado='inactivo')
    nuevo('actor_total_suspendido', 'empresa', 'suspendido')
    client.force_login(admin_user)
    r = client.get(reverse('dashboard_admin'))
    assert r.status_code == 200
    assert r.context['total_usuarios'] == existentes + 3


@pytest.mark.parametrize('rol', ['empresa', 'desarrollador'])
def test_rf_131_y_133_no_admin_no_recibe_metricas_ni_directorio(client, rol):
    u = nuevo(f'intruso_{rol}', rol)
    client.force_login(u)
    r = client.get(reverse('dashboard_admin'))
    assert r.status_code == 302
    assert r.url == reverse('inicio')
    r = client.get(reverse('api_usuarios'))
    assert r.status_code == 403
    assert 'usuarios' not in r.json()


@pytest.mark.parametrize('superficie', ['api', 'dashboard'])
def test_rf_133_paginacion_union_exacta_sin_duplicados(client, admin_user, superficie):
    esperados = set(Usuario.objects.values_list('id', flat=True))
    empate = datetime(2026, 4, 15, 12, tzinfo=UTC)
    for i in range(63):
        u = nuevo(f'actor_pagina_{i:02}', ['empresa', 'desarrollador', 'administrador'][i % 3],
                  ['activo', 'inactivo', 'suspendido'][i % 3])
        Usuario.objects.filter(pk=u.pk).update(date_joined=empate)
        esperados.add(u.pk)
    client.force_login(admin_user)
    vistos = []
    paginas = 1
    pagina = 1
    while pagina <= paginas:
        if superficie == 'api':
            r = client.get(reverse('api_usuarios'), {'page': pagina, 'limit': 11})
            assert r.status_code == 200
            d = r.json()
            assert d['total'] == len(esperados)
            assert d['page'] == pagina
            paginas = d['total_pages']
            lote = [u['id'] for u in d['usuarios']]
            assert 0 < len(lote) <= 11
        else:
            r = client.get(reverse('dashboard_admin'), {'user_page': pagina})
            assert r.status_code == 200
            page = r.context['usuarios_todos']
            assert page.paginator.count == len(esperados)
            assert page.number == pagina
            paginas = page.paginator.num_pages
            lote = [u.id for u in page]
            assert 0 < len(lote) <= 25
        assert not set(vistos).intersection(lote), f'Duplicados en página {pagina}'
        vistos.extend(lote)
        pagina += 1
    assert set(vistos) == esperados
    assert len(vistos) == len(esperados)


@pytest.mark.parametrize('superficie', ['api', 'dashboard', 'htmx'])
@pytest.mark.parametrize('campo', ['nombre', 'email'])
def test_rf_133_filtros_combinados_texto_rol_estado_fechas(client, admin_user, superficie, campo):
    """Cada señuelo viola exactamente un filtro; bordes del rango son inclusivos."""
    dentro = datetime(2026, 4, 15, 12, tzinfo=UTC)
    desde = datetime(2026, 4, 1, 12, tzinfo=UTC)
    hasta = datetime(2026, 4, 30, 12, tzinfo=UTC)
    specs = [
        ('desde', 'empresa', 'activo', desde, True),
        ('medio', 'empresa', 'activo', dentro, True),
        ('hasta', 'empresa', 'activo', hasta, True),
        ('rol', 'desarrollador', 'activo', dentro, True),
        ('estado', 'empresa', 'inactivo', dentro, True),
        ('antes', 'empresa', 'activo', datetime(2026, 3, 31, 12, tzinfo=UTC), True),
        ('despues', 'empresa', 'activo', datetime(2026, 5, 1, 12, tzinfo=UTC), True),
        ('texto', 'empresa', 'activo', dentro, False),
    ]
    esperados = set()
    for i, (etiqueta, rol, estado, fecha, coincide) in enumerate(specs):
        u = nuevo(f'filtro_{etiqueta}_{campo}', rol, estado)
        cambios = {'date_joined': fecha}
        if coincide:
            cambios[campo] = f'Aguja RF {i}' if campo == 'nombre' else f'aguja{i}@ejemplo.invalid'
        Usuario.objects.filter(pk=u.pk).update(**cambios)
        if etiqueta in ['desde', 'medio', 'hasta']:
            esperados.add(u.pk)
    client.force_login(admin_user)
    params = {'fecha_desde': '2026-04-01', 'fecha_hasta': '2026-04-30'}
    if superficie == 'dashboard':
        params.update(user_q='aGuJa', user_rol='empresa', user_estado='activo')
        r = client.get(reverse('dashboard_admin'), params)
        assert r.status_code == 200
        obtenidos = {u.id for u in r.context['usuarios_todos']}
    else:
        params.update(q='aGuJa', rol='empresa', estado='activo')
        headers = {'HTTP_HX_REQUEST': 'true'} if superficie == 'htmx' else {}
        r = client.get(reverse('api_usuarios'), params, **headers)
        assert r.status_code == 200
        if superficie == 'htmx':
            assert 'text/html' in r['Content-Type']
            obtenidos = {u.id for u in r.context['usuarios']}
        else:
            obtenidos = {u['id'] for u in r.json()}
    assert obtenidos == esperados
