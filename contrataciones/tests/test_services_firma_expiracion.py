"""La firma fuera de plazo debe dejar persistida la expiración de la negociación."""

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from contrataciones.models import ContratoDigital
from contrataciones.services import ErrorFirmaContrato, firmar_contrato_digital_service
from postulaciones.models import Postulacion
from proyectos.models import Proyecto

User = get_user_model()


@pytest.fixture
def escenario(db):
    empresa = User.objects.create_user(
        username='fx_emp', email='fx_emp@test.jobdevs', nombre='FX Emp',
        rol='empresa', estado='activo', password='TestPass123!')
    dev = User.objects.create_user(
        username='fx_dev', email='fx_dev@test.jobdevs', nombre='FX Dev',
        rol='desarrollador', estado='activo', password='TestPass123!')
    proyecto = Proyecto.objects.create(
        empresa=empresa, titulo='Proy Firma', descripcion='D', tipo_solucion='sitio_web',
        estado='publicado')
    postulacion = Postulacion.objects.create(
        proyecto=proyecto, desarrollador=dev, estado='en_negociacion',
        fecha_limite_negociacion=timezone.now() - timezone.timedelta(minutes=1))
    contrato = ContratoDigital.objects.create(postulacion=postulacion)
    return empresa, postulacion, contrato


def test_firma_fuera_de_plazo_rechaza_y_persiste_la_expiracion(escenario):
    empresa, postulacion, contrato = escenario

    with pytest.raises(ErrorFirmaContrato) as exc:
        firmar_contrato_digital_service(
            contrato.id, empresa, 'empresa', activar_cb=lambda *a: None)

    assert exc.value.status == 409
    assert "expirado" in exc.value.mensaje
    contrato.refresh_from_db()
    postulacion.refresh_from_db()
    assert postulacion.estado == 'rechazada'
    assert contrato.estado == 'expirado'
    assert not contrato.firmado_empresa
