"""Unit tests for config.http negotiation helpers, @requiere_rol, and TextChoices enums."""

import json

import pytest
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse

from avances.models import Avance
from config.http import es_htmx, espera_json, htmx_toast_header
from contrataciones.models import Contratacion, ContratoDigital, SolicitudCancelacion
from disputas.models import Disputa
from logs.models import CopiaSeguridad
from notificaciones.models import Notificacion
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto
from usuarios.decorators import requiere_rol
from usuarios.models import Usuario


class TestHttpNegotiationHelpers:
    def setup_method(self):
        self.rf = RequestFactory()

    def test_espera_json_accept_and_xhr(self):
        req_accept = self.rf.get('/x/', HTTP_ACCEPT='application/json')
        req_xhr = self.rf.get('/x/', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        req_html = self.rf.get('/x/', HTTP_ACCEPT='text/html')

        assert espera_json(req_accept) is True
        assert espera_json(req_xhr) is True
        assert espera_json(req_html) is False

    def test_espera_json_optional_flags(self):
        req_fmt = self.rf.get('/x/?format=json')
        req_origen = self.rf.post('/x/', {'origen': 'dashboard'})

        assert espera_json(req_fmt) is False
        assert espera_json(req_fmt, allow_format_param=True) is True
        assert espera_json(req_origen) is False
        assert espera_json(req_origen, allow_origen_dashboard=True) is True

    def test_es_htmx_respects_json_opt_out(self):
        req_htmx = self.rf.get('/x/', HTTP_HX_REQUEST='true')
        req_htmx_json = self.rf.get(
            '/x/', HTTP_HX_REQUEST='true', HTTP_ACCEPT='application/json'
        )
        req_htmx_fmt = self.rf.get('/x/?format=json', HTTP_HX_REQUEST='true')

        assert es_htmx(req_htmx) is True
        assert es_htmx(req_htmx_json) is False
        assert es_htmx(req_htmx_fmt, allow_format_param=True) is False

    def test_htmx_toast_header_payload(self):
        raw = htmx_toast_header(
            'Guardado', tipo='success', extra_triggers={'jobdevs:refresh': {'id': 7}}
        )
        data = json.loads(raw)
        assert data['jobdevs:toast'] == {'tipo': 'success', 'mensaje': 'Guardado'}
        assert data['jobdevs:refresh'] == {'id': 7}


@pytest.mark.django_db
class TestRequiereRolDecorator:
    def setup_method(self):
        self.rf = RequestFactory()

    def test_allows_matching_role_and_redirects_other(self, empresa_user, desarrollador_user):
        @requiere_rol('empresa')
        def dummy(request):
            return HttpResponse('ok')

        req_ok = self.rf.get('/x/')
        req_ok.user = empresa_user
        assert dummy(req_ok).status_code == 200

        req_denied = self.rf.get('/x/')
        req_denied.user = desarrollador_user
        resp = dummy(req_denied)
        assert resp.status_code == 302
        assert resp.url == reverse('inicio')

    def test_returns_json_403_when_json_response_or_accept_json(self, desarrollador_user):
        @requiere_rol('administrador', json_response=True, error_message='Solo admin')
        def api_dummy(request):
            return HttpResponse('ok')

        req = self.rf.get('/api/x/')
        req.user = desarrollador_user
        resp = api_dummy(req)
        assert resp.status_code == 403
        assert json.loads(resp.content)['error'] == 'Solo admin'

    def test_allow_superuser_flag(self, admin_user):
        @requiere_rol('empresa', allow_superuser=True)
        def dummy(request):
            return HttpResponse('ok')

        req = self.rf.get('/x/')
        req.user = admin_user
        assert dummy(req).status_code == 200

    def test_raise_exception_flag_raises_permission_denied(self, desarrollador_user):
        @requiere_rol('administrador', raise_exception=True, error_message='Solo admin')
        def protected(request):
            return HttpResponse('ok')

        req = self.rf.get('/x/')
        req.user = desarrollador_user
        with pytest.raises(PermissionDenied, match='Solo admin'):
            protected(req)


class TestTextChoicesCompatibility:
    def test_core_enums_preserve_string_values_and_legacy_aliases(self):
        assert Usuario.Rol.ADMINISTRADOR == 'administrador'
        assert Usuario.Estado.ACTIVO == 'activo'
        assert Proyecto.Estado.EN_DESARROLLO == 'en_desarrollo'
        assert Proyecto.ESTADO == Proyecto.Estado.choices
        assert Entregable.Estado.EN_REVISION == 'en_revision'
        assert Entregable.ESTADO_CHOICES == Entregable.Estado.choices
        assert Postulacion.Estado.EN_NEGOCIACION == 'en_negociacion'
        assert Postulacion.ESTADO == Postulacion.Estado.choices
        assert Contratacion.Estado.ACTIVA == 'activa'
        assert Contratacion.ESTADO == Contratacion.Estado.choices
        assert SolicitudCancelacion.Causal.ACUERDO_MUTUO == 'acuerdo_mutuo'
        assert SolicitudCancelacion.CAUSALES == SolicitudCancelacion.Causal.choices
        assert SolicitudCancelacion.Estado.PENDIENTE_ACUERDO == 'pendiente_acuerdo'
        assert SolicitudCancelacion.ESTADOS == SolicitudCancelacion.Estado.choices
        assert ContratoDigital.Estado.FIRMADO == 'firmado'
        assert ContratoDigital.ESTADO_CONTRATO == ContratoDigital.Estado.choices
        assert Avance.Estado.PENDIENTE == 'pendiente'
        assert Avance.ESTADOS == Avance.Estado.choices
        assert Disputa.Estado.EN_MEDIACION == 'en_mediacion'
        assert Disputa.ESTADO == Disputa.Estado.choices
        assert Notificacion.Tipo.ALERTA == 'alerta'
        assert Notificacion.TIPO_CHOICES == Notificacion.Tipo.choices
        assert CopiaSeguridad.Estado.EXITOSO == 'exitoso'
        assert CopiaSeguridad.ESTADO == CopiaSeguridad.Estado.choices
