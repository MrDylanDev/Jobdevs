"""Contrato del contexto de dashboard_empresa (golden normalizado por etiqueta)."""

import datetime

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from avances.models import Avance
from contrataciones.models import Contratacion, ContratoDigital
from mensajes.models import Mensaje
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto, Valoracion
from usuarios.tests.contexto_dashboard import (
    Etiquetas,
    capturar_contexto,
    comparar_con_golden,
    normalizar,
)
from usuarios.utils import get_admin_id

User = get_user_model()
FUTURO = datetime.date(2099, 1, 1)
PASADO = datetime.date(2020, 1, 1)
VISTA = 'usuarios.views.empresa_dashboard'


def _escenario(empresa, dev, etiquetas):
    dev2 = User.objects.create_user(
        username='emp_dev2', email='emp_dev2@test.jobdevs', nombre='Dev Dos',
        rol='desarrollador', estado='activo', password='TestPass123!',
    )
    etiquetas.poner(empresa, 'empresa')
    etiquetas.poner(dev, 'dev')
    etiquetas.poner(dev2, 'dev2')
    etiquetas.poner(User.objects.get(pk=get_admin_id()), 'admin')

    def proy(etiqueta, estado, **extra):
        return etiquetas.poner(Proyecto.objects.create(
            empresa=empresa, titulo=etiqueta, descripcion='D', tipo_solucion='sitio_web',
            estado=estado, vacantes=extra.pop('vacantes', 3), **extra,
        ), etiqueta)

    desarrollo = proy('P desarrollo', 'en_desarrollo', fecha_cumplimiento=FUTURO)
    contratacion = Contratacion.objects.create(
        proyecto=desarrollo, empresa=empresa, desarrollador=dev, estado='activa')
    Entregable.objects.create(proyecto=desarrollo, titulo='Hito 1', estado='completado')
    hito2 = Entregable.objects.create(proyecto=desarrollo, titulo='Hito 2', estado='pendiente')
    Avance.objects.create(
        proyecto=desarrollo, desarrollador=dev, entregable=hito2,
        descripcion='Avance pendiente', estado='pendiente')
    aceptada = Postulacion.objects.create(proyecto=desarrollo, desarrollador=dev, estado='aceptada')
    ContratoDigital.objects.create(
        postulacion=aceptada, contratacion=contratacion, estado='firmado',
        firmado_empresa=True, firmado_desarrollador=True, monto=2000)
    Postulacion.objects.create(proyecto=desarrollo, desarrollador=dev2, estado='en_negociacion')

    publicado = proy('P publicado', 'publicado', fecha_limite=FUTURO)
    pendiente = Postulacion.objects.create(proyecto=publicado, desarrollador=dev2, estado='pendiente')
    ContratoDigital.objects.create(postulacion=pendiente, monto=500)

    proy('P cierra pronto', 'publicado', fecha_limite=timezone.localdate() + datetime.timedelta(days=1))
    reabrible = proy('P reabrible', 'publicado', fecha_limite=PASADO, vacantes=5)
    Contratacion.objects.create(
        proyecto=reabrible, empresa=empresa, desarrollador=dev2, estado='cancelada')

    finalizado = proy('P finalizado', 'finalizado')
    Contratacion.objects.create(
        proyecto=finalizado, empresa=empresa, desarrollador=dev, estado='finalizada')
    Valoracion.objects.create(
        proyecto=finalizado, empresa=empresa, desarrollador=dev,
        rol_evaluador='desarrollador', puntuacion=5, comentario='Excelente empresa para trabajar')
    proy('P rechazado', 'rechazado')
    proy('P inactivo', 'inactivo')
    proy('P disputa', 'en_disputa')
    Mensaje.objects.create(remitente=dev, receptor=empresa, contenido='Hola', leido=False)


@pytest.fixture
def contexto_empresa(monkeypatch, empresa_user, desarrollador_user, auth_client):
    etiquetas = Etiquetas()
    _escenario(empresa_user, desarrollador_user, etiquetas)
    capturado = capturar_contexto(monkeypatch, VISTA)
    # Series dependientes de la fecha actual: su construcción vive fuera de este refactor.
    monkeypatch.setattr(f'{VISTA}.build_ledger_analytics', lambda *a, **k: {'ledger_stub': True})
    monkeypatch.setattr(f'{VISTA}._build_inicio_activity_series', lambda *a, **k: {'serie_stub': True})
    return capturado, etiquetas, auth_client


def test_contexto_del_dashboard_empresa_coincide_con_el_golden(contexto_empresa):
    capturado, etiquetas, cliente = contexto_empresa
    assert cliente.get(reverse('dashboard_empresa')).status_code == 200
    comparar_con_golden('dashboard_empresa_contexto', normalizar(dict(capturado), etiquetas))


def test_filtro_de_historial_por_estado(contexto_empresa):
    capturado, etiquetas, cliente = contexto_empresa
    cliente.get(reverse('dashboard_empresa') + '?historial_estado=rechazado')
    assert capturado['historial_estado_actual'] == 'rechazado'
    assert [p.titulo for p in capturado['historial_inactivos']] == ['P rechazado']
    capturado.clear()
    cliente.get(reverse('dashboard_empresa') + '?historial_estado=inventado')
    assert capturado['historial_estado_actual'] == ''
    assert len(capturado['historial_inactivos']) == 4
