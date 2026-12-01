"""Regresiones RF-N25 y RF-N10 en los endpoints administrativos."""
import json
from datetime import timedelta

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from logs.models import LogAuditoria
from notificaciones.models import Notificacion
from usuarios.models import ExcepcionFichaSena


@pytest.mark.parametrize('dias', [None, '', '   ', '0', '-1', 'abc', '1.5', '999999999999999999999'])
def test_alta_excepcion_exige_vigencia_positiva_representable(admin_client, desarrollador_user, dias):
    data = {
        'desarrollador_id': desarrollador_user.perfil_desarrollador.pk,
        'numero_ficha': '3000123',
        'justificacion': 'Autorización temporal de coordinación.',
    }
    if dias is not None:
        data['dias_vigencia'] = dias
    response = admin_client.post(reverse('admin_crear_excepcion_ficha_sena'), data)
    assert response.status_code == 302
    assert not ExcepcionFichaSena.objects.exists()
    assert not LogAuditoria.objects.filter(tabla_afectada='excepciones_ficha_sena').exists()
    assert any(msg.level == 40 for msg in get_messages(response.wsgi_request))


@pytest.mark.parametrize('dry_run', [None, '1'])
def test_purga_rechaza_dias_negativos_sin_borrar_ni_auditar(admin_client, admin_user, dry_run):
    notificacion = Notificacion.objects.create(
        usuario=admin_user, tipo='alerta', mensaje='Conservar', leida=True,
    )
    data = {'dias': '-1'}
    if dry_run is not None:
        data['dry_run'] = dry_run
    response = admin_client.post(reverse('admin_depurar_notificaciones'), data)
    assert response.status_code == 302
    assert Notificacion.objects.filter(pk=notificacion.pk).exists()
    assert not LogAuditoria.objects.filter(tabla_afectada='notificaciones').exists()
    assert any(msg.level == 40 for msg in get_messages(response.wsgi_request))


@pytest.mark.parametrize('dry_run', ['on', 'true', '1'])
def test_purga_dry_run_conserva_registros_y_audita_simulacion(admin_client, admin_user, dry_run):
    notificacion = Notificacion.objects.create(
        usuario=admin_user, tipo='alerta', mensaje='Antigua', leida=True,
    )
    Notificacion.objects.filter(pk=notificacion.pk).update(fecha=timezone.now() - timedelta(days=100))
    response = admin_client.post(reverse('admin_depurar_notificaciones'), {'dias': '90', 'dry_run': dry_run})
    assert response.status_code == 302
    assert Notificacion.objects.filter(pk=notificacion.pk).exists()
    log = LogAuditoria.objects.filter(tabla_afectada='notificaciones').latest('pk')
    assert 'simulación' in log.accion.lower()
    assert '1' in log.accion
    assert 'eliminadas' not in log.accion.lower()
    assert any('simulación' in str(msg).lower() for msg in get_messages(response.wsgi_request))


def test_purga_htmx_dry_run_con_no_leidas_y_error_negativo(admin_client, admin_user):
    notificacion = Notificacion.objects.create(
        usuario=admin_user, tipo='alerta', mensaje='No leída antigua', leida=False,
    )
    Notificacion.objects.filter(pk=notificacion.pk).update(fecha=timezone.now() - timedelta(days=100))
    response = admin_client.post(
        reverse('admin_depurar_notificaciones'),
        {'dias': '90', 'dry_run': '1', 'incluir_no_leidas': 'on'},
        HTTP_HX_REQUEST='true',
    )
    assert response.status_code == 200
    toast = json.loads(response['HX-Trigger'])['jobdevs:toast']
    assert 'Simulación: 1' in toast['mensaje']
    assert Notificacion.objects.filter(pk=notificacion.pk).exists()
    response = admin_client.post(
        reverse('admin_depurar_notificaciones'), {'dias': '-2'}, HTTP_HX_REQUEST='true',
    )
    assert response.status_code == 200
    assert json.loads(response['HX-Trigger'])['jobdevs:toast']['tipo'] == 'error'
    assert LogAuditoria.objects.filter(tabla_afectada='notificaciones').count() == 1


def test_alta_excepcion_temporal_limita_fecha_y_audita(admin_client, admin_user, desarrollador_user):
    antes = timezone.now()
    response = admin_client.post(reverse('admin_crear_excepcion_ficha_sena'), {
        'desarrollador_id': desarrollador_user.perfil_desarrollador.pk,
        'numero_ficha': ' 3000-123 ',
        'justificacion': 'Autorización temporal.',
        'dias_vigencia': '1',
    })
    assert response.status_code == 302
    excepcion = ExcepcionFichaSena.objects.get(numero_ficha='3000123')
    assert antes + timedelta(days=1) <= excepcion.fecha_expiracion <= timezone.now() + timedelta(days=1)
    assert excepcion.esta_vigente
    assert excepcion.autorizado_por == admin_user
    assert LogAuditoria.objects.filter(
        tabla_afectada='excepciones_ficha_sena', registro_id=excepcion.pk,
    ).exists()

