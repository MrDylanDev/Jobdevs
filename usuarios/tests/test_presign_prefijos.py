"""Lista blanca de prefijos y tipos en la subida prefirmada a R2."""

from unittest import mock

import pytest
from django.urls import reverse

URL_PRESIGNED = reverse('api_presigned_upload')
RESULTADO = {'url': 'https://r2.test/subida', 'file_key': 'k', 'content_type': 'application/pdf', 'expira_en': 300}


def _post(client, **data):
    payload = {'nombre_archivo': 'doc.pdf', 'content_type': 'application/pdf', 'tamano': 1024}
    payload.update(data)
    with mock.patch('usuarios.views.verificacion_views.esta_configurado_r2', return_value=True), \
         mock.patch(
             'usuarios.views.verificacion_views.generar_url_subida_prefirmada',
             return_value=RESULTADO,
         ) as generar:
        response = client.post(URL_PRESIGNED, data=payload)
    return response, generar


@pytest.mark.django_db
class TestPrefijosSubidaR2:

    def test_desarrollador_puede_subir_evidencias_aisladas_por_usuario(self, dev_client, desarrollador_user):
        response, generar = _post(dev_client, prefijo='avances/evidencias')

        assert response.status_code == 200
        assert generar.call_args.kwargs['prefijo'] == f'avances/evidencias/{desarrollador_user.id}'

    def test_sin_prefijo_usa_soportes_del_rol(self, dev_client):
        response, generar = _post(dev_client)

        assert response.status_code == 200
        assert generar.call_args.kwargs['prefijo'] == 'soportes/desarrollador'

    @pytest.mark.parametrize('prefijo', [
        '', 'soportes/desarrollador',
    ])
    def test_prefijos_propios_permitidos(self, dev_client, prefijo):
        response, generar = _post(dev_client, prefijo=prefijo)

        assert response.status_code == 200
        assert generar.call_args.kwargs['prefijo'] == 'soportes/desarrollador'

    @pytest.mark.parametrize('prefijo', [
        '../secretos',
        'backups',
        'soportes/empresa',
        'soportes/admin',
        'avances/evidencias/otro',
        'avances',
    ])
    def test_rechaza_prefijos_arbitrarios(self, dev_client, prefijo):
        response, generar = _post(dev_client, prefijo=prefijo)

        assert response.status_code == 400
        assert response.json()['error'] == 'Prefijo de subida no permitido.'
        generar.assert_not_called()

    def test_empresa_no_puede_usar_el_prefijo_de_evidencias(self, auth_client):
        response, generar = _post(auth_client, prefijo='avances/evidencias')

        assert response.status_code == 400
        generar.assert_not_called()

    def test_octet_stream_solo_se_acepta_para_zip(self, dev_client):
        ok, _ = _post(dev_client, nombre_archivo='entrega.zip', content_type='application/octet-stream')
        mal, generar = _post(dev_client, nombre_archivo='doc.pdf', content_type='application/octet-stream')

        assert ok.status_code == 200
        assert mal.status_code == 400
        generar.assert_not_called()


@pytest.mark.django_db
class TestTamanoSubidaR2:

    def test_firma_el_tamano_declarado(self, dev_client):
        response, generar = _post(dev_client, prefijo='avances/evidencias', tamano=2048)

        assert response.status_code == 200
        assert generar.call_args.kwargs['tamano_bytes'] == 2048

    @pytest.mark.parametrize('tamano', ['', 'abc', 0, -5])
    def test_tamano_obligatorio_y_positivo(self, dev_client, tamano):
        response, generar = _post(dev_client, tamano=tamano)

        assert response.status_code == 400
        generar.assert_not_called()

    def test_evidencias_admiten_hasta_10_mb(self, dev_client):
        ok, _ = _post(dev_client, prefijo='avances/evidencias', tamano=10 * 1024 * 1024)
        excede, generar = _post(
            dev_client, prefijo='avances/evidencias', tamano=10 * 1024 * 1024 + 1,
            nombre_archivo='entrega.zip', content_type='application/zip',
        )

        assert ok.status_code == 200
        assert excede.status_code == 400
        assert '10 MB' in excede.json()['error']
        generar.assert_not_called()

    def test_soportes_se_limitan_a_5_mb(self, dev_client):
        response, generar = _post(dev_client, tamano=5 * 1024 * 1024 + 1)

        assert response.status_code == 400
        assert '5 MB' in response.json()['error']
        generar.assert_not_called()
