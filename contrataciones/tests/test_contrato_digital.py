import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone

from contrataciones.models import ContratoDigital
from postulaciones.models import Postulacion
from proyectos.models import Proyecto

User = get_user_model()


@pytest.fixture
def postulacion(db):
    empresa = User.objects.create_user(
        username='cd_emp', email='cd_emp@test.jobdevs', nombre='CD Emp',
        rol='empresa', estado='activo', password='TestPass123!',
    )
    dev = User.objects.create_user(
        username='cd_dev', email='cd_dev@test.jobdevs', nombre='CD Dev',
        rol='desarrollador', estado='activo', password='TestPass123!',
    )
    proyecto = Proyecto.objects.create(
        empresa=empresa, titulo='Proy Contrato', descripcion='D',
        tipo_solucion='sitio_web', estado='publicado',
    )
    return Postulacion.objects.create(
        proyecto=proyecto, desarrollador=dev, estado='en_negociacion',
    )


def test_activacion_rechaza_empresa_ajena_al_proyecto(postulacion):
    from django.core.exceptions import ValidationError

    from contrataciones.models import Contratacion
    from contrataciones.views import activar_contratacion_formal

    empresa_ajena = User.objects.create_user(
        username='empresa_ajena_activacion', email='ajena_activacion@example.test',
        rol='empresa', password='TestPass123!',
    )
    contrato = ContratoDigital.objects.create(
        postulacion=postulacion, firmado_empresa=True, firmado_desarrollador=True,
    )
    with pytest.raises(ValidationError), transaction.atomic():
        activar_contratacion_formal(contrato, empresa_ajena)
    postulacion.refresh_from_db()
    assert postulacion.estado == 'en_negociacion'
    assert not Contratacion.objects.filter(proyecto=postulacion.proyecto).exists()


class TestContratoDigitalModel:

    def test_defaults(self, postulacion):
        c = ContratoDigital.objects.create(postulacion=postulacion)
        assert c.estado == 'borrador'
        assert c.moneda == 'COP'
        assert c.forma_pago == 'por_hito'
        assert c.monto == 0
        assert c.comentarios_adicionales == ''
        assert c.clausulas.startswith('1. OBJETO:')
        assert 'CONFIDENCIALIDAD' in c.clausulas
        assert 'no procesa pagos' in c.disclaimer
        assert c.firmado_empresa is False
        assert c.firmado_desarrollador is False
        assert c.hash_contrato is None
        assert c.contratacion is None
        assert c.fecha_creacion is not None
        assert ContratoDigital._meta.db_table == 'contratos_digitales'

    def test_calcular_hash_consistente_sha256(self, postulacion):
        c = ContratoDigital.objects.create(postulacion=postulacion, monto='1500000.00')
        h1 = c.calcular_hash()
        h2 = c.calcular_hash()
        assert h1 == h2
        assert len(h1) == 64
        assert int(h1, 16) >= 0

    def test_calcular_hash_cambia_con_datos_clave(self, postulacion):
        c = ContratoDigital.objects.create(postulacion=postulacion, monto='100.00')
        base = c.calcular_hash()

        c.monto = '200.00'
        assert c.calcular_hash() != base
        c.monto = '100.00'
        assert c.calcular_hash() == base

        c.moneda = 'USD'
        assert c.calcular_hash() != base
        c.moneda = 'COP'

        c.fecha_firma_empresa = timezone.now()
        assert c.calcular_hash() != base

    def test_monto_formateado_cop_entero_y_decimal(self, postulacion):
        """SCRUM-202: COP se formatea con puntos separadores de miles y sufijo COP."""
        c = ContratoDigital.objects.create(postulacion=postulacion, monto='2500000.00', moneda='COP')
        assert c.monto_formateado == "$ 2.500.000 COP"

        c.monto = '2500000.50'
        assert c.monto_formateado == "$ 2.500.000,50 COP"

        c.monto = '0.00'
        assert c.monto_formateado == "$ 0 COP"

    def test_monto_formateado_usd_con_decimales(self, postulacion):
        """SCRUM-202: USD se formatea con comas y 2 decimales fijos con sufijo USD."""
        c = ContratoDigital.objects.create(postulacion=postulacion, monto='1500.00', moneda='USD')
        assert c.monto_formateado == "$ 1,500.00 USD"

        c.monto = '1500.75'
        assert c.monto_formateado == "$ 1,500.75 USD"

        c.monto = '0.00'
        assert c.monto_formateado == "$ 0.00 USD"

    @pytest.mark.parametrize('empresa,dev,esperado', [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (True, True, True),
    ])
    def test_esta_firmado(self, postulacion, empresa, dev, esperado):
        c = ContratoDigital.objects.create(
            postulacion=postulacion,
            firmado_empresa=empresa, firmado_desarrollador=dev,
        )
        assert c.esta_firmado is esperado

    def test_un_contrato_por_postulacion(self, postulacion):
        ContratoDigital.objects.create(postulacion=postulacion)
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                ContratoDigital.objects.create(postulacion=postulacion)
        assert ContratoDigital.objects.filter(postulacion=postulacion).count() == 1
        assert postulacion.contrato_digital is not None


