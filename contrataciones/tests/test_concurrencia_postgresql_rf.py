"""RF-N08: concurrencia real, solo sobre PostgreSQL descartable de pruebas."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, connections
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from contrataciones.models import Contratacion, ContratoDigital
from logs.models import LogAuditoria
from notificaciones.models import Notificacion
from postulaciones.models import Postulacion
from proyectos.models import Proyecto

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requiere bloqueos reales de PostgreSQL'),
]
User = get_user_model()


def _escenario(numero_contratos):
    empresa = User.objects.create_user(
        username='pg_empresa', email='pg_empresa@example.test', nombre='Empresa PG',
        rol='empresa', estado='activo', password='TestPass123!',
    )
    proyecto = Proyecto.objects.create(
        empresa=empresa, titulo='Concurrencia real', descripcion='D',
        tipo_solucion='sitio_web', estado='publicado', vacantes=1,
    )
    contratos = []
    for indice in range(numero_contratos):
        dev = User.objects.create_user(
            username=f'pg_dev_{indice}', email=f'pg_dev_{indice}@example.test',
            nombre=f'Dev PG {indice}', rol='desarrollador', estado='activo',
            password='TestPass123!',
        )
        postulacion = Postulacion.objects.create(
            proyecto=proyecto, desarrollador=dev, estado='en_negociacion',
        )
        contrato = ContratoDigital.objects.create(postulacion=postulacion)
        contratos.append((contrato, dev))
    return empresa, proyecto, contratos


def _firmar_sincronizado(client, contrato_id, barrera):
    close_old_connections()
    try:
        barrera.wait(timeout=15)
        response = client.post(
            reverse('firmar_contrato_digital', args=[contrato_id]),
            {'acepta_terminos': 'on'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        return response.status_code, response.json()
    finally:
        connections.close_all()


def test_dos_segundas_firmas_no_superan_una_vacante():
    empresa, proyecto, contratos = _escenario(2)
    clientes = []
    for contrato, dev in contratos:
        contrato.perfil_profesional = contrato.obtener_perfil_profesional()
        contrato.firmado_empresa = True
        contrato.fecha_firma_empresa = timezone.now()
        contrato.hash_documento = contrato.calcular_hash_documento()
        contrato.hash_contrato = contrato.calcular_hash()
        contrato.estado = 'pendiente_firma'
        contrato.save()
        client = Client()
        client.force_login(dev)
        clientes.append(client)
    barrera = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(_firmar_sincronizado, client, contrato.pk, barrera)
                   for client, (contrato, _) in zip(clientes, contratos, strict=False)]
        respuestas = [future.result(timeout=30) for future in futures]
    assert sorted(status for status, _ in respuestas) == [200, 400], respuestas
    rechazada = next(data for status, data in respuestas if status == 400)
    assert 'vacantes' in rechazada['message'], respuestas
    assert Contratacion.objects.filter(proyecto=proyecto, estado='activa').count() == 1
    assert Postulacion.objects.filter(proyecto=proyecto, estado='aceptada').count() == 1
    assert ContratoDigital.objects.filter(postulacion__proyecto=proyecto, estado='firmado').count() == 1
    perdedor = ContratoDigital.objects.get(postulacion__proyecto=proyecto, estado='pendiente_firma')
    assert not perdedor.firmado_desarrollador
    assert perdedor.contratacion_id is None
    assert perdedor.postulacion.estado == 'en_negociacion'


def test_firmas_simultaneas_del_mismo_contrato_crean_una_contratacion():
    empresa, proyecto, contratos = _escenario(1)
    contrato, dev = contratos[0]
    clientes = [Client(), Client()]
    for client, usuario in zip(clientes, [empresa, dev], strict=False):
        client.force_login(usuario)
    barrera = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(_firmar_sincronizado, client, contrato.pk, barrera)
                   for client in clientes]
        respuestas = [future.result(timeout=30) for future in futures]
    assert [status for status, _ in respuestas] == [200, 200], respuestas
    contrato.refresh_from_db()
    proyecto.refresh_from_db()
    assert contrato.esta_firmado
    assert contrato.estado == 'firmado'
    assert contrato.fecha_firma_empresa is not None
    assert contrato.fecha_firma_desarrollador is not None
    assert contrato.hash_documento == contrato.calcular_hash_documento()
    assert contrato.contratacion_id is not None
    assert Contratacion.objects.filter(proyecto=proyecto).count() == 1
    assert proyecto.estado == 'en_desarrollo'


def test_fallo_de_auditoria_revierte_segunda_firma_y_efectos():
    empresa, proyecto, contratos = _escenario(1)
    contrato, dev = contratos[0]
    client = Client()
    client.force_login(empresa)
    url = reverse('firmar_contrato_digital', args=[contrato.pk])
    assert client.post(url, {'acepta_terminos': 'on'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code == 200
    contrato.refresh_from_db()
    hash_primera_firma = contrato.hash_contrato
    cantidad_notificaciones = Notificacion.objects.count()
    cantidad_logs = LogAuditoria.objects.count()
    client.force_login(dev)
    with patch('contrataciones.views.LogAuditoria.objects.create', side_effect=RuntimeError('Fallo auditoría RF')):
        response = client.post(url, {'acepta_terminos': 'on'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
    assert response.status_code == 400
    contrato.refresh_from_db()
    proyecto.refresh_from_db()
    contrato.postulacion.refresh_from_db()
    assert not contrato.firmado_desarrollador
    assert contrato.fecha_firma_desarrollador is None
    assert contrato.hash_contrato == hash_primera_firma
    assert contrato.contratacion_id is None
    assert contrato.postulacion.estado == 'en_negociacion'
    assert proyecto.estado == 'publicado'
    assert not Contratacion.objects.filter(proyecto=proyecto).exists()
    assert Notificacion.objects.count() == cantidad_notificaciones
    assert LogAuditoria.objects.count() == cantidad_logs
