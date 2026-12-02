"""Pruebas de los servicios de publicación de proyectos y creación de hitos."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from contrataciones.models import Contratacion
from proyectos.models import Entregable, Equipo, HistorialEstadoProyecto, Proyecto
from proyectos.services import (
    ErrorHitoProyecto,
    ErrorProyectoInvalido,
    publicar_proyecto,
    registrar_hito_proyecto,
)


def _datos(**override):
    base = {
        'titulo': 'Publicado', 'descripcion': 'D', 'tipo_solucion': 'sitio_web',
        'vacantes': '2', 'fecha_cumplimiento': timezone.localdate().isoformat(),
    }
    base.update(override)
    return base


class TestPublicarProyecto:
    def test_publica_registra_historial_y_acepta_fechas_de_hoy(self, empresa_user):
        hoy = timezone.localdate().isoformat()
        proyecto = publicar_proyecto(empresa_user, _datos(fecha_limite=hoy))
        proyecto.refresh_from_db()
        assert proyecto.estado == 'publicado' and proyecto.empresa_id == empresa_user.id
        assert HistorialEstadoProyecto.objects.filter(
            proyecto=proyecto, estado_anterior__isnull=True, estado_nuevo='publicado',
        ).count() == 1

    def test_calificaciones_pendientes_bloquean_la_publicacion(self, empresa_user, monkeypatch):
        monkeypatch.setattr('proyectos.services.contar_calificaciones_pendientes_empresa', lambda _id: 2)
        with pytest.raises(ErrorProyectoInvalido) as exc:
            publicar_proyecto(empresa_user, _datos())
        assert str(exc.value) == (
            "Debes calificar a los desarrolladores pendientes (2) de tus proyectos "
            "finalizados antes de publicar un nuevo proyecto."
        )
        assert not Proyecto.objects.filter(titulo='Publicado').exists()

    @pytest.mark.parametrize('vacantes', ['0', '-3', 'x', ''])
    def test_vacantes_invalidas(self, empresa_user, vacantes):
        with pytest.raises(ErrorProyectoInvalido, match='mayor o igual a 1'):
            publicar_proyecto(empresa_user, _datos(vacantes=vacantes))

    def test_vacantes_ausente_equivale_a_una(self, empresa_user):
        datos = _datos()
        del datos['vacantes']
        assert publicar_proyecto(empresa_user, datos).vacantes == 1

    def test_fecha_cumplimiento_solo_espacios_es_obligatoria(self, empresa_user):
        with pytest.raises(ErrorProyectoInvalido, match='obligatoria'):
            publicar_proyecto(empresa_user, _datos(fecha_cumplimiento='   '))

    def test_fecha_cumplimiento_se_recorta(self, empresa_user):
        manana = (timezone.localdate() + timedelta(days=1)).isoformat()
        proyecto = publicar_proyecto(empresa_user, _datos(fecha_cumplimiento=f' {manana} '))
        assert proyecto.fecha_cumplimiento.isoformat() == manana

    def test_orden_de_validacion_tipo_antes_que_fechas(self, empresa_user):
        with pytest.raises(ErrorProyectoInvalido, match='tipo de solución'):
            publicar_proyecto(empresa_user, _datos(tipo_solucion='x', fecha_cumplimiento=''))

    def test_validation_error_del_modelo_se_propaga_sin_persistir(self, empresa_user):
        with pytest.raises(ValidationError):
            publicar_proyecto(empresa_user, _datos(modalidad='hibrido', ciudad=''))
        assert not Proyecto.objects.filter(titulo='Publicado').exists()


@pytest.fixture
def proyecto(empresa_user):
    return Proyecto.objects.create(
        empresa=empresa_user, titulo='P', descripcion='D',
        tipo_solucion='sitio_web', estado='en_desarrollo',
    )


@pytest.fixture
def dev(django_user_model, proyecto, empresa_user):
    usuario = django_user_model.objects.create_user(
        username='sh_dev', email='sh_dev@test.jobdevs', nombre='Dev',
        rol='desarrollador', estado='activo', password='TestPass123!',
    )
    Contratacion.objects.create(
        proyecto=proyecto, desarrollador=usuario, empresa=empresa_user, estado='activa',
    )
    return usuario


def _crear(proyecto, empresa, **override):
    datos = {
        'titulo': 'Hito', 'descripcion': 'd', 'equipo_id': None, 'desarrollador_id': None,
    }
    datos.update(override)
    return registrar_hito_proyecto(proyecto.id, empresa, **datos)


class TestRegistrarHitoProyecto:
    def test_crea_hito_bajo_lock_y_devuelve_proyecto_y_hito(self, proyecto, empresa_user, dev):
        with patch.object(
            Proyecto.objects, 'select_for_update', wraps=Proyecto.objects.select_for_update,
        ) as spy:
            leido, hito = _crear(proyecto, empresa_user, desarrollador_id=str(dev.id))
        assert spy.called
        assert leido.pk == proyecto.pk
        assert hito.pk and hito.desarrollador_id == dev.id and hito.titulo == 'Hito'

    @pytest.mark.parametrize('estado', ['finalizado', 'en_disputa', 'retirado'])
    def test_estado_no_operativo(self, proyecto, empresa_user, estado):
        Proyecto.objects.filter(pk=proyecto.pk).update(estado=estado)
        with pytest.raises(ErrorHitoProyecto) as exc:
            _crear(proyecto, empresa_user)
        assert exc.value.codigo == 'estado'
        assert exc.value.proyecto.estado == estado
        assert str(exc.value).startswith('No se pueden agregar hitos a un proyecto ')
        assert not Entregable.objects.filter(proyecto=proyecto).exists()

    @pytest.mark.parametrize('titulo', [None, ''])
    def test_titulo_obligatorio(self, proyecto, empresa_user, titulo):
        with pytest.raises(ErrorHitoProyecto) as exc:
            _crear(proyecto, empresa_user, titulo=titulo)
        assert exc.value.codigo == 'titulo_obligatorio'
        assert str(exc.value) == 'El nombre del hito es obligatorio.'

    def test_estado_se_valida_antes_que_el_titulo(self, proyecto, empresa_user):
        Proyecto.objects.filter(pk=proyecto.pk).update(estado='finalizado')
        with pytest.raises(ErrorHitoProyecto) as exc:
            _crear(proyecto, empresa_user, titulo='')
        assert exc.value.codigo == 'estado'

    def test_equipo_ajeno(self, proyecto, empresa_user):
        otro = Proyecto.objects.create(
            empresa=empresa_user, titulo='O', descripcion='D',
            tipo_solucion='sitio_web', estado='en_desarrollo',
        )
        ajeno = Equipo.objects.create(proyecto=otro, nombre='A')
        with pytest.raises(ErrorHitoProyecto) as exc:
            _crear(proyecto, empresa_user, equipo_id=str(ajeno.id))
        assert exc.value.codigo == 'equipo'

    def test_desarrollador_sin_contratacion_activa(self, proyecto, empresa_user, django_user_model):
        otro = django_user_model.objects.create_user(
            username='sh_otro', email='sh_otro@test.jobdevs', nombre='O',
            rol='desarrollador', estado='activo', password='TestPass123!',
        )
        with pytest.raises(ErrorHitoProyecto) as exc:
            _crear(proyecto, empresa_user, desarrollador_id=str(otro.id))
        assert exc.value.codigo == 'desarrollador'
        assert not Entregable.objects.filter(proyecto=proyecto).exists()

    def test_proyecto_de_otra_empresa_no_se_encuentra(self, proyecto, django_user_model):
        otra = django_user_model.objects.create_user(
            username='sh_otra', email='sh_otra@test.jobdevs', nombre='Otra',
            rol='empresa', estado='activo', password='TestPass123!',
        )
        with pytest.raises(Proyecto.DoesNotExist):
            _crear(proyecto, otra)
