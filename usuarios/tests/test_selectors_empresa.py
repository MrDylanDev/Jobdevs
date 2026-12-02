"""Pruebas de la lógica pura de los selectors del dashboard de la empresa."""

import datetime
from types import SimpleNamespace

from usuarios.selectors_empresa import pasos_onboarding, roadmap_proyectos

HOY = datetime.date(2030, 6, 15)


def _fila(pid, fecha=None, completados=0, totales=0, hitos=()):
    return {
        'proyecto_id': pid, 'titulo': f'P{pid}', 'fecha_fin': fecha,
        'hitos_completados': completados, 'hitos_totales': totales, 'lista_hitos': list(hitos),
    }


class TestRoadmapProyectos:
    def test_sin_proyectos(self):
        assert roadmap_proyectos([], HOY) == ([], None)

    def test_porcentaje_dias_y_vencimiento(self):
        futuro = _fila(1, HOY + datetime.timedelta(days=10), completados=1, totales=3)
        vencido = _fila(2, HOY - datetime.timedelta(days=2), completados=3, totales=3)
        roadmap, primero = roadmap_proyectos([futuro, vencido], HOY)
        assert [r['porcentaje'] for r in roadmap] == [33, 100]
        assert [r['dias_restantes'] for r in roadmap] == [10, -2]
        assert [r['vencido'] for r in roadmap] == [False, True]
        assert [r['es_primero'] for r in roadmap] == [True, False]
        assert primero is roadmap[0]

    def test_sin_fecha_ni_hitos(self):
        roadmap, _ = roadmap_proyectos([_fila(1)], HOY)
        assert roadmap[0]['dias_restantes'] is None
        assert roadmap[0]['vencido'] is False
        assert roadmap[0]['porcentaje'] == 0

    def test_hito_activo_es_el_primero_pendiente_o_en_revision(self):
        hitos = [
            {'titulo': 'Hecho', 'estado': 'completado'},
            {'titulo': 'En revision', 'estado': 'en_revision'},
            {'titulo': 'Pendiente', 'estado': 'pendiente'},
        ]
        roadmap, _ = roadmap_proyectos([_fila(1, hitos=hitos)], HOY)
        assert roadmap[0]['hito_activo_titulo'] == 'En revision'

    def test_sin_hito_activo_usa_el_texto_por_defecto(self):
        roadmap, _ = roadmap_proyectos(
            [_fila(1, hitos=[{'titulo': 'Hecho', 'estado': 'completado'}])], HOY)
        assert roadmap[0]['hito_activo_titulo'] == 'Entregable técnico final'


class TestPasosOnboarding:
    @staticmethod
    def _perfil(logo=None, descripcion='', estado='sin_verificar'):
        return SimpleNamespace(logo=logo, descripcion=descripcion, estado_verificacion=estado)

    def test_cuenta_nueva_no_tiene_pasos_completos(self):
        r = pasos_onboarding(self._perfil(), False, False)
        assert (r['completados'], r['porcentaje']) == (0, 0)
        assert [p['clave'] for p in r['pasos']] == ['perfil', 'verificacion', 'publicar', 'contratar']

    def test_perfil_requiere_logo_y_descripcion_no_vacia(self):
        assert pasos_onboarding(self._perfil(logo='x', descripcion='  '), False, False)['pasos'][0]['completado'] is False
        assert pasos_onboarding(self._perfil(logo='x', descripcion='Hola'), False, False)['pasos'][0]['completado'] is True
        assert pasos_onboarding(self._perfil(logo=None, descripcion='Hola'), False, False)['pasos'][0]['completado'] is False

    def test_verificacion_en_revision_no_cuenta_como_completada(self):
        paso = pasos_onboarding(self._perfil(estado='en_revision'), False, False)['pasos'][1]
        assert (paso['completado'], paso['en_revision']) == (False, True)

    def test_todo_completo_es_cien_por_ciento(self):
        r = pasos_onboarding(self._perfil(logo='x', descripcion='d', estado='verificada'), True, True)
        assert (r['completados'], r['porcentaje']) == (4, 100)