# Vistas: ver / editar / firmar contrato digital

from django.test import Client
from django.urls import reverse

from contrataciones.models import Contratacion
from logs.models import LogAuditoria
from notificaciones.models import Notificacion


def _login(username):
    c = Client()
    assert c.login(username=username, password='TestPass123!')
    return c


@pytest.fixture
def contrato(postulacion):
    return ContratoDigital.objects.create(postulacion=postulacion)


@pytest.fixture
def empresa_c(contrato):
    return _login('cd_emp')


@pytest.fixture
def dev_c(contrato):
    return _login('cd_dev')


@pytest.fixture
def tercero_c(db):
    User.objects.create_user(
        username='cd_ext', email='cd_ext@test.jobdevs', nombre='Externo',
        rol='desarrollador', estado='activo', password='TestPass123!',
    )
    return _login('cd_ext')


class TestVerContratoDigital:

    def test_empresa_ve_contrato_y_formulario_editable(self, empresa_c, contrato):
        res = empresa_c.get(reverse('ver_contrato_digital', args=[contrato.id]))
        assert res.status_code == 200
        assert res.context['puede_editar'] is True
        assert res.context['puede_firmar'] is True
        html = res.content.decode()
        assert 'name="monto"' in html
        assert 'no procesa pagos' in html  # disclaimer legal visible
        assert 'name="acepta_terminos"' in html

    def test_desarrollador_ve_contrato_sin_edicion(self, dev_c, contrato):
        res = dev_c.get(reverse('ver_contrato_digital', args=[contrato.id]))
        assert res.status_code == 200
        assert res.context['puede_editar'] is False
        html = res.content.decode()
        assert 'name="monto"' not in html
        assert contrato.monto_formateado in html

    def test_tercero_no_participante_recibe_403(self, tercero_c, contrato):
        url = reverse('ver_contrato_digital', args=[contrato.id])
        assert tercero_c.get(url).status_code == 403
        assert tercero_c.post(url, {'monto': '1'}).status_code == 403
        firmar = reverse('firmar_contrato_digital', args=[contrato.id])
        assert tercero_c.post(firmar, {'acepta_terminos': 'on'}).status_code == 403
        contrato.refresh_from_db()
        assert contrato.monto == 0 and not contrato.firmado_empresa

    def test_anonimo_redirige_a_login(self, client, contrato):
        res = client.get(reverse('ver_contrato_digital', args=[contrato.id]))
        assert res.status_code == 302

    def test_empresa_edita_terminos(self, empresa_c, contrato):
        res = empresa_c.post(reverse('ver_contrato_digital', args=[contrato.id]), {
            'monto': '2500000.50', 'moneda': 'USD', 'forma_pago': 'mensual',
            'medio_pago': 'efectivo',
            'comentarios_adicionales': 'Entrega en 2 meses',
        })
        assert res.status_code == 302
        contrato.refresh_from_db()
        assert str(contrato.monto) == '2500000.50'
        assert contrato.moneda == 'USD'
        assert contrato.forma_pago == 'mensual'
        assert contrato.medio_pago == 'efectivo'
        assert contrato.comentarios_adicionales == 'Entrega en 2 meses'
        assert LogAuditoria.objects.filter(
            tabla_afectada='contratos_digitales', registro_id=contrato.id).exists()

    def test_empresa_edita_terminos_via_ajax_in_situ(self, empresa_c, contrato):
        url = reverse('ver_contrato_digital', args=[contrato.id])
        res = empresa_c.post(url, {
            'monto': '3200000.00', 'moneda': 'COP', 'forma_pago': 'unico_finalizar',
            'medio_pago': 'transferencia',
            'comentarios_adicionales': 'Pago contra entrega final probada',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        assert res.status_code == 200
        data = res.json()
        assert data['status'] == 'ok'
        assert data['contrato']['medio_pago'] == 'transferencia'
        assert data['contrato']['forma_pago'] == 'unico_finalizar'
        contrato.refresh_from_db()
        assert str(contrato.monto) == '3200000.00'
        assert contrato.medio_pago == 'transferencia'
        assert contrato.forma_pago == 'unico_finalizar'

    def test_empresa_edita_terminos_via_fetch_accept_json_in_situ(self, empresa_c, contrato):
        url = reverse('ver_contrato_digital', args=[contrato.id])
        res = empresa_c.post(url, {
            'monto': '1800000.00', 'moneda': 'USD', 'forma_pago': 'por_hito',
            'medio_pago': 'consignacion',
            'comentarios_adicionales': 'Hitos semanales',
        }, HTTP_ACCEPT='application/json')
        assert res.status_code == 200
        data = res.json()
        assert data['status'] == 'ok'
        assert data['contrato']['medio_pago'] == 'consignacion'
        contrato.refresh_from_db()
        assert str(contrato.monto) == '1800000.00'
        assert contrato.medio_pago == 'consignacion'

    def test_desarrollador_no_puede_editar_terminos(self, dev_c, contrato):
        res = dev_c.post(reverse('ver_contrato_digital', args=[contrato.id]), {
            'monto': '999', 'moneda': 'COP', 'forma_pago': 'mensual',
        })
        assert res.status_code == 403
        contrato.refresh_from_db()
        assert contrato.monto == 0

    @pytest.mark.parametrize('payload', [
        {'monto': 'abc', 'moneda': 'COP', 'forma_pago': 'mensual'},
        {'monto': '-5', 'moneda': 'COP', 'forma_pago': 'mensual'},
        {'monto': '10', 'moneda': 'EUR', 'forma_pago': 'mensual'},
        {'monto': '10', 'moneda': 'COP', 'forma_pago': 'inventada'},
    ])
    def test_edicion_invalida_no_modifica(self, empresa_c, contrato, payload):
        res = empresa_c.post(reverse('ver_contrato_digital', args=[contrato.id]), payload)
        assert res.status_code == 302
        contrato.refresh_from_db()
        assert contrato.monto == 0 and contrato.moneda == 'COP' and contrato.forma_pago == 'por_hito'

    def test_no_se_edita_tras_una_firma(self, empresa_c, dev_c, contrato):
        dev_c.post(reverse('firmar_contrato_digital', args=[contrato.id]), {'acepta_terminos': 'on'})
        empresa_c.post(reverse('ver_contrato_digital', args=[contrato.id]), {
            'monto': '777', 'moneda': 'COP', 'forma_pago': 'mensual',
        })
        contrato.refresh_from_db()
        assert contrato.monto == 0


class TestEdicionTerminosCaracterizacion:
    """Fija el comportamiento de la edición de términos antes de moverla a un servicio."""

    @staticmethod
    def _payload(**override):
        base = {
            'monto': '10', 'moneda': 'COP', 'forma_pago': 'mensual',
            'medio_pago': 'transferencia', 'comentarios_adicionales': '',
        }
        base.update(override)
        return base

    def test_medio_pago_invalido_no_modifica(self, empresa_c, contrato):
        res = empresa_c.post(
            reverse('ver_contrato_digital', args=[contrato.id]),
            self._payload(medio_pago='trueque'),
        )
        assert res.status_code == 302
        contrato.refresh_from_db()
        assert contrato.monto == 0 and contrato.forma_pago == 'por_hito'

    def test_monto_en_el_limite_superior_se_rechaza(self, empresa_c, contrato):
        url = reverse('ver_contrato_digital', args=[contrato.id])
        res = empresa_c.post(
            url, self._payload(monto='10000000000'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert res.status_code == 400
        assert 'El monto debe ser un número válido' in res.json()['message']
        contrato.refresh_from_db()
        assert contrato.monto == 0

    def test_monto_justo_bajo_el_limite_se_acepta_con_coma_decimal(self, empresa_c, contrato):
        url = reverse('ver_contrato_digital', args=[contrato.id])
        res = empresa_c.post(
            url, self._payload(monto='9999999999,99'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert res.status_code == 200
        contrato.refresh_from_db()
        assert str(contrato.monto) == '9999999999.99'

    def test_errores_de_validacion_xhr_se_acumulan_en_un_solo_mensaje(self, empresa_c, contrato):
        res = empresa_c.post(
            reverse('ver_contrato_digital', args=[contrato.id]),
            self._payload(monto='abc', moneda='EUR', forma_pago='x', medio_pago='y'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert res.status_code == 400
        mensaje = res.json()['message']
        for fragmento in ('monto', 'Moneda no válida', 'Forma de pago no válida', 'Medio de pago no válido'):
            assert fragmento in mensaje

    def test_edicion_con_firma_previa_xhr_responde_400_y_no_modifica(self, empresa_c, contrato):
        contrato.firmado_desarrollador = True
        contrato.estado = 'pendiente_firma'
        contrato.save()
        res = empresa_c.post(
            reverse('ver_contrato_digital', args=[contrato.id]),
            self._payload(monto='555'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert res.status_code == 400
        assert 'ya no puede editarse' in res.json()['message']
        contrato.refresh_from_db()
        assert contrato.monto == 0

    def test_edicion_exitosa_conserva_medio_pago_previo_si_no_se_envia(self, empresa_c, contrato):
        contrato.medio_pago = 'efectivo'
        contrato.save()
        payload = self._payload()
        del payload['medio_pago']
        res = empresa_c.post(
            reverse('ver_contrato_digital', args=[contrato.id]), payload,
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert res.status_code == 200
        contrato.refresh_from_db()
        assert contrato.medio_pago == 'efectivo'

    @pytest.mark.parametrize('metodo', ['get', 'post'])
    def test_negociacion_vencida_expira_contrato_y_bloquea_edicion(
        self, empresa_c, contrato, postulacion, metodo,
    ):
        postulacion.fecha_limite_negociacion = timezone.now() - timezone.timedelta(hours=1)
        postulacion.save(update_fields=['fecha_limite_negociacion'])
        url = reverse('ver_contrato_digital', args=[contrato.id])

        if metodo == 'get':
            res = empresa_c.get(url)
            assert res.status_code == 200
        else:
            res = empresa_c.post(
                url, self._payload(monto='777'), HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
            assert res.status_code == 400
            assert 'ya no puede editarse' in res.json()['message']

        contrato.refresh_from_db()
        postulacion.refresh_from_db()
        assert contrato.estado == 'expirado'
        assert postulacion.estado == 'rechazada'
        assert contrato.monto == 0

    def test_negociacion_vigente_no_expira_al_ver(self, empresa_c, contrato, postulacion):
        postulacion.fecha_limite_negociacion = timezone.now() + timezone.timedelta(hours=1)
        postulacion.save(update_fields=['fecha_limite_negociacion'])
        res = empresa_c.get(reverse('ver_contrato_digital', args=[contrato.id]))
        assert res.status_code == 200
        contrato.refresh_from_db()
        postulacion.refresh_from_db()
        assert contrato.estado == 'borrador'
        assert postulacion.estado == 'en_negociacion'


class TestFirmarContratoDigital:
    def test_contrato_legado_con_firma_conserva_hash_y_no_inventa_perfil(self, empresa_c, contrato):
        contrato.firmado_desarrollador = True
        contrato.fecha_firma_desarrollador = timezone.now()
        contrato.estado = 'pendiente_firma'
        contrato.hash_documento = contrato.calcular_hash_documento()
        contrato.save()
        hash_original = contrato.hash_documento

        assert contrato.obtener_perfil_profesional() is None
        assert contrato.calcular_hash_documento() == hash_original
        res = empresa_c.get(reverse('ver_contrato_digital', args=[contrato.id]))
        assert 'sin evidencia de perfil conservada' in res.content.decode()
        empresa_c.post(reverse('firmar_contrato_digital', args=[contrato.id]), {
            'acepta_terminos': 'on',
        })
        contrato.refresh_from_db()
        assert contrato.estado == 'firmado'
        assert contrato.perfil_profesional is None
        assert contrato.hash_documento == hash_original

    def test_no_se_firma_si_evidencia_congelada_fue_alterada(self, empresa_c, dev_c, contrato):
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        empresa_c.post(url, {'acepta_terminos': 'on'})
        contrato.refresh_from_db()
        contrato.perfil_profesional['habilidades'] = 'Contenido alterado'
        contrato.save(update_fields=['perfil_profesional'])

        res = dev_c.post(url, {'acepta_terminos': 'on'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        assert res.status_code == 409
        contrato.refresh_from_db()
        assert not contrato.firmado_desarrollador
        assert contrato.estado == 'pendiente_firma'
        assert not Contratacion.objects.filter(proyecto=contrato.postulacion.proyecto).exists()

    def test_perfil_con_campos_opcionales_vacios_no_impide_firma(self, empresa_c, contrato):
        empresa_c.post(reverse('firmar_contrato_digital', args=[contrato.id]), {
            'acepta_terminos': 'on',
        })
        contrato.refresh_from_db()
        assert contrato.firmado_empresa
        assert contrato.perfil_profesional['programa_formacion'] == ''
        assert contrato.perfil_profesional['habilidades'] == ''
        assert contrato.perfil_profesional['portafolio_url'] == ''

    def test_perfil_profesional_se_congela_en_primera_firma(self, empresa_c, dev_c, contrato):
        from usuarios.models import PerfilDesarrollador

        perfil, _ = PerfilDesarrollador.objects.get_or_create(
            usuario=contrato.postulacion.desarrollador)
        perfil.estado_verificacion = 'verificado'
        perfil.condicion_sena = 'egresado'
        perfil.programa_formacion = 'ADSO'
        perfil.ficha = '123'
        perfil.habilidades = 'Python, Django'
        perfil.portafolio_url = ''
        perfil.save()
        postulacion = contrato.postulacion
        postulacion.mensaje = 'CARTA DE PRESENTACIÓN:\nPuedo construir la solución.'
        postulacion.save(update_fields=['mensaje'])
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        vista = reverse('ver_contrato_digital', args=[contrato.id])

        previo = empresa_c.get(vista, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['contrato']
        assert previo['perfil_profesional']['habilidades'] == 'Python, Django'
        assert previo['perfil_profesional']['mensaje_postulacion'] == postulacion.mensaje
        assert contrato.perfil_profesional is None

        empresa_c.post(url, {'acepta_terminos': 'on'})
        contrato.refresh_from_db()
        evidencia = contrato.perfil_profesional.copy()
        assert evidencia == {
            'version': 1, 'nombre': 'CD Dev', 'condicion_sena': 'egresado',
            'estado_verificacion': 'verificado', 'programa_formacion': 'ADSO',
            'ficha': '123', 'habilidades': 'Python, Django', 'portafolio_url': '',
            'postulacion_id': postulacion.id,
            'mensaje_postulacion': postulacion.mensaje,
        }
        hash_documento = contrato.hash_documento
        assert hash_documento == contrato.calcular_hash_documento()

        perfil.habilidades = 'React (cambiado después)'
        perfil.save(update_fields=['habilidades'])
        postulacion.mensaje = 'Mensaje cambiado después'
        postulacion.save(update_fields=['mensaje'])
        congelado = dev_c.get(vista, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['contrato']
        assert congelado['perfil_profesional'] == evidencia
        assert 'Python, Django' in dev_c.get(vista).content.decode()

        dev_c.post(url, {'acepta_terminos': 'on'})
        contrato.refresh_from_db()
        assert contrato.estado == 'firmado'
        assert contrato.perfil_profesional == evidencia
        assert contrato.hash_documento == hash_documento == contrato.calcular_hash_documento()

    def test_activacion_directa_sin_firmas_no_crea_contratacion(self, contrato):
        from django.core.exceptions import ValidationError

        from contrataciones.views import activar_contratacion_formal

        with pytest.raises(ValidationError, match='firmas'):
            activar_contratacion_formal(contrato, contrato.postulacion.proyecto.empresa)

        assert not Contratacion.objects.filter(proyecto=contrato.postulacion.proyecto).exists()


    def test_requiere_post(self, empresa_c, contrato):
        res = empresa_c.get(reverse('firmar_contrato_digital', args=[contrato.id]))
        assert res.status_code == 405

    def test_firma_sin_aceptar_terminos_no_firma(self, empresa_c, contrato):
        res = empresa_c.post(reverse('firmar_contrato_digital', args=[contrato.id]))
        assert res.status_code == 302
        contrato.refresh_from_db()
        assert contrato.firmado_empresa is False
        assert contrato.hash_contrato is None

    def test_primera_firma_pendiente_firma_y_hash(self, empresa_c, contrato):
        res = empresa_c.post(
            reverse('firmar_contrato_digital', args=[contrato.id]), {'acepta_terminos': 'on'})
        assert res.status_code == 302
        contrato.refresh_from_db()
        assert contrato.firmado_empresa is True
        assert contrato.fecha_firma_empresa is not None
        assert contrato.firmado_desarrollador is False
        assert contrato.estado == 'pendiente_firma'
        assert contrato.hash_contrato == contrato.calcular_hash()
        assert len(contrato.hash_contrato) == 64
        # No se formaliza aún
        assert not Contratacion.objects.filter(proyecto=contrato.postulacion.proyecto).exists()
        contrato.postulacion.refresh_from_db()
        assert contrato.postulacion.estado == 'en_negociacion'
        # Se notifica a la otra parte
        assert Notificacion.objects.filter(
            usuario=contrato.postulacion.desarrollador, tipo='alerta').exists()

    def test_no_se_puede_firmar_dos_veces(self, empresa_c, contrato):
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        empresa_c.post(url, {'acepta_terminos': 'on'})
        contrato.refresh_from_db()
        fecha, h = contrato.fecha_firma_empresa, contrato.hash_contrato
        empresa_c.post(url, {'acepta_terminos': 'on'})
        contrato.refresh_from_db()
        assert contrato.fecha_firma_empresa == fecha
        assert contrato.hash_contrato == h

    def test_segunda_firma_activa_contratacion_formal(self, empresa_c, dev_c, contrato):
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        dev_c.post(url, {'acepta_terminos': 'on'})
        hash_parcial = ContratoDigital.objects.get(id=contrato.id).hash_contrato
        res = empresa_c.post(url, {'acepta_terminos': 'on'})
        assert res.status_code == 302

        contrato.refresh_from_db()
        postulacion = contrato.postulacion
        postulacion.refresh_from_db()
        proyecto = postulacion.proyecto
        proyecto.refresh_from_db()

        assert contrato.esta_firmado
        assert contrato.estado == 'firmado'
        assert contrato.hash_contrato == contrato.calcular_hash()
        assert contrato.hash_contrato != hash_parcial

        assert postulacion.estado == 'aceptada'
        assert proyecto.estado == 'en_desarrollo'

        contratacion = Contratacion.objects.get(
            proyecto=proyecto, desarrollador=postulacion.desarrollador)
        assert contratacion.estado == 'activa'
        assert contratacion.empresa == proyecto.empresa
        assert contrato.contratacion == contratacion

        assert proyecto.equipos.first().miembros.filter(id=postulacion.desarrollador_id).exists()
        assert Notificacion.objects.filter(usuario=proyecto.empresa, tipo='aprobacion').exists()
        assert Notificacion.objects.filter(usuario=postulacion.desarrollador, tipo='aprobacion').exists()
        assert LogAuditoria.objects.filter(
            tabla_afectada='contratos_digitales', registro_id=contrato.id,
            accion__contains='formalizada').exists()
        assert proyecto.historial_estados.filter(estado_nuevo='en_desarrollo').exists()

    def test_activacion_rechaza_pendientes_si_se_llena_cupo(self, empresa_c, dev_c, contrato):
        proyecto = contrato.postulacion.proyecto  # vacantes por defecto = 1
        otro = User.objects.create_user(
            username='cd_otro', email='cd_otro@test.jobdevs', nombre='Otro',
            rol='desarrollador', estado='activo', password='TestPass123!',
        )
        pendiente = Postulacion.objects.create(proyecto=proyecto, desarrollador=otro, estado='pendiente')
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        dev_c.post(url, {'acepta_terminos': 'on'})
        empresa_c.post(url, {'acepta_terminos': 'on'})
        pendiente.refresh_from_db()
        assert proyecto.vacantes == 1
        assert pendiente.estado == 'rechazada'
        assert Notificacion.objects.filter(
            usuario=otro,
            proyecto=proyecto,
            tipo='postulacion',
            mensaje__contains='rechazada',
        ).exists()

    def test_no_se_firma_contrato_ya_firmado(self, empresa_c, dev_c, contrato):
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        dev_c.post(url, {'acepta_terminos': 'on'})
        empresa_c.post(url, {'acepta_terminos': 'on'})
        empresa_c.post(url, {'acepta_terminos': 'on'})
        assert Contratacion.objects.filter(proyecto=contrato.postulacion.proyecto).count() == 1

    def test_segunda_firma_con_proyecto_titulo_largo_trunca_nombre_equipo(self, empresa_c, dev_c, contrato):
        """SCRUM-169: Prueba de frontera (94-100 chars): un título de 96 chars hace que 'Equipo ' exceda los 100 chars."""
        proyecto = contrato.postulacion.proyecto
        # 96 caracteres exactos: en el rango frontera 94-100
        proyecto.titulo = "Plataforma de Gestion de Proyectos Especiales para el SENA Regional Distrito Capital de Bogota"
        assert 94 <= len(proyecto.titulo) <= 100
        proyecto.save()

        url = reverse('firmar_contrato_digital', args=[contrato.id])
        dev_c.post(url, {'acepta_terminos': 'on'})
        res = empresa_c.post(url, {'acepta_terminos': 'on'})
        assert res.status_code == 302

        contrato.refresh_from_db()
        assert contrato.esta_firmado
        assert contrato.estado == 'firmado'
        equipo = proyecto.equipos.first()
        assert equipo is not None
        assert len(equipo.nombre) <= 100
        assert equipo.nombre == f"Equipo {proyecto.titulo}"[:100]

    def test_formalizar_contrato_digital_bloquea_si_cupo_se_agoto(self, empresa_c, dev_c, contrato):
        """SCRUM-216: Si el proyecto ya alcanzó el tope de vacantes, la formalización falla y no crea contratación extra."""
        proyecto = contrato.postulacion.proyecto
        proyecto.vacantes = 1
        proyecto.save()

        otro_dev = User.objects.create_user(
            username='dev_previo_activo', email='dev_previo@test.jobdevs', nombre='Previo',
            rol='desarrollador', estado='activo', password='TestPass123!',
        )
        Contratacion.objects.create(
            proyecto=proyecto, empresa=proyecto.empresa, desarrollador=otro_dev, estado='activa'
        )

        url = reverse('firmar_contrato_digital', args=[contrato.id])
        dev_c.post(url, {'acepta_terminos': 'on'})
        res = empresa_c.post(url, {'acepta_terminos': 'on'}, follow=True)
        assert res.status_code == 200

        contrato.refresh_from_db()
        assert contrato.estado != 'firmado'
        assert Contratacion.objects.filter(proyecto=proyecto, estado='activa').count() == 1
        content = res.content.decode()
        assert 'vacantes' in content.lower() or 'límite' in content.lower()

    def test_calcular_hash_documento_ignora_timestamps_de_firma(self, contrato):
        """SCRUM-235: el hash documental es determinista y no incluye fechas de firma."""
        contrato.monto = '1500000.00'
        base = contrato.calcular_hash_documento()
        assert len(base) == 64
        assert int(base, 16) >= 0
        assert contrato.calcular_hash_documento() == base

        contrato.fecha_firma_empresa = timezone.now()
        contrato.fecha_firma_desarrollador = timezone.now()
        assert contrato.calcular_hash_documento() == base

        contrato.monto = '2000000.00'
        assert contrato.calcular_hash_documento() != base

    def test_primera_firma_congela_hash_documento(self, empresa_c, contrato):
        """SCRUM-235: la primera firma congela el SHA-256 del contenido contractual."""
        assert contrato.hash_documento is None
        res = empresa_c.post(
            reverse('firmar_contrato_digital', args=[contrato.id]), {'acepta_terminos': 'on'})
        assert res.status_code == 302

        contrato.refresh_from_db()
        assert contrato.hash_documento is not None
        assert len(contrato.hash_documento) == 64
        assert contrato.hash_documento == contrato.calcular_hash_documento()

    def test_segunda_firma_no_altera_hash_documento(self, empresa_c, dev_c, contrato):
        """SCRUM-235: el hash documental congelado sobrevive a la segunda firma."""
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        dev_c.post(url, {'acepta_terminos': 'on'})
        contrato.refresh_from_db()
        hash_congelado = contrato.hash_documento
        assert hash_congelado is not None

        # Alteración posterior del contenido contractual: no se permite la segunda firma.
        ContratoDigital.objects.filter(id=contrato.id).update(clausulas='Cláusulas alteradas')
        respuesta = empresa_c.post(url, {'acepta_terminos': 'on'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

        contrato.refresh_from_db()
        assert respuesta.status_code == 409
        assert not contrato.esta_firmado
        assert contrato.hash_documento == hash_congelado
        assert contrato.hash_documento != contrato.calcular_hash_documento()

    def test_ambas_firmas_quedan_auditadas_en_log_auditoria(self, empresa_c, dev_c, contrato):
        """SCRUM-235: ambas firmas registran hashes en logs_auditoria."""
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        empresa = contrato.postulacion.proyecto.empresa
        desarrollador = contrato.postulacion.desarrollador

        empresa_c.post(url, {'acepta_terminos': 'on'})
        contrato.refresh_from_db()
        hash_documento = contrato.hash_documento
        hash_primera_firma = contrato.hash_contrato
        assert hash_documento is not None and hash_primera_firma is not None

        log_primera = LogAuditoria.objects.filter(
            tabla_afectada='contratos_digitales',
            registro_id=contrato.id,
            valor_anterior__isnull=True,
            valor_nuevo=hash_documento,
        )
        assert log_primera.count() == 1
        assert log_primera.first().usuario == empresa
        assert f'#{contrato.id}' in log_primera.first().accion

        dev_c.post(url, {'acepta_terminos': 'on'})
        contrato.refresh_from_db()

        log_segunda = LogAuditoria.objects.filter(
            tabla_afectada='contratos_digitales',
            registro_id=contrato.id,
            valor_anterior=hash_documento,
            valor_nuevo=contrato.hash_contrato,
        )
        assert log_segunda.count() == 1
        assert log_segunda.first().usuario == desarrollador
        assert f'#{contrato.id}' in log_segunda.first().accion
        assert len(log_segunda.first().valor_nuevo) == 64


class TestContratoDigitalHTMX:
    """S8: Modales HTMX de contrato digital (Empresa y Desarrollador #jdmModal)."""

    def test_ver_contrato_empresa_htmx_retorna_partial_y_escapa_xss(self, empresa_c, contrato):
        proyecto = contrato.postulacion.proyecto
        proyecto.titulo = 'Proyecto <script>alert("xss")</script>'
        proyecto.save(update_fields=['titulo'])
        contrato.comentarios_adicionales = '<img src=x onerror=alert(1)>'
        contrato.save(update_fields=['comentarios_adicionales'])

        url = reverse('ver_contrato_digital', args=[contrato.id])
        res = empresa_c.get(url, HTTP_HX_REQUEST='true')
        assert res.status_code == 200
        html = res.content.decode()
        assert '<!DOCTYPE html>' not in html
        assert 'id="formEditarTerminosContrato"' in html
        assert 'id="formFirmarContrato"' in html
        assert f'hx-post="{reverse("firmar_contrato_digital", args=[contrato.id])}"' in html
        assert 'hx-target="#contratoModalBody"' in html
        assert 'name="hash_documento"' in html
        assert '<script>alert("xss")</script>' not in html
        assert '&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;' in html
        assert '<img src=x onerror=alert(1)>' not in html
        assert '&lt;img src=x onerror=alert(1)&gt;' in html

    def test_ver_contrato_desarrollador_htmx_jdm_retorna_partial_jdm(self, dev_c, contrato):
        url = reverse('ver_contrato_digital', args=[contrato.id]) + '?jdm=1'
        res = dev_c.get(url, HTTP_HX_REQUEST='true')
        assert res.status_code == 200
        html = res.content.decode()
        assert '<!DOCTYPE html>' not in html
        assert 'jdm-contrato-partial' in html
        assert 'id="jdmAceptaTerminos"' in html
        assert 'id="jdmBtnFirmar"' in html
        assert 'hx-post="' in html
        assert 'hx-target="#jdmBody"' in html
        assert 'name="hash_documento"' in html
        assert 'id="formEditarTerminosContrato"' not in html

    def test_editar_terminos_htmx_error_validacion_rerenderiza_partial(self, empresa_c, contrato):
        url = reverse('ver_contrato_digital', args=[contrato.id])
        res = empresa_c.post(
            url,
            {'monto': '-10', 'moneda': 'COP', 'forma_pago': 'mensual', 'medio_pago': 'transferencia'},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        html = res.content.decode()
        assert '<!DOCTYPE html>' not in html
        assert 'id="formEditarTerminosContrato"' in html
        assert 'El monto debe ser un número válido' in html
        contrato.refresh_from_db()
        assert contrato.monto == 0

    def test_editar_terminos_htmx_valido_actualiza_y_emite_hx_trigger(self, empresa_c, contrato):
        import json

        url = reverse('ver_contrato_digital', args=[contrato.id])
        res = empresa_c.post(
            url,
            {
                'monto': '4500000.00',
                'moneda': 'COP',
                'forma_pago': 'mensual',
                'medio_pago': 'transferencia',
                'comentarios_adicionales': 'Pago mensual verificado',
            },
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        html = res.content.decode()
        assert '<!DOCTYPE html>' not in html
        assert 'Pago mensual verificado' in html
        assert 'HX-Trigger' in res
        triggers = json.loads(res['HX-Trigger'])
        assert 'jobdevs:toast' in triggers
        assert triggers['jobdevs:toast']['tipo'] == 'success'
        assert 'jobdevs:contrato-actualizado' in triggers
        assert triggers['jobdevs:contrato-actualizado']['id'] == contrato.id
        contrato.refresh_from_db()
        assert str(contrato.monto) == '4500000.00'
        assert contrato.forma_pago == 'mensual'

    def test_firmar_contrato_htmx_sin_aceptar_terminos_rerenderiza_error(self, empresa_c, contrato):
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        res = empresa_c.post(url, {}, HTTP_HX_REQUEST='true')
        assert res.status_code == 200
        html = res.content.decode()
        assert '<!DOCTYPE html>' not in html
        assert 'Debes aceptar los términos del contrato para firmarlo.' in html
        assert 'id="formFirmarContrato"' in html
        contrato.refresh_from_db()
        assert contrato.firmado_empresa is False

    def test_firmar_contrato_htmx_hash_documento_alterado_rechaza_y_rerenderiza(self, empresa_c, dev_c, contrato):
        url = reverse('firmar_contrato_digital', args=[contrato.id])
        empresa_c.post(url, {'acepta_terminos': 'on'}, HTTP_HX_REQUEST='true')
        contrato.refresh_from_db()
        assert contrato.firmado_empresa is True
        assert contrato.hash_documento is not None

        # Alterar contenido contractual tras congelar hash_documento
        ContratoDigital.objects.filter(id=contrato.id).update(clausulas='Cláusulas alteradas')

        res = dev_c.post(
            url + '?jdm=1',
            {'acepta_terminos': 'on', 'jdm': '1'},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        html = res.content.decode()
        assert '<!DOCTYPE html>' not in html
        assert 'jdm-contrato-partial' in html
        assert 'alterado' in html.lower()
        contrato.refresh_from_db()
        assert contrato.firmado_desarrollador is False
        assert not Contratacion.objects.filter(proyecto=contrato.postulacion.proyecto).exists()

    def test_firmar_contrato_htmx_valido_actualiza_y_emite_hx_trigger(self, empresa_c, dev_c, contrato):
        import json

        url = reverse('firmar_contrato_digital', args=[contrato.id])
        res_emp = empresa_c.post(url, {'acepta_terminos': 'on'}, HTTP_HX_REQUEST='true')
        assert res_emp.status_code == 200
        html_emp = res_emp.content.decode()
        assert '<!DOCTYPE html>' not in html_emp
        assert 'HX-Trigger' in res_emp
        triggers_emp = json.loads(res_emp['HX-Trigger'])
        assert 'jobdevs:toast' in triggers_emp
        assert 'jobdevs:contrato-actualizado' in triggers_emp
        assert triggers_emp['jobdevs:contrato-actualizado']['firmado_empresa'] is True
        assert triggers_emp['jobdevs:contrato-actualizado']['esta_firmado'] is False

        res_dev = dev_c.post(
            url + '?jdm=1',
            {'acepta_terminos': 'on', 'jdm': '1'},
            HTTP_HX_REQUEST='true',
        )
        assert res_dev.status_code == 200
        html_dev = res_dev.content.decode()
        assert '<!DOCTYPE html>' not in html_dev
        assert 'jdm-contrato-partial' in html_dev
        assert 'id="jdmBtnFirmar"' not in html_dev
        triggers_dev = json.loads(res_dev['HX-Trigger'])
        assert 'jobdevs:toast' in triggers_dev
        assert triggers_dev['jobdevs:contrato-actualizado']['esta_firmado'] is True
        contrato.refresh_from_db()
        assert contrato.esta_firmado is True
        assert contrato.estado == 'firmado'

    def test_json_y_full_page_preservados_con_accept_json(self, empresa_c, contrato):
        url = reverse('ver_contrato_digital', args=[contrato.id])
        res_json = empresa_c.get(url, HTTP_HX_REQUEST='true', HTTP_ACCEPT='application/json')
        assert res_json.status_code == 200
        assert res_json.json()['ok'] is True

        res_full = empresa_c.get(url)
        assert res_full.status_code == 200
        assert '<!DOCTYPE html>' in res_full.content.decode()


