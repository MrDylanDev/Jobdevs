"""Pruebas del servicio de edición de proyectos."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from contrataciones.models import Contratacion
from postulaciones.models import Postulacion
from proyectos.models import CategoriaSolucion, Proyecto
from proyectos.policies import estado_admite_edicion
from proyectos.services import (
    ErrorProyectoInvalido,
    actualizar_datos_basicos_proyecto,
    actualizar_proyecto,
    categorias_para_edicion,
    permite_edicion_tecnica,
)


@pytest.fixture
def proyecto(empresa_user):
    return Proyecto.objects.create(
        empresa=empresa_user, titulo='Original', descripcion='D',
        tipo_solucion='sitio_web', estado='publicado', vacantes=3,
    )


@pytest.fixture
def desarrollador(django_user_model):
    return django_user_model.objects.create_user(
        username='se_dev', email='se_dev@test.jobdevs', nombre='Dev',
        rol='desarrollador', estado='activo', password='TestPass123!',
    )


def _datos(**override):
    base = {
        'titulo': 'Nuevo', 'descripcion': 'Nueva', 'tipo_solucion': 'sitio_web',
        'prioridad': 'alta', 'modalidad': 'remoto', 'vacantes': '3',
    }
    base.update(override)
    return base


def _categorias(proyecto):
    return categorias_para_edicion(proyecto)


@pytest.mark.parametrize('estado,esperado', [
    ('publicado', True), ('en_desarrollo', True), ('en_revision', True),
    ('finalizado', False), ('en_disputa', False), ('retirado', False),
])
def test_estado_admite_edicion(proyecto, estado, esperado):
    proyecto.estado = estado
    assert estado_admite_edicion(proyecto) is esperado


class TestPermiteEdicionTecnica:
    def test_publicado_sin_compromisos(self, proyecto):
        assert permite_edicion_tecnica(proyecto) is True

    def test_con_contratacion_no_permite(self, proyecto, desarrollador, empresa_user):
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador, empresa=empresa_user, estado='cancelada',
        )
        assert permite_edicion_tecnica(proyecto) is False

    def test_con_negociacion_no_permite(self, proyecto, desarrollador):
        Postulacion.objects.create(proyecto=proyecto, desarrollador=desarrollador, estado='en_negociacion')
        assert permite_edicion_tecnica(proyecto) is False

    def test_fuera_de_publicado_no_permite(self, proyecto):
        proyecto.estado = 'en_desarrollo'
        assert permite_edicion_tecnica(proyecto) is False


def test_categorias_conserva_la_actual_aunque_este_inactiva(proyecto):
    activa = CategoriaSolucion.objects.create(nombre='Activa', slug='activa', activo=True)
    inactiva = CategoriaSolucion.objects.create(nombre='Inactiva', slug='inactiva', activo=False)
    otra_inactiva = CategoriaSolucion.objects.create(nombre='Otra', slug='otra', activo=False)
    assert set(categorias_para_edicion(proyecto)) >= {activa}
    assert inactiva not in categorias_para_edicion(proyecto)
    proyecto.categoria = inactiva
    proyecto.save()
    visibles = set(categorias_para_edicion(proyecto))
    assert inactiva in visibles and activa in visibles and otra_inactiva not in visibles


class TestActualizarDatosBasicos:
    def test_guarda_titulo_recortado_y_prioridad(self, proyecto):
        actualizar_datos_basicos_proyecto(proyecto, '  Titulo  ', 'alta')
        proyecto.refresh_from_db()
        assert (proyecto.titulo, proyecto.prioridad) == ('Titulo', 'alta')

    @pytest.mark.parametrize('titulo,prioridad', [
        (None, 'alta'), ('', 'alta'), ('x' * 201, 'alta'), ('ok', 'urgentisima'), ('ok', None),
    ])
    def test_rechaza_entradas_invalidas_sin_guardar(self, proyecto, titulo, prioridad):
        with pytest.raises(ErrorProyectoInvalido, match='Título o prioridad inválidos'):
            actualizar_datos_basicos_proyecto(proyecto, titulo, prioridad)
        proyecto.refresh_from_db()
        assert proyecto.titulo == 'Original'


class TestActualizarProyecto:
    def test_guarda_y_normaliza(self, proyecto):
        actualizar_proyecto(proyecto, _datos(modalidad='hibrido', ciudad='  Cali  '), _categorias(proyecto))
        proyecto.refresh_from_db()
        assert (proyecto.titulo, proyecto.modalidad, proyecto.ciudad) == ('Nuevo', 'hibrido', 'Cali')

    @pytest.mark.parametrize('vacantes', ['0', '-1', 'abc', None])
    def test_vacantes_invalidas(self, proyecto, vacantes):
        datos = _datos(vacantes=vacantes)
        with pytest.raises(ErrorProyectoInvalido, match='mayor o igual a 1'):
            actualizar_proyecto(proyecto, datos, _categorias(proyecto))

    def test_vacantes_por_debajo_de_lo_comprometido(
        self, proyecto, desarrollador, empresa_user, django_user_model,
    ):
        otro = django_user_model.objects.create_user(
            username='se_dev2', email='se_dev2@test.jobdevs', nombre='Dev 2',
            rol='desarrollador', estado='activo', password='TestPass123!',
        )
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador, empresa=empresa_user, estado='activa',
        )
        Postulacion.objects.create(proyecto=proyecto, desarrollador=otro, estado='en_negociacion')
        with pytest.raises(ErrorProyectoInvalido) as exc:
            actualizar_proyecto(proyecto, _datos(vacantes='1'), _categorias(proyecto))
        assert str(exc.value) == (
            "No puedes reducir las vacantes a 1 porque ya hay 2 vacante(s) comprometida(s) "
            "(1 contratos activos y 1 en negociación)."
        )
        proyecto.refresh_from_db()
        assert proyecto.vacantes == 3

    def test_vacantes_iguales_a_lo_comprometido_se_aceptan(self, proyecto, desarrollador, empresa_user):
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador, empresa=empresa_user, estado='activa',
        )
        actualizar_proyecto(proyecto, _datos(vacantes='1'), _categorias(proyecto))
        proyecto.refresh_from_db()
        assert proyecto.vacantes == 1

    def test_fecha_limite_hoy_se_acepta_y_ayer_no(self, proyecto):
        hoy = timezone.now().date()
        actualizar_proyecto(proyecto, _datos(fecha_limite=hoy.isoformat()), _categorias(proyecto))
        with pytest.raises(ErrorProyectoInvalido, match='anterior a la fecha actual'):
            actualizar_proyecto(
                proyecto, _datos(fecha_limite=(hoy - timedelta(days=1)).isoformat()), _categorias(proyecto),
            )

    @pytest.mark.parametrize('campo,mensaje', [
        ('fecha_limite', 'Formato de fecha límite inválido.'),
        ('fecha_cumplimiento', 'Formato de fecha de cumplimiento inválido.'),
    ])
    def test_formato_de_fecha_invalido(self, proyecto, campo, mensaje):
        with pytest.raises(ErrorProyectoInvalido) as exc:
            actualizar_proyecto(proyecto, _datos(**{campo: '2030/12/31'}), _categorias(proyecto))
        assert str(exc.value) == mensaje

    def test_fecha_cumplimiento_ausente_se_conserva_y_vacia_se_borra(self, proyecto):
        futura = timezone.localdate() + timedelta(days=9)
        proyecto.fecha_cumplimiento = futura
        proyecto.save()
        actualizar_proyecto(proyecto, _datos(), _categorias(proyecto))
        proyecto.refresh_from_db()
        assert proyecto.fecha_cumplimiento == futura
        actualizar_proyecto(proyecto, _datos(fecha_cumplimiento=''), _categorias(proyecto))
        proyecto.refresh_from_db()
        assert proyecto.fecha_cumplimiento is None

    def test_tipo_solucion_invalido(self, proyecto):
        with pytest.raises(ErrorProyectoInvalido, match='tipo de solución seleccionado no es válido'):
            actualizar_proyecto(proyecto, _datos(tipo_solucion='nada'), _categorias(proyecto))

    def test_categoria_dinamica_sincroniza_tipo_solucion(self, proyecto):
        cat = CategoriaSolucion.objects.create(nombre='Dinamica', slug='dinamica', activo=True)
        actualizar_proyecto(proyecto, _datos(tipo_solucion='dinamica'), _categorias(proyecto))
        proyecto.refresh_from_db()
        assert proyecto.categoria_id == cat.id and proyecto.tipo_solucion == 'dinamica'

    def test_presencial_sin_ciudad_deja_pasar_el_validation_error_del_modelo(self, proyecto):
        with pytest.raises(ValidationError):
            actualizar_proyecto(
                proyecto, _datos(modalidad='presencial', ciudad=''), _categorias(proyecto),
            )
        proyecto.refresh_from_db()
        assert proyecto.titulo == 'Original'

    def test_modalidad_invalida_cae_a_remoto(self, proyecto):
        actualizar_proyecto(proyecto, _datos(modalidad='x', ciudad='Cali'), _categorias(proyecto))
        proyecto.refresh_from_db()
        assert (proyecto.modalidad, proyecto.ciudad) == ('remoto', '')
