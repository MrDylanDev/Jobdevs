"""Pruebas de los constructores de series y métricas del dashboard de la empresa.

Reciben `hoy` por parámetro, así que se fijan con fechas absolutas. Los valores
esperados están calculados a mano a partir del escenario de cada test.
"""

import datetime
import json
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from avances.models import Avance
from contrataciones.models import Contratacion, ContratoDigital
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto
from usuarios.views.empresa_analytics import (
    build_escrow_metrics,
    build_inicio_activity_series,
    build_ledger_analytics,
    build_stack_breakdown,
)

User = get_user_model()
HOY = datetime.date(2030, 6, 15)


def _en(anio, mes, dia, hora=12):
    return timezone.make_aware(datetime.datetime(anio, mes, dia, hora, 0))


@pytest.fixture
def devs(db):
    return [
        User.objects.create_user(
            username=f'an_dev{i}', email=f'an_dev{i}@test.jobdevs', nombre=f'An Dev {i}',
            rol='desarrollador', estado='activo', password='TestPass123!')
        for i in range(3)
    ]


@pytest.fixture
def fabrica(empresa_user, devs):
    contador = iter(range(100))

    def crear(*, estado='en_desarrollo', tipo='sitio_web', monto=0, moneda='COP',
              firmado=True, dev=None, empresa=None):
        n = next(contador)
        proyecto = Proyecto.objects.create(
            empresa=empresa or empresa_user, titulo=f'Analytics {n}', descripcion='D',
            tipo_solucion=tipo, estado=estado, vacantes=3)
        postulacion = Postulacion.objects.create(
            proyecto=proyecto, desarrollador=dev or devs[0], estado='aceptada')
        contrato = ContratoDigital.objects.create(
            postulacion=postulacion, monto=monto, moneda=moneda,
            firmado_empresa=firmado, firmado_desarrollador=firmado,
            estado='firmado' if firmado else 'borrador')
        return proyecto, contrato

    return crear


def _contratos(empresa):
    return list(ContratoDigital.objects.filter(
        postulacion__proyecto__empresa=empresa,
    ).select_related('postulacion__proyecto', 'contratacion'))


class TestSerieDeActividadDeInicio:
    def test_cuenta_por_dia_dentro_de_la_ventana_de_30_dias(self, empresa_user, devs, fabrica):
        proyecto, _ = fabrica()
        hito = Entregable.objects.create(proyecto=proyecto, titulo='H', estado='completado')
        Entregable.objects.create(proyecto=proyecto, titulo='Pendiente', estado='pendiente')
        avance_dentro = Avance.objects.create(
            proyecto=proyecto, desarrollador=devs[0], entregable=hito, descripcion='a')
        hito_pendiente = Entregable.objects.get(proyecto=proyecto, titulo='Pendiente')
        avance_fuera = Avance.objects.create(
            proyecto=proyecto, desarrollador=devs[0], entregable=hito_pendiente, descripcion='b')
        Avance.objects.filter(pk=avance_dentro.pk).update(fecha_hora=_en(2030, 6, 10))
        Avance.objects.filter(pk=avance_fuera.pk).update(fecha_hora=_en(2030, 5, 16))  # un día antes
        Entregable.objects.filter(pk=hito.pk).update(fecha_creacion=_en(2030, 6, 15))
        Postulacion.objects.filter(proyecto=proyecto).update(fecha=_en(2030, 5, 17))  # primer día

        serie = build_inicio_activity_series(empresa_user, hoy=HOY)

        assert serie['avances']['total_30d'] == 1
        assert serie['avances']['total_14d'] == 1  # 02/06–15/06 incluye el 10/06
        assert serie['postulaciones']['total_30d'] == 1
        assert serie['hitos']['total_30d'] == 1 and serie['hitos']['total_14d'] == 1
        puntos = serie['avances']['puntos_30d']
        assert len(puntos) == 30 and len(serie['avances']['puntos_14d']) == 14
        assert (puntos[0]['fecha'], puntos[-1]['fecha']) == ('2030-05-17', '2030-06-15')
        assert next(p for p in puntos if p['fecha'] == '2030-06-10')['valor'] == 1
        assert serie['avances']['label'] == 'Entregables enviados'

    def test_ignora_la_actividad_de_otras_empresas(self, empresa_user, devs, fabrica):
        otra = User.objects.create_user(
            username='an_otra', email='an_otra@test.jobdevs', nombre='Otra',
            rol='empresa', estado='activo', password='TestPass123!')
        proyecto_ajeno, _ = fabrica(empresa=otra)
        Postulacion.objects.filter(proyecto=proyecto_ajeno).update(fecha=_en(2030, 6, 14))
        assert build_inicio_activity_series(empresa_user, hoy=HOY)['postulaciones']['total_30d'] == 0


