"""Fija ramas de crear_proyecto y gestionar_hitos antes de moverlas a servicios."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from contrataciones.models import Contratacion
from proyectos.models import (
    CategoriaSolucion,
    Entregable,
    Equipo,
    HistorialEstadoProyecto,
    Proyecto,
)

User = get_user_model()


def _payload(**override):
    base = {
        'titulo': 'Proyecto Nuevo', 'descripcion': 'Descripcion', 'tipo_solucion': 'sitio_web',
        'prioridad': 'media', 'modalidad': 'remoto', 'vacantes': '2',
        'fecha_cumplimiento': (timezone.localdate() + timedelta(days=30)).isoformat(),
    }
    base.update(override)
    return base


class TestCrearProyectoCaracterizacion:
    def _post(self, client, json_=False, **override):
        extra = {'HTTP_ACCEPT': 'application/json'} if json_ else {}
        return client.post(reverse('crear_proyecto'), _payload(**override), **extra)

    @pytest.mark.parametrize('override,mensaje', [
        ({'vacantes': '0'}, 'Las vacantes deben ser un número mayor o igual a 1.'),
        ({'tipo_solucion': 'nada'}, 'Error: el tipo de solución seleccionado no es válido.'),
        ({'fecha_limite': '31/12/2030'}, 'Formato de fecha límite inválido.'),
        ({'fecha_limite': (timezone.now().date() - timedelta(days=1)).isoformat()},
         'La fecha límite no puede ser anterior a la fecha actual.'),
        ({'fecha_cumplimiento': ''}, 'La fecha de cumplimiento es obligatoria.'),
        ({'fecha_cumplimiento': '2030/01/01'}, 'Formato de fecha de cumplimiento inválido.'),
        ({'fecha_cumplimiento': (timezone.localdate() - timedelta(days=1)).isoformat()},
         'La fecha de cumplimiento no puede estar en el pasado.'),
    ])
    def test_rechazos_json_devuelven_400_con_mensaje_y_no_crean(
        self, auth_client, override, mensaje,
    ):
        response = self._post(auth_client, json_=True, **override)
        assert response.status_code == 400
        assert response.json() == {'ok': False, 'mensaje': mensaje}
        assert not Proyecto.objects.filter(titulo='Proyecto Nuevo').exists()

    def test_rechazo_htmx_responde_200_con_toast_de_error(self, auth_client):
        response = auth_client.post(
            reverse('crear_proyecto'), _payload(vacantes='0'), HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 200
        assert 'mayor o igual a 1' in response['HX-Trigger']

    def test_presencial_sin_ciudad_devuelve_error_de_validacion(self, auth_client):
        response = self._post(auth_client, json_=True, modalidad='presencial', ciudad='')
        assert response.status_code == 400
        mensaje = response.json()['mensaje']
        assert mensaje.startswith('Error de validación: ') and 'ciudad es obligatoria' in mensaje
        assert not Proyecto.objects.filter(titulo='Proyecto Nuevo').exists()

    def test_normaliza_prioridad_modalidad_y_ciudad(self, auth_client):
        response = self._post(
            auth_client, json_=True, prioridad='urgente', modalidad='marciana', ciudad='Cali',
        )
        assert response.status_code == 200
        proyecto = Proyecto.objects.get(titulo='Proyecto Nuevo')
        assert (proyecto.prioridad, proyecto.modalidad, proyecto.ciudad) == ('media', 'remoto', '')
        assert proyecto.estado == 'publicado'

    def test_exito_json_expone_id_y_redirect_y_registra_historial(self, auth_client, empresa_user):
        response = self._post(auth_client, json_=True, fecha_limite='')
        assert response.status_code == 200
        proyecto = Proyecto.objects.get(titulo='Proyecto Nuevo')
        assert response.json() == {
            'ok': True,
            'mensaje': "¡Proyecto 'Proyecto Nuevo' publicado exitosamente!",
            'proyecto_id': proyecto.id,
            'redirect_url': reverse('dashboard_empresa') + '#ofertas',
        }
        assert proyecto.fecha_limite is None and proyecto.empresa_id == empresa_user.id
        historial = HistorialEstadoProyecto.objects.get(proyecto=proyecto)
        assert historial.estado_anterior is None and historial.estado_nuevo == 'publicado'

    def test_categoria_dinamica_sincroniza_tipo_solucion(self, auth_client):
        cat = CategoriaSolucion.objects.create(nombre='Dinamica', slug='dinamica', activo=True)
        self._post(auth_client, json_=True, tipo_solucion='dinamica')
        proyecto = Proyecto.objects.get(titulo='Proyecto Nuevo')
        assert proyecto.categoria_id == cat.id and proyecto.tipo_solucion == 'dinamica'

    def test_categoria_inactiva_no_es_valida(self, auth_client):
        CategoriaSolucion.objects.create(nombre='Off', slug='off', activo=False)
        response = self._post(auth_client, json_=True, tipo_solucion='off')
        assert response.status_code == 400

    def test_error_inesperado_no_filtra_detalles_al_cliente(self, auth_client, monkeypatch):
        def explota(self, *a, **k):
            raise RuntimeError('detalle interno secreto')

        monkeypatch.setattr(Proyecto, 'save', explota)
        response = self._post(auth_client, json_=True)
        assert response.status_code == 400
        assert response.json()['mensaje'] == 'Ocurrió un error interno al crear el proyecto.'
        assert 'secreto' not in response.content.decode()


@pytest.fixture
def proyecto_hitos(empresa_user):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='P Hitos', descripcion='D',
        tipo_solucion='sitio_web', estado='en_desarrollo',
    )
    dev = User.objects.create_user(
        username='ch_dev', email='ch_dev@test.jobdevs', nombre='Dev',
        rol='desarrollador', estado='activo', password='TestPass123!',
    )
    Contratacion.objects.create(
        proyecto=proyecto, desarrollador=dev, empresa=empresa_user, estado='activa',
    )
    return proyecto, dev


class TestGestionarHitosCaracterizacion:
    def _post(self, client, proyecto, htmx=False, **data):
        extra = {'HTTP_HX_REQUEST': 'true'} if htmx else {}
        return client.post(reverse('gestionar_hitos', args=[proyecto.id]), data, **extra)

    def test_titulo_vacio_sin_htmx_re_renderiza_la_pagina_sin_crear(self, auth_client, proyecto_hitos):
        proyecto, _ = proyecto_hitos
        response = self._post(auth_client, proyecto, titulo='', descripcion='x')
        assert response.status_code == 200
        assert not Entregable.objects.filter(proyecto=proyecto).exists()

    def test_titulo_vacio_con_htmx_muestra_error(self, auth_client, proyecto_hitos):
        proyecto, _ = proyecto_hitos
        response = self._post(auth_client, proyecto, htmx=True, titulo='')
        assert response.status_code == 200
        assert 'El nombre del hito es obligatorio.' in response.content.decode() + response.get('HX-Trigger', '')
        assert not Entregable.objects.filter(proyecto=proyecto).exists()

    def test_equipo_de_otro_proyecto_se_rechaza(self, auth_client, empresa_user, proyecto_hitos):
        proyecto, _ = proyecto_hitos
        otro = Proyecto.objects.create(
            empresa=empresa_user, titulo='Otro', descripcion='D',
            tipo_solucion='sitio_web', estado='en_desarrollo',
        )
        equipo_ajeno = Equipo.objects.create(proyecto=otro, nombre='Ajeno')
        response = self._post(
            auth_client, proyecto, titulo='H', descripcion='d', equipo_id=str(equipo_ajeno.id),
        )
        assert response.status_code == 302
        assert not Entregable.objects.filter(proyecto=proyecto).exists()

    def test_equipo_propio_se_asigna(self, auth_client, proyecto_hitos):
        proyecto, _ = proyecto_hitos
        equipo = Equipo.objects.create(proyecto=proyecto, nombre='Propio')
        self._post(auth_client, proyecto, titulo='H', descripcion='d', equipo_id=str(equipo.id))
        assert Entregable.objects.get(proyecto=proyecto, titulo='H').equipo_id == equipo.id

    @pytest.mark.parametrize('estado', ['finalizado', 'en_disputa', 'retirado'])
    def test_estado_no_operativo_rechaza_con_mensaje(self, auth_client, proyecto_hitos, estado):
        proyecto, _ = proyecto_hitos
        Proyecto.objects.filter(pk=proyecto.pk).update(estado=estado)
        response = self._post(auth_client, proyecto, htmx=True, titulo='H', descripcion='d')
        assert response.status_code == 200
        assert 'No se pueden agregar hitos a un proyecto' in (
            response.content.decode() + response.get('HX-Trigger', ''))
        assert not Entregable.objects.filter(proyecto=proyecto).exists()

    def test_next_seguro_se_respeta_y_externo_se_ignora(self, auth_client, proyecto_hitos):
        proyecto, _ = proyecto_hitos
        ok = self._post(auth_client, proyecto, titulo='H1', descripcion='d', next='/empresa/dashboard/')
        assert ok.status_code == 302 and ok['Location'] == '/empresa/dashboard/'
        mal = self._post(auth_client, proyecto, titulo='H2', descripcion='d', next='https://evil.example/x')
        assert mal.status_code == 302
        assert mal['Location'] == reverse('gestionar_hitos', args=[proyecto.id])

    def test_hito_general_notifica_a_desarrolladores_activos(self, auth_client, proyecto_hitos):
        from notificaciones.models import Notificacion

        proyecto, dev = proyecto_hitos
        self._post(auth_client, proyecto, titulo='General', descripcion='d')
        assert Notificacion.objects.filter(usuario=dev, mensaje__contains='Nueva tarea general').exists()
