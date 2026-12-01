"""Pruebas TDD de remediación de seguridad para M-02 y M-05.

- M-02: Revalidación y cierre inmediato de WebSockets de chat tras revocación
  (cancelación de contrato, suspensión de cuenta o cierre/invalidación de sesión).
- M-05: Separación estricta entre consultas GET de chat/mensajes (sin mutación
  de estado de lectura) y confirmación explícita vía POST protegido por CSRF.
"""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from config.asgi import application
from contrataciones.models import Contratacion
from mensajes.consumers import ChatGrupalConsumer
from mensajes.models import Mensaje
from proyectos.models import Proyecto
from usuarios.utils import invalidar_sesiones_activas_usuario

User = get_user_model()
pytestmark = pytest.mark.django_db


def _crear_sesion_para_usuario(usuario):
    """Crea y persiste una sesión Django real para simular WebSocket autenticado."""
    engine = import_module(settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session['_auth_user_id'] = str(usuario.pk)
    session['_auth_user_backend'] = 'django.contrib.auth.backends.ModelBackend'
    session['_auth_user_hash'] = usuario.get_session_auth_hash()
    session.create()
    return session


class TestM02RevalidacionYCierreWebSocket:

    @pytest.mark.asyncio
    async def test_chat_grupal_handler_no_entrega_ni_mantiene_socket_si_acceso_revocado(self):
        consumer = SimpleNamespace(
            send_json=AsyncMock(),
            close=AsyncMock(),
            _verificar_acceso=AsyncMock(return_value=(False, 'revoked')),
        )
        await ChatGrupalConsumer.chat_message(consumer, {'mensaje': {'contenido': 'secreto'}})

        consumer._verificar_acceso.assert_awaited_once()
        consumer.send_json.assert_not_awaited()
        consumer.close.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.django_db(transaction=True)
    async def test_chat_grupal_cierra_socket_y_no_entrega_tras_cancelar_contrato(self):
        empresa = await User.objects.acreate(
            username='emp_m02_g', email='emp_m02_g@test.local', rol='empresa', estado='activo'
        )
        dev = await User.objects.acreate(
            username='dev_m02_g', email='dev_m02_g@test.local', rol='desarrollador', estado='activo'
        )
        proyecto = await Proyecto.objects.acreate(
            empresa=empresa, titulo='Proyecto M02 Grupal', estado='en_desarrollo'
        )
        contrato = await Contratacion.objects.acreate(
            proyecto=proyecto, empresa=empresa, desarrollador=dev, estado='activa'
        )

        comm_emp = WebsocketCommunicator(application, f'/ws/chat/grupal/{proyecto.id}/')
        comm_emp.scope['user'] = empresa
        assert (await comm_emp.connect())[0]

        comm_dev = WebsocketCommunicator(application, f'/ws/chat/grupal/{proyecto.id}/')
        comm_dev.scope['user'] = dev
        assert (await comm_dev.connect())[0]

        # Revocación: se cancela el contrato mientras el socket del dev sigue abierto
        contrato.estado = 'cancelada'
        await contrato.asave(update_fields=['estado'])

        # La empresa envía un mensaje confidencial al grupo
        await comm_emp.send_json_to({'contenido': 'Mensaje tras cancelacion'})
        recibido_emp = await comm_emp.receive_json_from()
        assert recibido_emp['mensaje']['contenido'] == 'Mensaje tras cancelacion'

        # El dev revocado NO debe recibir el mensaje; su conexión debe cerrarse con 4403
        salida_dev = await comm_dev.receive_output(timeout=2)
        assert salida_dev['type'] == 'websocket.close'
        assert salida_dev['code'] == 4403

        await comm_emp.disconnect()

    @pytest.mark.asyncio
    @pytest.mark.django_db(transaction=True)
    async def test_chat_directo_cierra_socket_y_no_entrega_tras_suspender_usuario(self):
        empresa = await User.objects.acreate(
            username='emp_m02_d', email='emp_m02_d@test.local', rol='empresa', estado='activo'
        )
        dev = await User.objects.acreate(
            username='dev_m02_d', email='dev_m02_d@test.local', rol='desarrollador', estado='activo'
        )
        proyecto = await Proyecto.objects.acreate(
            empresa=empresa, titulo='Proyecto M02 Directo', estado='en_desarrollo'
        )
        await Contratacion.objects.acreate(
            proyecto=proyecto, empresa=empresa, desarrollador=dev, estado='activa'
        )

        comm_emp = WebsocketCommunicator(
            application, f'/ws/chat/{dev.id}/?proyecto_id={proyecto.id}'
        )
        comm_emp.scope['user'] = empresa
        assert (await comm_emp.connect())[0]

        comm_dev = WebsocketCommunicator(
            application, f'/ws/chat/{empresa.id}/?proyecto_id={proyecto.id}'
        )
        comm_dev.scope['user'] = dev
        assert (await comm_dev.connect())[0]

        # Suspensión de cuenta en BD mientras el WS sigue abierto
        dev.estado = 'suspendido'
        dev.is_active = False
        await dev.asave(update_fields=['estado', 'is_active'])

        await comm_emp.send_json_to({'contenido': 'No debe llegar a suspendido'})
        recibido_emp = await comm_emp.receive_json_from()
        assert recibido_emp['mensaje']['contenido'] == 'No debe llegar a suspendido'

        salida_dev = await comm_dev.receive_output(timeout=2)
        assert salida_dev['type'] == 'websocket.close'
        assert salida_dev['code'] in (4401, 4403)

        await comm_emp.disconnect()

    @pytest.mark.asyncio
    @pytest.mark.django_db(transaction=True)
    async def test_chat_directo_cierra_inmediatamente_al_invalidar_sesiones_o_logout(self):
        from asgiref.sync import sync_to_async

        empresa = await User.objects.acreate(
            username='emp_m02_s', email='emp_m02_s@test.local', rol='empresa', estado='activo'
        )
        dev = await User.objects.acreate(
            username='dev_m02_s', email='dev_m02_s@test.local', rol='desarrollador', estado='activo'
        )
        proyecto = await Proyecto.objects.acreate(
            empresa=empresa, titulo='Proyecto M02 Sesion', estado='en_desarrollo'
        )
        await Contratacion.objects.acreate(
            proyecto=proyecto, empresa=empresa, desarrollador=dev, estado='activa'
        )

        session_dev = await sync_to_async(_crear_sesion_para_usuario)(dev)

        comm_dev = WebsocketCommunicator(
            application, f'/ws/chat/{empresa.id}/?proyecto_id={proyecto.id}'
        )
        comm_dev.scope['user'] = dev
        comm_dev.scope['session'] = session_dev
        assert (await comm_dev.connect())[0]

        # Invalidar sesiones activas debe cerrar proactivamente el WebSocket abierto
        await sync_to_async(invalidar_sesiones_activas_usuario)(dev.id)

        salida_dev = await comm_dev.receive_output(timeout=2)
        assert salida_dev['type'] == 'websocket.close'
        assert salida_dev['code'] == 4401

    @pytest.mark.asyncio
    @pytest.mark.django_db(transaction=True)
    async def test_chat_directo_revalida_sesion_eliminada_en_broadcast(self):
        from asgiref.sync import sync_to_async

        empresa = await User.objects.acreate(
            username='emp_m02_b', email='emp_m02_b@test.local', rol='empresa', estado='activo'
        )
        dev = await User.objects.acreate(
            username='dev_m02_b', email='dev_m02_b@test.local', rol='desarrollador', estado='activo'
        )
        proyecto = await Proyecto.objects.acreate(
            empresa=empresa, titulo='Proyecto M02 Session Broadcast', estado='en_desarrollo'
        )
        await Contratacion.objects.acreate(
            proyecto=proyecto, empresa=empresa, desarrollador=dev, estado='activa'
        )

        session_dev = await sync_to_async(_crear_sesion_para_usuario)(dev)

        comm_emp = WebsocketCommunicator(
            application, f'/ws/chat/{dev.id}/?proyecto_id={proyecto.id}'
        )
        comm_emp.scope['user'] = empresa
        assert (await comm_emp.connect())[0]

        comm_dev = WebsocketCommunicator(
            application, f'/ws/chat/{empresa.id}/?proyecto_id={proyecto.id}'
        )
        comm_dev.scope['user'] = dev
        comm_dev.scope['session'] = session_dev
        assert (await comm_dev.connect())[0]

        # Eliminar la sesión directamente en BD (simulando logout/expiración sin push)
        await sync_to_async(session_dev.delete)()

        await comm_emp.send_json_to({'contenido': 'Mensaje con sesion borrada'})
        recibido_emp = await comm_emp.receive_json_from()
        assert recibido_emp['mensaje']['contenido'] == 'Mensaje con sesion borrada'

        salida_dev = await comm_dev.receive_output(timeout=2)
        assert salida_dev['type'] == 'websocket.close'
        assert salida_dev['code'] == 4401

        await comm_emp.disconnect()


class TestM05SeparacionGetYPostMarcarLeido:

    def _escenario(self):
        empresa = User.objects.create_user(
            username='emp_m05', email='emp_m05@test.local', rol='empresa', estado='activo', password='PasswordSegura123!'
        )
        dev = User.objects.create_user(
            username='dev_m05', email='dev_m05@test.local', rol='desarrollador', estado='activo', password='PasswordSegura123!'
        )
        ajeno = User.objects.create_user(
            username='ajeno_m05', email='ajeno_m05@test.local', rol='desarrollador', estado='activo', password='PasswordSegura123!'
        )
        proyecto = Proyecto.objects.create(
            empresa=empresa, titulo='Proyecto M05', descripcion='D', tipo_solucion='sitio_web', estado='en_desarrollo'
        )
        Contratacion.objects.create(
            proyecto=proyecto, empresa=empresa, desarrollador=dev, estado='activa'
        )
        msg_proyecto = Mensaje.objects.create(
            remitente=empresa, receptor=dev, proyecto=proyecto, contenido='Pendiente proyecto', leido=False
        )
        msg_general = Mensaje.objects.create(
            remitente=empresa, receptor=dev, proyecto=None, contenido='Pendiente general', leido=False
        )
        return empresa, dev, ajeno, proyecto, msg_proyecto, msg_general

    def test_get_sala_chat_no_muta_estado_leido(self, client):
        empresa, dev, _, proyecto, msg_proyecto, _ = self._escenario()
        client.force_login(dev)

        resp = client.get(reverse('sala_chat', args=[empresa.id, proyecto.id]))
        assert resp.status_code == 200

        msg_proyecto.refresh_from_db()
        assert msg_proyecto.leido is False

    def test_get_api_conversacion_no_muta_estado_leido(self, client):
        empresa, dev, _, proyecto, msg_proyecto, msg_general = self._escenario()
        client.force_login(dev)

        resp = client.get(reverse('api_conversacion_proyecto', args=[empresa.id, proyecto.id]))
        assert resp.status_code == 200
        data = resp.json()
        assert data['mensajes_no_leidos'] == 2
        assert data['mensajes_no_leidos_conversacion'] == 1

        msg_proyecto.refresh_from_db()
        msg_general.refresh_from_db()
        assert msg_proyecto.leido is False
        assert msg_general.leido is False

    def test_get_ver_mensaje_no_muta_estado_leido(self, client):
        _, dev, _, _, msg_proyecto, _ = self._escenario()
        client.force_login(dev)

        resp = client.get(reverse('ver_mensaje', args=[msg_proyecto.id]))
        assert resp.status_code == 200

        msg_proyecto.refresh_from_db()
        assert msg_proyecto.leido is False

    def test_post_api_marcar_leidos_requiere_csrf_y_actualiza_solo_su_conversacion(self):
        empresa, dev, ajeno, proyecto, msg_proyecto, msg_general = self._escenario()
        url = reverse('api_marcar_leidos_proyecto', args=[empresa.id, proyecto.id])

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(dev)

        # GET rechazado (405)
        assert csrf_client.get(url).status_code == 405

        # POST sin token CSRF rechazado (403) sin mutar estado
        resp_no_csrf = csrf_client.post(url)
        assert resp_no_csrf.status_code == 403
        msg_proyecto.refresh_from_db()
        assert msg_proyecto.leido is False

        # Obtener cookie CSRF legítima
        csrf_client.get(reverse('sala_chat', args=[empresa.id, proyecto.id]))
        csrf_token = csrf_client.cookies['csrftoken'].value

        # POST con CSRF válido marca solo la conversación del proyecto
        resp_ok = csrf_client.post(url, HTTP_X_CSRFTOKEN=csrf_token)
        assert resp_ok.status_code == 200
        data = resp_ok.json()
        assert data['ok'] is True
        assert data['marcados'] == 1
        assert data['mensajes_no_leidos'] == 1

        msg_proyecto.refresh_from_db()
        msg_general.refresh_from_db()
        assert msg_proyecto.leido is True
        assert msg_general.leido is False

        # Usuario ajeno no puede marcar la conversación
        ajeno_client = Client()
        ajeno_client.force_login(ajeno)
        assert ajeno_client.post(url).status_code == 403

    def test_post_marcar_mensaje_leido_protegido_por_csrf_y_autorizacion(self):
        empresa, dev, ajeno, _, msg_proyecto, _ = self._escenario()
        url = reverse('marcar_mensaje_leido', args=[msg_proyecto.id])

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(dev)

        assert csrf_client.get(url).status_code == 405
        assert csrf_client.post(url).status_code == 403
        msg_proyecto.refresh_from_db()
        assert msg_proyecto.leido is False

        csrf_client.get(reverse('ver_mensaje', args=[msg_proyecto.id]))
        csrf_token = csrf_client.cookies['csrftoken'].value

        resp_ok = csrf_client.post(url, HTTP_X_CSRFTOKEN=csrf_token)
        assert resp_ok.status_code in (200, 302)
        msg_proyecto.refresh_from_db()
        assert msg_proyecto.leido is True

        # Ni remitente ni usuario ajeno pueden marcarlo
        for otro in (empresa, ajeno):
            otro_client = Client()
            otro_client.force_login(otro)
            assert otro_client.post(url).status_code == 403
