"""Pruebas del servicio de edición de términos del contrato digital."""

from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from contrataciones.models import ContratoDigital
from contrataciones.services import (
    MENSAJE_CONTRATO_NO_EDITABLE,
    ErrorTerminosContrato,
    actualizar_terminos_contrato,
    contrato_es_editable,
    expirar_si_vencido,
    validar_terminos_contrato,
)
from logs.models import LogAuditoria
from postulaciones.models import Postulacion
from proyectos.models import Proyecto

User = get_user_model()

TERMINOS_VALIDOS = {
    'monto': '1500,50',
    'moneda': 'USD',
    'forma_pago': 'mensual',
    'medio_pago': 'efectivo',
    'comentarios_adicionales': '  Entrega mensual  ',
}


@pytest.fixture
def empresa(db):
    return User.objects.create_user(
        username='ts_emp', email='ts_emp@test.jobdevs', nombre='TS Emp',
        rol='empresa', estado='activo', password='TestPass123!',
    )


@pytest.fixture
def postulacion(empresa):
    dev = User.objects.create_user(
        username='ts_dev', email='ts_dev@test.jobdevs', nombre='TS Dev',
        rol='desarrollador', estado='activo', password='TestPass123!',
    )
    proyecto = Proyecto.objects.create(
        empresa=empresa, titulo='Proy Terminos', descripcion='D',
        tipo_solucion='sitio_web', estado='publicado',
    )
    return Postulacion.objects.create(
        proyecto=proyecto, desarrollador=dev, estado='en_negociacion',
    )


@pytest.fixture
def contrato(postulacion):
    return ContratoDigital.objects.create(postulacion=postulacion)


class TestContratoEsEditable:
    def test_borrador_sin_firmas_en_negociacion_es_editable(self, contrato):
        assert contrato_es_editable(contrato) is True

    @pytest.mark.parametrize('campo', ['firmado_empresa', 'firmado_desarrollador'])
    def test_una_firma_bloquea_la_edicion(self, contrato, campo):
        setattr(contrato, campo, True)
        assert contrato_es_editable(contrato) is False

    def test_estado_expirado_no_es_editable(self, contrato):
        contrato.estado = 'expirado'
        assert contrato_es_editable(contrato) is False

    def test_postulacion_fuera_de_negociacion_no_es_editable(self, contrato):
        contrato.postulacion.estado = 'rechazada'
        assert contrato_es_editable(contrato) is False


class TestValidarTerminosContrato:
    def test_normaliza_monto_con_coma_y_recorta_comentarios(self):
        terminos = validar_terminos_contrato(TERMINOS_VALIDOS)
        assert terminos == {
            'monto': Decimal('1500.50'),
            'moneda': 'USD',
            'forma_pago': 'mensual',
            'medio_pago': 'efectivo',
            'comentarios_adicionales': 'Entrega mensual',
        }

    @pytest.mark.parametrize('monto', ['abc', '', '-1', '10000000000', 'NaN', 'Infinity'])
    def test_monto_invalido_se_rechaza(self, monto):
        with pytest.raises(ErrorTerminosContrato) as exc:
            validar_terminos_contrato({**TERMINOS_VALIDOS, 'monto': monto})
        assert exc.value.status == 400
        assert exc.value.errores == ["El monto debe ser un número válido mayor o igual a cero."]

    def test_acumula_todos_los_errores_en_orden(self):
        with pytest.raises(ErrorTerminosContrato) as exc:
            validar_terminos_contrato(
                {'monto': 'x', 'moneda': 'EUR', 'forma_pago': 'z', 'medio_pago': 'q'}
            )
        assert len(exc.value.errores) == 4
        assert exc.value.errores[1:] == [
            "Moneda no válida.", "Forma de pago no válida.", "Medio de pago no válido.",
        ]
        assert exc.value.mensaje == ' '.join(exc.value.errores)

    def test_medio_pago_vacio_usa_el_actual_y_luego_transferencia(self):
        sin_medio = {**TERMINOS_VALIDOS, 'medio_pago': '  '}
        assert validar_terminos_contrato(sin_medio, medio_pago_actual='consignacion')[
            'medio_pago'] == 'consignacion'
        assert validar_terminos_contrato(sin_medio)['medio_pago'] == 'transferencia'


class TestExpirarSiVencido:
    def test_plazo_vencido_expira_y_recarga(self, contrato, postulacion):
        postulacion.fecha_limite_negociacion = timezone.now() - timezone.timedelta(minutes=1)
        postulacion.save(update_fields=['fecha_limite_negociacion'])
        contrato = ContratoDigital.objects.select_related('postulacion').get(pk=contrato.pk)

        assert expirar_si_vencido(contrato) is True
        assert contrato.estado == 'expirado'
        assert contrato.postulacion.estado == 'rechazada'

    def test_plazo_vigente_no_hace_nada(self, contrato, postulacion):
        postulacion.fecha_limite_negociacion = timezone.now() + timezone.timedelta(hours=1)
        postulacion.save(update_fields=['fecha_limite_negociacion'])
        contrato = ContratoDigital.objects.select_related('postulacion').get(pk=contrato.pk)

        assert expirar_si_vencido(contrato) is False
        assert contrato.estado == 'borrador'

    def test_sin_fecha_limite_no_expira(self, contrato):
        assert expirar_si_vencido(contrato) is False


class TestActualizarTerminosContrato:
    def test_persiste_y_audita(self, contrato, empresa):
        terminos = validar_terminos_contrato(TERMINOS_VALIDOS)
        actualizado = actualizar_terminos_contrato(contrato.id, empresa, terminos)

        contrato.refresh_from_db()
        assert actualizado.pk == contrato.pk
        assert contrato.monto == Decimal('1500.50')
        assert (contrato.moneda, contrato.forma_pago, contrato.medio_pago) == (
            'USD', 'mensual', 'efectivo')
        assert contrato.comentarios_adicionales == 'Entrega mensual'
        assert LogAuditoria.objects.filter(
            tabla_afectada='contratos_digitales', registro_id=contrato.id,
            usuario=empresa,
        ).count() == 1

    def test_firma_concurrente_se_rechaza_con_409_sin_modificar(self, contrato, empresa):
        terminos = validar_terminos_contrato(TERMINOS_VALIDOS)
        # El contrato fue firmado por la otra parte después de que la vista lo leyó.
        ContratoDigital.objects.filter(pk=contrato.pk).update(
            firmado_desarrollador=True, estado='pendiente_firma',
        )
        with pytest.raises(ErrorTerminosContrato) as exc:
            actualizar_terminos_contrato(contrato.id, empresa, terminos)

        assert exc.value.status == 409
        assert exc.value.mensaje == MENSAJE_CONTRATO_NO_EDITABLE
        contrato.refresh_from_db()
        assert contrato.monto == 0
        assert not LogAuditoria.objects.filter(
            tabla_afectada='contratos_digitales', registro_id=contrato.id).exists()

    def test_plazo_vencido_dentro_del_lock_expira_y_rechaza(self, contrato, postulacion, empresa):
        terminos = validar_terminos_contrato(TERMINOS_VALIDOS)
        postulacion.fecha_limite_negociacion = timezone.now() - timezone.timedelta(minutes=1)
        postulacion.save(update_fields=['fecha_limite_negociacion'])

        with pytest.raises(ErrorTerminosContrato) as exc:
            actualizar_terminos_contrato(contrato.id, empresa, terminos)

        assert exc.value.status == 409
        contrato.refresh_from_db()
        postulacion.refresh_from_db()
        assert contrato.estado == 'expirado' and contrato.monto == 0
        assert postulacion.estado == 'rechazada'
