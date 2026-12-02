"""La fecha límite se evalúa con el día de Bogotá, no con el día UTC.

A las 21:00 en Bogotá ya son las 02:00 UTC del día siguiente: con `now().date()`
una convocatoria que cierra «hoy» se rechazaba, se ocultaba y dejaba de aceptar
postulaciones cinco horas antes de tiempo.
"""

import datetime

import pytest
from django.utils import timezone

from proyectos.models import CategoriaSolucion, Proyecto
from proyectos.services import actualizar_proyecto, publicar_proyecto
from usuarios.selectors_desarrollador import proyectos_explorar

HOY_LOCAL = '2030-06-15'


@pytest.fixture(autouse=True)
def noche_en_bogota(monkeypatch):
    """21:00 del 15/06 en Bogotá == 02:00 UTC del 16/06."""
    ahora = datetime.datetime(2030, 6, 16, 2, 0, tzinfo=datetime.UTC)
    monkeypatch.setattr(timezone, 'now', lambda: ahora)
    assert timezone.localdate().isoformat() == HOY_LOCAL


def _proyecto(empresa, **extra):
    return Proyecto.objects.create(
        empresa=empresa, titulo=extra.pop('titulo', 'Cierra hoy'), descripcion='D',
        tipo_solucion='sitio_web', estado='publicado', vacantes=2, **extra,
    )


def test_publicar_acepta_una_fecha_limite_de_hoy(empresa_user):
    proyecto = publicar_proyecto(empresa_user, {
        'titulo': 'P', 'descripcion': 'D', 'tipo_solucion': 'sitio_web', 'vacantes': '1',
        'fecha_limite': HOY_LOCAL, 'fecha_cumplimiento': HOY_LOCAL,
    })
    assert proyecto.fecha_limite.isoformat() == HOY_LOCAL


def test_editar_acepta_una_fecha_limite_de_hoy(empresa_user):
    proyecto = _proyecto(empresa_user)
    actualizar_proyecto(proyecto, {
        'titulo': 'P', 'descripcion': 'D', 'tipo_solucion': 'sitio_web', 'vacantes': '1',
        'fecha_limite': HOY_LOCAL, 'modalidad': 'remoto',
    }, CategoriaSolucion.objects.all())
    proyecto.refresh_from_db()
    assert proyecto.fecha_limite.isoformat() == HOY_LOCAL


def test_un_proyecto_que_cierra_hoy_sigue_aceptando_postulaciones(empresa_user):
    proyecto = _proyecto(empresa_user, fecha_limite=datetime.date(2030, 6, 15))
    assert proyecto.acepta_postulaciones is True


def test_un_proyecto_vencido_ayer_no_acepta_postulaciones(empresa_user):
    proyecto = _proyecto(empresa_user, fecha_limite=datetime.date(2030, 6, 14))
    assert proyecto.acepta_postulaciones is False


def test_el_explorador_del_dashboard_incluye_lo_que_cierra_hoy(empresa_user, desarrollador_user):
    _proyecto(empresa_user, titulo='Cierra hoy', fecha_limite=datetime.date(2030, 6, 15))
    _proyecto(empresa_user, titulo='Vencido ayer', fecha_limite=datetime.date(2030, 6, 14))
    proyectos, _, total = proyectos_explorar(desarrollador_user, set(), 1)
    assert [p.titulo for p in proyectos] == ['Cierra hoy'] and total == 1


def test_el_catalogo_incluye_lo_que_cierra_hoy(dev_client, empresa_user):
    _proyecto(empresa_user, titulo='Cierra hoy', fecha_limite=datetime.date(2030, 6, 15))
    _proyecto(empresa_user, titulo='Vencido ayer', fecha_limite=datetime.date(2030, 6, 14))
    from django.urls import reverse
    html = dev_client.get(reverse('listar_proyectos')).content.decode()
    assert 'Cierra hoy' in html
    assert 'Vencido ayer' not in html
