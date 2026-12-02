"""Pruebas de la lógica pura de los selectors del dashboard del desarrollador."""

import datetime

from usuarios.selectors_desarrollador import conversaciones_chat, proximo_proyecto


def _p(pid, fecha=None, estado='en_desarrollo'):
    return {'proyecto_id': pid, 'fecha_fin': fecha, 'estado': estado}


class TestProximoProyecto:
    def test_sin_proyectos(self):
        assert proximo_proyecto([]) == (None, None)

    def test_elige_la_fecha_mas_cercana(self):
        lejano = _p(1, datetime.date(2030, 6, 1))
        cercano = _p(2, datetime.date(2030, 1, 1))
        assert proximo_proyecto([lejano, cercano]) == (cercano, datetime.date(2030, 1, 1))

    def test_ignora_los_que_no_tienen_fecha_si_hay_alguno_con_fecha(self):
        sin_fecha = _p(1)
        con_fecha = _p(2, datetime.date(2031, 1, 1))
        assert proximo_proyecto([sin_fecha, con_fecha])[0] is con_fecha

    def test_sin_ninguna_fecha_devuelve_el_primero_y_sin_entrega(self):
        primero, segundo = _p(1), _p(2)
        assert proximo_proyecto([primero, segundo]) == (primero, None)

    def test_no_reordena_la_lista_original(self):
        lista = [_p(1, datetime.date(2030, 6, 1)), _p(2, datetime.date(2030, 1, 1))]
        proximo_proyecto(lista)
        assert [p['proyecto_id'] for p in lista] == [1, 2]


class TestConversacionesChat:
    class _SinNegociaciones:
        def filter(self, **_):
            return self

        def select_related(self, *_):
            return []

    def test_incluye_solo_proyectos_en_desarrollo(self):
        activos = [_p(1), _p(2, estado='en_revision')]
        resultado = conversaciones_chat(activos, self._SinNegociaciones())
        assert [c['proyecto_id'] for c in resultado] == [1]

    def test_sin_proyectos_ni_negociaciones_queda_vacio(self):
        assert conversaciones_chat([], self._SinNegociaciones()) == []
