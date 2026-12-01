"""Regresión de validación de fechas en auditoría y reportes."""
import csv
import io
from datetime import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from logs.models import LogAuditoria

ENDPOINTS = [
    ('api_auditoria', {}),
    ('api_auditoria', {'export': 'csv'}),
    ('historial_actividad', {}),
    ('reporte_auditoria_csv', {}),
    ('reporte_proyectos_csv', {}),
    ('reporte_aprendices_csv', {}),
    ('reporte_empresas_csv', {}),
]


def parametros(nombre, desde, hasta, extra):
    claves = ('desde', 'hasta') if nombre == 'historial_actividad' else ('fecha_desde', 'fecha_hasta')
    return dict(zip(claves, (desde, hasta), strict=False), **extra)


@pytest.mark.parametrize('nombre,extra', ENDPOINTS)
@pytest.mark.parametrize('desde,hasta', [
    ('no-es-fecha', ''), ('', '28/02/2024'),
    ('2024-02-30', ''), ('', '2023-02-29'),
    ('2024-03-01', '2024-02-29'),
])
def test_fechas_invalidas_responden_400_sin_generar_auditoria(admin_client, nombre, extra, desde, hasta):
    antes = LogAuditoria.objects.count()
    response = admin_client.get(reverse(nombre), parametros(nombre, desde, hasta, extra))
    assert response.status_code == 400
    assert response['Content-Type'] == 'application/json'
    assert response.json()['error']
    assert LogAuditoria.objects.count() == antes


@pytest.mark.parametrize('nombre,extra', ENDPOINTS)
@pytest.mark.parametrize('cliente', ['client', 'auth_client', 'dev_client'])
def test_permisos_se_aplican_antes_de_validar_fechas(request, nombre, extra, cliente):
    antes = LogAuditoria.objects.count()
    response = request.getfixturevalue(cliente).get(
        reverse(nombre), parametros(nombre, '2024-02-30', '', extra),
    )
    esperado = 302 if cliente == 'client' or nombre.startswith('reporte_') else 403
    assert response.status_code == esperado
    assert LogAuditoria.objects.count() == antes


@pytest.mark.parametrize('nombre,extra', ENDPOINTS)
@pytest.mark.parametrize('desde,hasta', [('', ''), ('2024-02-29', ''), ('', '2024-02-29'), ('2024-02-29', '2024-02-29')])
def test_fechas_validas_y_limites_opcionales_conservan_formato(admin_client, nombre, extra, desde, hasta):
    from unittest.mock import patch
    with patch('django.utils.timezone.now', return_value=timezone.make_aware(datetime(2024, 2, 29, 12))):
        log = LogAuditoria.objects.create(accion='Evento de frontera', tabla_afectada='prueba_fechas')
    response = admin_client.get(reverse(nombre), parametros(nombre, desde, hasta, extra))
    assert response.status_code == 200
    if nombre == 'api_auditoria' and not extra:
        data = response.json()
        assert set(data) == {'total', 'total_pages', 'page', 'tablas', 'logs'}
        assert log.pk in [fila['id'] for fila in data['logs']]
    elif nombre == 'historial_actividad':
        assert set(response.json()) == {'total', 'resultados'}
        assert log.pk in [fila['id'] for fila in response.json()['resultados']]
    else:
        assert response['Content-Type'] == 'text/csv; charset=utf-8'
        assert 'attachment;' in response['Content-Disposition']
        assert response.content.startswith(b'\xef\xbb\xbf')
        filas = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
        assert filas[0]
        if nombre in ('api_auditoria', 'reporte_auditoria_csv'):
            assert filas[0] == ['ID', 'Usuario', 'Acción', 'Tabla', 'Registro ID', 'Valor Anterior', 'Valor Nuevo', 'Fecha y Hora']
            assert str(log.pk) in [fila[0] for fila in filas[1:]]
