"""Direct unit tests for domain services extracted in Phases 7-9."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.utils import timezone

from contrataciones.models import Contratacion, ContratoDigital
from disputas.models import Disputa, MensajeDisputa
from disputas.services import enviar_mensaje_disputa_service
from disputas.views import _destinatarios_mensaje
from logs.models import LogAuditoria
from notificaciones.models import Notificacion
from postulaciones.models import Postulacion
from postulaciones.services import (
    ErrorPostulacion,
    crear_postulacion,
    iniciar_negociacion_service,
)
from proyectos.models import Entregable, Equipo, Proyecto
from proyectos.services import (
    crear_equipo_proyecto,
    crear_hito_proyecto,
    desactivar_proyecto_oferta,
    registrar_valoracion_empresa,
)
from usuarios.models import Usuario
from usuarios.services_auth import (
    MAX_INTENTOS_LOGIN,
    limpiar_intentos_login,
    registrar_intento_fallido_login,
)


@pytest.mark.django_db
class TestServicesAuth:
    def test_lockout_after_max_attempts_and_reset(self):
        user = Usuario.objects.create_user(
            username='lockout_dev',
            email='lockout_dev@test.jobdevs',
            password='Password123!',
            rol='desarrollador',
            nombre='Lockout Dev',
            estado='activo',
        )
        for _ in range(MAX_INTENTOS_LOGIN - 1):
            registrar_intento_fallido_login(user.email)
        user.refresh_from_db()
        assert user.intentos_fallidos == MAX_INTENTOS_LOGIN - 1
        assert user.estado == 'activo'
        assert user.is_active is True

        registrar_intento_fallido_login(user.username)
        user.refresh_from_db()
        assert user.intentos_fallidos == MAX_INTENTOS_LOGIN
        assert user.estado == 'suspendido'
        assert user.is_active is False
        assert user.bloqueado_por_intentos is True

        limpiar_intentos_login(user)
        user.refresh_from_db()
        assert user.intentos_fallidos == 0
        assert user.bloqueado_por_intentos is False

    def test_unknown_identifier_returns_none(self):
        assert registrar_intento_fallido_login('nobody@test.jobdevs') is None
        assert registrar_intento_fallido_login('') is None


@pytest.mark.django_db
class TestProyectosAndPostulacionesServices:
    @pytest.fixture
    def actores(self):
        empresa = Usuario.objects.create_user(
            username='svc_empresa',
            email='svc_empresa@test.jobdevs',
            password='Password123!',
            rol='empresa',
            nombre='Empresa Svc',
            estado='activo',
        )
        dev = Usuario.objects.create_user(
            username='svc_dev',
            email='svc_dev@test.jobdevs',
            password='Password123!',
            rol='desarrollador',
            nombre='Dev Svc',
            estado='activo',
        )
        proyecto = Proyecto.objects.create(
            empresa=empresa,
            titulo='Proyecto Servicios',
            descripcion='Descripcion completa del proyecto de prueba',
            tipo_solucion='sitio_web',
            vacantes=1,
            estado='publicado',
            fecha_limite=timezone.localdate() + timedelta(days=15),
        )
        return empresa, dev, proyecto

    def test_crear_postulacion_and_iniciar_negociacion(self, actores):
        empresa, dev, proyecto = actores
        postulacion = crear_postulacion(proyecto, dev, 'Quiero participar')
        assert postulacion.estado == Postulacion.Estado.PENDIENTE
        assert Notificacion.objects.filter(usuario=empresa, proyecto=proyecto).exists()

        with pytest.raises(ErrorPostulacion):
            crear_postulacion(proyecto, dev, 'Duplicada')

        proyecto_out, postulacion_out = iniciar_negociacion_service(
            postulacion_id=postulacion.id,
            proyecto_id=proyecto.id,
            empresa=empresa,
        )
        assert proyecto_out.id == proyecto.id
        assert postulacion_out.estado == 'en_negociacion'
        assert ContratoDigital.objects.filter(postulacion=postulacion).exists()
        assert LogAuditoria.objects.filter(
            tabla_afectada='postulaciones', registro_id=postulacion.id
        ).exists()

    def test_desactivar_proyecto_rejects_pending_and_notifies(self, actores):
        empresa, dev, proyecto = actores
        postulacion = crear_postulacion(proyecto, dev, 'Me interesa')

        ok, msg = desactivar_proyecto_oferta(proyecto_id=proyecto.id, empresa=empresa)
        assert ok is True
        assert proyecto.titulo in msg
        proyecto.refresh_from_db()
        postulacion.refresh_from_db()
        assert proyecto.estado == 'inactivo'
        assert postulacion.estado == 'rechazada'
        assert Notificacion.objects.filter(usuario=dev, tipo='alerta').exists()

    def test_crear_equipo_hito_and_valoracion_empresa(self, actores):
        empresa, dev, proyecto = actores
        Contratacion.objects.create(
            proyecto=proyecto, empresa=empresa, desarrollador=dev, estado='activa'
        )
        equipo = crear_equipo_proyecto(
            proyecto=proyecto, nombre='Core Team', miembros_ids=[str(dev.id)]
        )
        assert Equipo.objects.filter(id=equipo.id, miembros=dev).exists()

        hito = crear_hito_proyecto(
            proyecto=proyecto,
            titulo='Entrega API',
            descripcion='Endpoints REST',
            desarrollador=dev,
        )
        assert Entregable.objects.filter(id=hito.id, desarrollador=dev).exists()
        assert Notificacion.objects.filter(usuario=dev, tipo='avance').exists()

        val = registrar_valoracion_empresa(proyecto, dev, 5, 'Excelente empresa')
        assert val.puntuacion == 5
        with pytest.raises(IntegrityError):
            registrar_valoracion_empresa(proyecto, dev, 4, 'Repetida')


@pytest.mark.django_db
class TestDisputaMensajeService:
    def test_admin_message_transitions_to_en_mediacion_and_rejects_empty(self):
        empresa = Usuario.objects.create_user(
            username='disp_emp',
            email='disp_emp@test.jobdevs',
            password='Password123!',
            rol='empresa',
            nombre='Disp Emp',
            estado='activo',
        )
        dev = Usuario.objects.create_user(
            username='disp_dev',
            email='disp_dev@test.jobdevs',
            password='Password123!',
            rol='desarrollador',
            nombre='Disp Dev',
            estado='activo',
        )
        admin = Usuario.objects.create_user(
            username='disp_admin',
            email='disp_admin@test.jobdevs',
            password='Password123!',
            rol='administrador',
            nombre='Disp Admin',
            estado='activo',
        )
        proyecto = Proyecto.objects.create(
            empresa=empresa,
            titulo='Proyecto Disputa',
            descripcion='Descripcion de prueba para disputa',
            tipo_solucion='sitio_web',
            vacantes=1,
            estado='en_disputa',
            fecha_limite=timezone.localdate() + timedelta(days=10),
        )
        contratacion = Contratacion.objects.create(
            proyecto=proyecto, empresa=empresa, desarrollador=dev, estado='en_disputa'
        )
        disputa = Disputa.objects.create(
            proyecto=proyecto,
            contratacion=contratacion,
            iniciado_por=dev,
            motivo='incumplimiento_alcance',
            estado='abierta',
        )

        with pytest.raises(ValidationError):
            enviar_mensaje_disputa_service(
                disputa=disputa,
                emisor=admin,
                contenido='   ',
                destinatarios_fn=_destinatarios_mensaje,
            )

        msg = enviar_mensaje_disputa_service(
            disputa=disputa,
            emisor=admin,
            contenido='Inicio de mediación oficial.',
            destinatarios_fn=_destinatarios_mensaje,
        )
        disputa.refresh_from_db()
        assert disputa.estado == 'en_mediacion'
        assert disputa.mediador_id == admin.id
        assert MensajeDisputa.objects.filter(id=msg.id).exists()
        notificados = set(
            Notificacion.objects.filter(proyecto=proyecto, tipo='mensaje').values_list(
                'usuario__username', flat=True
            )
        )
        assert notificados == {'disp_emp', 'disp_dev'}
