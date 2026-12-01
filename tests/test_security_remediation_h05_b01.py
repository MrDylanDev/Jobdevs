"""Pruebas TDD de remediación H-05 (neutralización CSV) y B-01 (validación admin usuarios)."""

import csv
import io
import json

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from logs.models import LogAuditoria
from proyectos.models import Proyecto
from usuarios.models import PerfilDesarrollador, PerfilEmpresa

User = get_user_model()
pytestmark = pytest.mark.django_db


class TestH05NeutralizacionCsvCentralizada:
    @pytest.mark.parametrize(
        'valor',
        [
            '=1+1',
            '+1+1',
            '-1+1',
            '@SUM(A1)',
            '  =1+1',
            '  +1+1',
            '  -1+1',
            '  @SUM(A1)',
            '\t=1+1',
            ' \t +cmd|"/C calc"!A0',
            '\n=1+1',
            '\r=1+1',
        ],
    )
    def test_helpers_csv_neutralizan_formulas_con_o_sin_espacios(self, valor):
        from logs.views import _csv_safe as logs_safe
        from usuarios.views.admin_api import _csv_safe as admin_safe

        assert logs_safe is admin_safe
        res = logs_safe(valor)
        assert res.startswith("'")
        assert res[1:] == valor

    def test_texto_seguro_no_se_altera(self):
        from logs.views import _csv_safe

        assert _csv_safe('Proyecto Web') == 'Proyecto Web'
        assert _csv_safe('  texto normal') == '  texto normal'
        assert _csv_safe('') == ''
        assert _csv_safe(None) == ''

    def test_todos_los_exportadores_csv_neutralizan_formulas_tras_espacios(
        self, admin_client, empresa_user, desarrollador_user
    ):
        payload = '  =HYPERLINK("http://evil.test","click")'
        LogAuditoria.objects.create(
            usuario=empresa_user,
            accion=payload,
            tabla_afectada='usuarios',
            valor_anterior='  +1+1',
            valor_nuevo='  @SUM(A1)',
        )
        Proyecto.objects.create(
            empresa=empresa_user,
            titulo=payload,
            descripcion='D',
            tipo_solucion='sitio_web',
            estado='publicado',
        )
        PerfilEmpresa.objects.update_or_create(
            usuario=empresa_user,
            defaults={'nombre_empresa': payload, 'sector': '  +Tech', 'ciudad': '  -Bogota'},
        )
        PerfilDesarrollador.objects.update_or_create(
            usuario=desarrollador_user,
            defaults={'programa_formacion': payload, 'ficha': '  @2800'},
        )

        urls = [
            reverse('api_auditoria') + '?export=csv',
            reverse('reporte_auditoria_csv'),
            reverse('reporte_proyectos_csv'),
            reverse('reporte_empresas_csv'),
            reverse('reporte_aprendices_csv'),
        ]
        for url in urls:
            resp = admin_client.get(url)
            assert resp.status_code == 200, url
            texto = resp.content.decode('utf-8-sig')
            filas = list(csv.reader(io.StringIO(texto)))
            celdas = [c for fila in filas[1:] for c in fila]
            assert any(c == "'" + payload for c in celdas), f'Payload sin neutralizar en {url}'
            assert payload not in celdas, f'Payload crudo expuesto en {url}'


class TestB01ValidacionCentralizadaAdminUsuarios:
    @pytest.mark.parametrize('payload', [[], None, 'texto', 42, True])
    def test_crear_usuario_rechaza_json_no_objeto(self, admin_client, payload):
        antes = User.objects.count()
        resp = admin_client.post(
            reverse('api_crear_usuario'),
            data=json.dumps(payload),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert User.objects.count() == antes

    def test_crear_usuario_rechaza_rol_desconocido_email_y_password_debil(
        self, admin_client, settings
    ):
        settings.AUTH_PASSWORD_VALIDATORS = [
            {
                'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
                'OPTIONS': {'min_length': 10},
            }
        ]
        antes = User.objects.count()
        casos = [
            {
                'username': 'bad_role_u',
                'email': 'badrole@test.jobdevs',
                'password': 'StrongPassword123!',
                'rol': 'rol_inexistente',
            },
            {
                'username': 'bad_email_u',
                'email': 'no-es-correo',
                'password': 'StrongPassword123!',
                'rol': 'desarrollador',
            },
            {
                'username': 'weak_pwd_u',
                'email': 'weakpwd@test.jobdevs',
                'password': 'x',
                'rol': 'desarrollador',
            },
            {
                'username': '   ',
                'email': 'blankuser@test.jobdevs',
                'password': 'StrongPassword123!',
                'rol': 'desarrollador',
            },
            {
                'username': 12345,
                'email': 'intuser@test.jobdevs',
                'password': 'StrongPassword123!',
                'rol': 'desarrollador',
            },
        ]
        for payload in casos:
            resp = admin_client.post(
                reverse('api_crear_usuario'),
                data=json.dumps(payload),
                content_type='application/json',
            )
            assert resp.status_code == 400, f'Debio rechazar {payload}, devolvio {resp.status_code}'
        assert User.objects.count() == antes

    @pytest.mark.parametrize(
        'payload',
        [
            [],
            None,
            'texto',
            {'ids': '123', 'action': 'suspend'},
            {'ids': {}, 'action': 'suspend'},
            {'ids': ['abc'], 'action': 'suspend'},
            {'ids': [True], 'action': 'suspend'},
            {'ids': [0], 'action': 'suspend'},
            {'ids': [-5], 'action': 'suspend'},
            {'ids': [1], 'action': 'delete_all'},
        ],
    )
    def test_bulk_toggle_rechaza_entradas_invalidas_sin_mutar(
        self, admin_client, desarrollador_user, payload
    ):
        estado_antes = desarrollador_user.estado
        resp = admin_client.post(
            reverse('api_bulk_toggle'),
            data=json.dumps(payload),
            content_type='application/json',
        )
        assert resp.status_code == 400
        desarrollador_user.refresh_from_db()
        assert desarrollador_user.estado == estado_antes