class TestMetricasDeCustodia:
    def test_devenga_por_hitos_y_por_proyecto_finalizado(self, empresa_user, fabrica):
        en_curso, _ = fabrica(monto=1000)
        Entregable.objects.create(proyecto=en_curso, titulo='H1', estado='completado')
        Entregable.objects.create(proyecto=en_curso, titulo='H2', estado='pendiente')
        fabrica(estado='finalizado', monto=400)
        fabrica(monto=100, moneda='usd')
        fabrica(monto=9999, firmado=False)  # borrador: no cuenta

        m = build_escrow_metrics(_contratos(empresa_user))

        assert m['moneda_principal'] == 'COP'
        assert m['presupuesto_total_comprometido'] == Decimal(1400)
        assert m['fondos_liberados'] == Decimal(900)   # 1000 * 1/2 + 400
        assert m['fondos_en_custodia'] == Decimal(500)
        assert m['porcentaje_fondos_liberados'] == 64   # 900 / 1400
        assert m['resumen_monedas_secundarias'] == [{
            'moneda': 'USD', 'comprometido': Decimal(100),
            'devengado': Decimal(0), 'por_devengar': Decimal(100),
        }]

    def test_sin_contratos_todo_en_cero(self):
        m = build_escrow_metrics([])
        assert m['moneda_principal'] == 'COP'
        assert (m['presupuesto_total_comprometido'], m['fondos_liberados']) == (0, 0)
        assert m['porcentaje_fondos_liberados'] == 0 and m['resumen_monedas_secundarias'] == []

    def test_sin_cop_la_moneda_principal_es_la_primera_encontrada(self, empresa_user, fabrica):
        fabrica(monto=250, moneda='EUR')
        m = build_escrow_metrics(_contratos(empresa_user))
        assert m['moneda_principal'] == 'EUR'
        assert m['presupuesto_total_comprometido'] == Decimal(250)
        assert m['resumen_monedas_secundarias'] == []


