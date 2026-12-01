"""Pruebas de regresión para el cierre de brechas NAV-LIM-01, NAV-LIM-02 y NAV-LIM-03."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from contrataciones.models import Contratacion
from proyectos.models import Proyecto

User = get_user_model()
pytestmark = pytest.mark.django_db


class TestNavLim01DetalleProyectoEnDesarrolloConCupo:
    def test_dev_sin_vinculo_ve_detalle_en_desarrollo_con_cupo_sin_exponer_contratos(
        self, dev_client, empresa_user, desarrollador_user
    ):
        otro_dev = User.objects.create_user(
            username='otro_dev_nav01', email='otro_dev_nav01@test.jobdevs',
            nombre='Otro Dev', rol='desarrollador', estado='activo', password='TestPass123!',
        )
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto en desarrollo con vacante',
            descripcion='Acepta segundo desarrollador',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
            vacantes=2,
        )
        Contratacion.objects.create(
            empresa=empresa_user, desarrollador=otro_dev, proyecto=proyecto, estado='activa',
        )

        url = reverse('api_detalle_proyecto', args=[proyecto.id])
        resp = dev_client.get(url)
        assert resp.status_code == 200
        data = resp.json()
        assert data['ok'] is True
        assert data['proyecto']['vacantes_disponibles'] == 1
        assert data['proyecto']['contrataciones'] == []
        assert any(a['label'] == 'Postularme' for a in data['acciones'])

        resp_htmx = dev_client.get(url, HTTP_HX_REQUEST='true')
        assert resp_htmx.status_code == 200
        assert 'Postularme' in resp_htmx.content.decode('utf-8')

    def test_dev_sin_vinculo_sigue_bloqueado_en_desarrollo_sin_cupo(
        self, dev_client, empresa_user
    ):
        otro_dev = User.objects.create_user(
            username='otro_dev_nav01_full', email='otro_dev_nav01_full@test.jobdevs',
            nombre='Otro Dev Full', rol='desarrollador', estado='activo', password='TestPass123!',
        )
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto en desarrollo lleno',
            descripcion='Sin vacantes',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
            vacantes=1,
        )
        Contratacion.objects.create(
            empresa=empresa_user, desarrollador=otro_dev, proyecto=proyecto, estado='activa',
        )

        resp = dev_client.get(reverse('api_detalle_proyecto', args=[proyecto.id]))
        assert resp.status_code == 403


class TestNavLim02EdicionBasicaConContratoActivo:
    @pytest.mark.parametrize('estado', ['publicado', 'en_desarrollo', 'en_revision'])
    def test_con_contrato_activo_permite_solo_titulo_y_prioridad(
        self, auth_client, empresa_user, desarrollador_user, estado
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto Contratado',
            descripcion='Condiciones técnicas congeladas',
            tipo_solucion='sitio_web',
            prioridad='media',
            modalidad='remoto',
            vacantes=2,
            estado=estado,
            fecha_cumplimiento=timezone.localdate() + timedelta(days=30),
        )
        Contratacion.objects.create(
            empresa=empresa_user, desarrollador=desarrollador_user, proyecto=proyecto, estado='activa',
        )
        url = reverse('editar_proyecto', args=[proyecto.id])

        get_resp = auth_client.get(url)
        assert get_resp.status_code == 200
        assert b'name="titulo"' in get_resp.content
        assert b'name="prioridad"' in get_resp.content
        assert b'name="descripcion"' not in get_resp.content

        post_resp = auth_client.post(url, {
            'titulo': 'Título Actualizado',
            'prioridad': 'alta',
            'descripcion': 'Intento de alterar alcance',
            'tipo_solucion': 'aplicacion_movil',
            'modalidad': 'presencial',
            'ciudad': 'Cali',
            'vacantes': '9',
        })
        assert post_resp.status_code == 302
        proyecto.refresh_from_db()
        assert proyecto.titulo == 'Título Actualizado'
        assert proyecto.prioridad == 'alta'
        assert proyecto.descripcion == 'Condiciones técnicas congeladas'
        assert proyecto.tipo_solucion == 'sitio_web'
        assert proyecto.modalidad == 'remoto'
        assert proyecto.vacantes == 2

    def test_dashboard_empresa_ofrece_edicion_basica_con_contrato_activo(
        self, auth_client, empresa_user, desarrollador_user
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='En ejecución con contrato',
            descripcion='D',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        Contratacion.objects.create(
            empresa=empresa_user, desarrollador=desarrollador_user, proyecto=proyecto, estado='activa',
        )
        resp = auth_client.get(reverse('dashboard_empresa'))
        assert resp.status_code == 200
        assert f'href="{reverse("editar_proyecto", args=[proyecto.pk])}"'.encode() in resp.content


class TestNavLim03PreservarIdiomaEnRedirecciones:
    def test_login_get_y_next_preservan_prefijo_en(self):
        c = Client()
        resp = c.get('/en/login/')
        assert resp.status_code == 302
        assert resp['Location'] == '/en/?login=1'

        resp_next = c.get('/en/login/?next=/en/proyectos/')
        assert resp_next.status_code == 302
        assert resp_next['Location'] == '/en/?login=1&next=/en/proyectos/'

        resp_es = c.get('/login/')
        assert resp_es.status_code == 302
        assert resp_es['Location'] == '/?login=1'

    def test_recuperar_y_restablecer_preservan_prefijo_en(self, desarrollador_user):
        import hashlib
        token = 'expired-en-token-navlim03'
        desarrollador_user.token_recuperacion = hashlib.sha256(token.encode()).hexdigest()
        desarrollador_user.token_expiracion = timezone.now() - timedelta(minutes=5)
        desarrollador_user.save(update_fields=['token_recuperacion', 'token_expiracion'])

        c = Client()
        assert c.get('/en/recuperar/')['Location'] == '/en/?login=1'
        assert c.post('/en/recuperar/', {'email': 'nobody@example.test'})['Location'] == '/en/?login=1'
        assert c.get(f'/en/restablecer/{token}/')['Location'] == '/en/?login=1'

    def test_alias_admin_ingles_preserva_prefijo_en(self):
        c = Client()
        resp_en = c.get('/en/admin/')
        assert resp_en.status_code == 302
        assert resp_en['Location'] == '/en/admin/dashboard/'

        resp_es = c.get('/admin/')
        assert resp_es.status_code == 302
        assert resp_es['Location'] == '/admin/dashboard/'
