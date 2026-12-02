"""Los días transcurridos y las ventanas mensuales usan el día de Bogotá, no el día UTC.

A las 21:00 en Bogotá del 30/06 ya son las 02:00 UTC del 01/07.
"""

import datetime

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.utils import timezone

from avances.models import Avance
from contrataciones.models import Contratacion
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto
from usuarios.views.admin_sections import _contexto_sec_proyectos
from usuarios.views.dev_analytics import build_dev_activity_series

User = get_user_model()


@pytest.fixture
def noche_en_bogota(monkeypatch):
    """21:00 del 30/06/2030 en Bogotá == 02:00 UTC del 01/07/2030."""
    ahora = datetime.datetime(2030, 7, 1, 2, 0, tzinfo=datetime.UTC)
    monkeypatch.setattr(timezone, 'now', lambda: ahora)
    assert timezone.localdate() == datetime.date(2030, 6, 30)


def test_la_serie_del_desarrollador_termina_en_el_mes_local(noche_en_bogota, desarrollador_user, empresa_user):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Serie', descripcion='D', tipo_solucion='sitio_web',
        estado='en_desarrollo')
    hito = Entregable.objects.create(proyecto=proyecto, titulo='H', estado='completado')
    avance = Avance.objects.create(
        proyecto=proyecto, desarrollador=desarrollador_user, entregable=hito, descripcion='a')
    Avance.objects.filter(pk=avance.pk).update(
        fecha_hora=timezone.make_aware(datetime.datetime(2030, 6, 30, 20, 0)))

    puntos, total_hitos, _ = build_dev_activity_series(
        desarrollador_user, Postulacion.objects.filter(desarrollador=desarrollador_user))

    assert [p['etiqueta'] for p in puntos] == ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun']
    assert puntos[-1]['hitos'] == 1 and total_hitos == 1


def test_los_dias_de_retraso_se_cuentan_con_la_fecha_local(noche_en_bogota, desarrollador_user, empresa_user):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Retrasado', descripcion='D', tipo_solucion='sitio_web',
        estado='en_desarrollo')
    contratacion = Contratacion.objects.create(
        proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user, estado='activa')
    Contratacion.objects.filter(pk=contratacion.pk).update(fecha_inicio=datetime.date(2030, 6, 20))

    contexto = _contexto_sec_proyectos(
        RequestFactory().get('/'), proy_stats={'total_proyectos': 1, 'p_pub': 0, 'p_des': 1, 'p_fin': 0}, p_ret=0)

    (alerta,) = contexto['alertas_retraso']
    assert alerta[0] == 'Retrasado' and alerta[3] == 10  # 20/06 → 30/06