class TestLedger:
    def test_ledger_kpis_y_series_mensuales(self, empresa_user, devs, fabrica):
        proyecto, contrato = fabrica(monto=1000, dev=devs[0])
        _, contrato_viejo = fabrica(monto=500, dev=devs[0])
        Entregable.objects.create(proyecto=proyecto, titulo='H1', estado='completado')
        Entregable.objects.create(proyecto=proyecto, titulo='H2', estado='pendiente')
        Entregable.objects.filter(proyecto=proyecto, estado='completado').update(
            fecha_creacion=_en(2030, 6, 3))
        ContratoDigital.objects.filter(pk=contrato.pk).update(fecha_creacion=_en(2030, 6, 10))
        ContratoDigital.objects.filter(pk=contrato_viejo.pk).update(fecha_creacion=_en(2029, 8, 20))
        # dev0 contratado dos veces, dev1 una: 1 de 2 recontratado.
        Contratacion.objects.create(proyecto=proyecto, empresa=empresa_user, desarrollador=devs[0], estado='activa')
        Contratacion.objects.create(
            proyecto=contrato_viejo.postulacion.proyecto, empresa=empresa_user,
            desarrollador=devs[0], estado='finalizada')
        Contratacion.objects.create(
            proyecto=proyecto, empresa=empresa_user, desarrollador=devs[1], estado='activa')

        ctx = build_ledger_analytics(empresa_user, _contratos(empresa_user), HOY)
        datasets = json.loads(ctx['chart_datasets_json'])

        assert ctx['capital_ejecutado'] == 1500
        assert (ctx['total_devs_historicos'], ctx['tasa_recontratacion']) == (2, 50.0)
        assert (ctx['hitos_completados_total'], ctx['hitos_totales_total']) == (1, 2)
        assert ctx['tasa_cumplimiento_hitos'] == 50.0 and ctx['gauge_dash_hitos'] == 119
        assert [m['mes'] for m in ctx['meses_ledger']] == ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun']
        assert [m['monto'] for m in ctx['meses_ledger']] == [0, 0, 0, 0, 0, 1000.0]
        contratado = datasets['contratado']
        assert [p['mes'] for p in contratado['puntos_12m']][:2] == ['Jul', 'Ago']  # jul/2029 → jun/2030
        assert contratado['puntos_12m'][1]['valor'] == 500.0
        assert (contratado['total_6m'], contratado['total_12m']) == (1000.0, 1500.0)
        assert datasets['hitos_qty']['total_12m'] == 1 and datasets['hitos_qty']['total_6m'] == 1
        # 1 hito completado en junio de un proyecto con 2 hitos y monto 1000 → 500 liquidado.
        assert datasets['liquidado']['puntos_12m'][-1] == {'mes': 'Jun', 'valor': 500.0}

    def test_sin_hitos_el_cumplimiento_es_cien(self, empresa_user):
        ctx = build_ledger_analytics(empresa_user, [], HOY)
        assert ctx['tasa_cumplimiento_hitos'] == 100.0 and ctx['gauge_dash_hitos'] == 238
        assert (ctx['capital_ejecutado'], ctx['tasa_recontratacion']) == (0, 0)

    def test_los_12_meses_cruzan_el_cambio_de_anio(self, empresa_user):
        ctx = build_ledger_analytics(empresa_user, [], datetime.date(2030, 2, 10))
        meses = [p['mes'] for p in json.loads(ctx['chart_datasets_json'])['contratado']['puntos_12m']]
        assert meses == ['Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic', 'Ene', 'Feb']


class TestDesgloseDeStack:
    def test_reparte_el_gasto_por_tipo_de_solucion(self, empresa_user, fabrica):
        fabrica(tipo='sitio_web', monto=750)
        fabrica(tipo='app_movil', monto=250)

        desglose, real = build_stack_breakdown(empresa_user, _contratos(empresa_user))

        assert real is True
        assert sorted((d['porcentaje'], d['es_cantidad_proyectos']) for d in desglose) == [(25, False), (75, False)]
        assert sum(d['porcentaje'] for d in desglose) == 100
        assert desglose[0]['dash_offset'] == 0 and desglose[1]['dash_offset'] == -desglose[0]['dash_length']
        assert len({d['color'] for d in desglose}) == 2

    def test_sin_montos_cuenta_proyectos_por_tipo(self, empresa_user, fabrica):
        fabrica(tipo='sitio_web', monto=0)
        fabrica(tipo='sitio_web', monto=0)
        fabrica(tipo='app_movil', monto=0)

        desglose, real = build_stack_breakdown(empresa_user, _contratos(empresa_user))

        assert real is True
        assert all(d['es_cantidad_proyectos'] for d in desglose)
        assert sorted(d['total'] for d in desglose) == [1, 2]

    def test_sin_datos_devuelve_el_ejemplo_y_marca_que_no_es_real(self, empresa_user):
        desglose, real = build_stack_breakdown(empresa_user, [])
        assert real is False
        assert [d['label'] for d in desglose] == ['Sitio Web', 'Aplicación Móvil', 'Automatización']
        assert [d['porcentaje'] for d in desglose] == [45, 30, 25]
