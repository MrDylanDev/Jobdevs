"""Contrato del contexto de dashboard_desarrollador (golden normalizado por etiqueta)."""

import datetime
import json

import pytest
from django.urls import reverse

from contrataciones.models import Contratacion, ContratoDigital, SolicitudCancelacion
from favoritos.models import Favorito
from mensajes.models import Mensaje
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Equipo, Proyecto, Valoracion
from usuarios.tests.contexto_dashboard import (
    Etiquetas,
    capturar_contexto,
    comparar_con_golden,
    normalizar,
)
from usuarios.utils import get_admin_id

FUTURO = datetime.date(2099, 1, 1)


def _escenario(empresa, dev, etiquetas):
    from usuarios.models import Usuario

    etiquetas.poner(empresa, 'empresa')
    etiquetas.poner(dev, 'dev')
    etiquetas.poner(Usuario.objects.get(pk=get_admin_id()), 'admin')

    def proy(etiqueta, estado, **extra):
        p = Proyecto.objects.create(
            empresa=empresa, titulo=etiqueta, descripcion='D', tipo_solucion='sitio_web',
            estado=estado, vacantes=3, **extra,
        )
        return etiquetas.poner(p, etiqueta)

    activo = proy('P activo', 'en_desarrollo', fecha_limite=FUTURO)
    contrato_activo = Contratacion.objects.create(
        proyecto=activo, empresa=empresa, desarrollador=dev, estado='activa')
    equipo = Equipo.objects.create(proyecto=activo, nombre='Equipo A')
    equipo.miembros.add(dev)
    Entregable.objects.create(proyecto=activo, titulo='Hito 1', estado='completado')
    Entregable.objects.create(proyecto=activo, titulo='Hito 2', estado='pendiente')
    SolicitudCancelacion.objects.create(
        contratacion=contrato_activo, solicitante=dev, causal='acuerdo_mutuo',
        motivo='Motivo', estado='pendiente_acuerdo')

    finalizado = proy('P finalizado', 'finalizado')
    Contratacion.objects.create(
        proyecto=finalizado, empresa=empresa, desarrollador=dev, estado='finalizada')
    Valoracion.objects.create(
        proyecto=finalizado, empresa=empresa, desarrollador=dev,
        rol_evaluador='empresa', puntuacion=4, comentario='Buen trabajo en el proyecto')

    Postulacion.objects.create(proyecto=proy('P pendiente', 'publicado'), desarrollador=dev, estado='pendiente')
    negociacion = Postulacion.objects.create(
        proyecto=proy('P negociacion', 'publicado'), desarrollador=dev, estado='en_negociacion')
    ContratoDigital.objects.create(postulacion=negociacion)
    Postulacion.objects.create(proyecto=proy('P rechazado', 'publicado'), desarrollador=dev, estado='rechazada')
    Favorito.objects.create(desarrollador=dev, proyecto=proy('P favorito', 'publicado'))
    proy('P explorar', 'publicado', fecha_limite=FUTURO)
    Mensaje.objects.create(remitente=empresa, receptor=dev, contenido='Hola', leido=False)


@pytest.fixture
def contexto_dev(monkeypatch, empresa_user, desarrollador_user, dev_client):
    etiquetas = Etiquetas()
    _escenario(empresa_user, desarrollador_user, etiquetas)
    capturado = capturar_contexto(monkeypatch, 'usuarios.views.dev_dashboard')
    respuesta = dev_client.get(reverse('dashboard_desarrollador'))
    assert respuesta.status_code == 200
    return capturado, etiquetas


def test_contexto_del_dashboard_desarrollador_coincide_con_el_golden(contexto_dev):
    capturado, etiquetas = contexto_dev
    contexto = dict(capturado)
    # La vista no ordena `mis_postulaciones`; se fija el orden por pk para comparar.
    contexto['mis_postulaciones'] = sorted(contexto['mis_postulaciones'], key=lambda p: p.pk)
    normalizado = normalizar(contexto, etiquetas)
    # La serie depende de la fecha actual: se fija solo su forma.
    normalizado['serie_actividad_json'] = {'puntos': len(json.loads(capturado['serie_actividad_json']))}
    comparar_con_golden('dashboard_desarrollador_contexto', normalizado)


def test_contexto_del_dashboard_desarrollador_expone_las_claves_esperadas(contexto_dev):
    capturado, _ = contexto_dev
    assert capturado['__plantilla__'] == 'desarrollador/Desarrollador.html'
    assert len(capturado) >= 60
