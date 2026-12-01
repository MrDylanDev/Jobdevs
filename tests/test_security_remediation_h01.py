"""Pruebas TDD de remediación de seguridad H-01: evidencias privadas de avances."""

from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from avances.models import Avance
from contrataciones.models import Contratacion
from proyectos.models import Entregable, Proyecto

User = get_user_model()
pytestmark = pytest.mark.django_db
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def escenario_h01(empresa_user, desarrollador_user):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user,
        titulo='Proyecto Privado H01',
        descripcion='D',
        tipo_solucion='sitio_web',
        estado='en_desarrollo',
    )
    hito = Entregable.objects.create(
        proyecto=proyecto,
        titulo='Hito Evidencia Privada',
        descripcion='H',
    )
    contrato = Contratacion.objects.create(
        empresa=empresa_user,
        desarrollador=desarrollador_user,
        proyecto=proyecto,
        estado='activa',
    )
    contenido = b'%PDF-1.4\n%Evidencia privada H01\n%%EOF'
    archivo = SimpleUploadedFile('evidencia_h01.pdf', contenido, content_type='application/pdf')
    avance = Avance.objects.create(
        proyecto=proyecto,
        entregable=hito,
        desarrollador=desarrollador_user,
        descripcion='Entrega privada',
        archivo_adjunto=archivo,
    )
    return {
        'proyecto': proyecto,
        'hito': hito,
        'contrato': contrato,
        'avance': avance,
        'contenido': contenido,
    }


class TestH01EvidenciasPrivadasAvances:
    def test_archivo_se_almacena_fuera_de_media_root_y_sin_url_publica(self, escenario_h01):
        avance = escenario_h01['avance']
        ruta_real = Path(avance.archivo_adjunto.path).resolve()
        media_root = Path(settings.MEDIA_ROOT).resolve()
        private_root = Path(settings.PRIVATE_MEDIA_ROOT).resolve()

        assert not ruta_real.is_relative_to(media_root)
        assert ruta_real.is_relative_to(private_root)
        with pytest.raises(ValueError):
            _ = avance.archivo_adjunto.url

        # Incluso en DEBUG, /media/... no debe servir el archivo
        anon = Client()
        resp = anon.get(f'/media/{avance.archivo_adjunto.name}')
        assert resp.status_code in (403, 404)

    def test_descarga_autorizada_empresa_dev_y_admin_sin_cache_publica(
        self, auth_client, dev_client, admin_client, escenario_h01
    ):
        avance = escenario_h01['avance']
        url = reverse('descargar_archivo_avance', args=[avance.id])

        for cli in (auth_client, dev_client, admin_client):
            resp = cli.get(url)
            assert resp.status_code == 200
            body = b''.join(resp.streaming_content)
            assert body == escenario_h01['contenido']
            assert 'attachment' in resp.headers.get('Content-Disposition', '').lower()
            cc = resp.headers.get('Cache-Control', '').lower()
            assert 'private' in cc and 'no-store' in cc
            assert resp.headers.get('X-Content-Type-Options', '').lower() == 'nosniff'

    def test_anonimo_es_redirigido_al_intentar_descargar(self, escenario_h01):
        url = reverse('descargar_archivo_avance', args=[escenario_h01['avance'].id])
        resp = Client().get(url)
        assert resp.status_code == 302

    def test_usuario_ajeno_recibe_403(self, escenario_h01):
        ajeno = User.objects.create_user(
            username='ajeno_h01', email='ajeno_h01@test.jobdevs',
            nombre='Ajeno', rol='desarrollador', estado='activo', password='TestPass123!',
        )
        otra_empresa = User.objects.create_user(
            username='otra_emp_h01', email='otra_emp_h01@test.jobdevs',
            nombre='Otra Emp', rol='empresa', estado='activo', password='TestPass123!',
        )
        url = reverse('descargar_archivo_avance', args=[escenario_h01['avance'].id])
        for u in (ajeno, otra_empresa):
            c = Client()
            c.force_login(u)
            assert c.get(url).status_code == 403

    def test_desarrollador_revocado_o_suspendido_no_descarga(self, dev_client, desarrollador_user, escenario_h01):
        url = reverse('descargar_archivo_avance', args=[escenario_h01['avance'].id])
        contrato = escenario_h01['contrato']
        contrato.estado = 'cancelada'
        contrato.save(update_fields=['estado'])
        assert dev_client.get(url).status_code == 403

        # Restaurar contrato pero suspender usuario
        contrato.estado = 'activa'
        contrato.save(update_fields=['estado'])
        desarrollador_user.estado = 'suspendido'
        desarrollador_user.save(update_fields=['estado'])
        resp_susp = dev_client.get(url)
        assert resp_susp.status_code in (302, 403)

    def test_vistas_y_json_usan_ruta_autorizada_y_nunca_media_publico(self, auth_client, escenario_h01):
        proyecto = escenario_h01['proyecto']
        avance = escenario_h01['avance']
        dl_url = reverse('descargar_archivo_avance', args=[avance.id])

        resp_html = auth_client.get(reverse('ver_avances', args=[proyecto.id]))
        assert resp_html.status_code == 200
        html = resp_html.content.decode('utf-8')
        assert dl_url in html
        assert '/media/avances/' not in html

        resp_json = auth_client.get(
            reverse('ver_avances', args=[proyecto.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        assert resp_json.status_code == 200
        data = resp_json.json()
        assert data['avances'][0]['archivo_adjunto_url'] == dl_url

        resp_dash = auth_client.get(reverse('dashboard_empresa'))
        assert resp_dash.status_code == 200
        dash_html = resp_dash.content.decode('utf-8')
        assert dl_url in dash_html
        assert '/media/avances/' not in dash_html

    def test_nginx_bloquea_media_avances_y_compose_aisla_private_media(self):
        nginx = (ROOT / 'docker/nginx/nginx.conf').read_text(encoding='utf-8')
        assert 'location ^~ /media/avances/' in nginx
        bloque = nginx.split('location ^~ /media/avances/', 1)[1].split('}', 1)[0]
        assert 'deny all;' in bloque
        assert 'return 403;' in bloque
