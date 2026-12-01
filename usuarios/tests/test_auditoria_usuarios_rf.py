import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import Client
from django.urls import reverse

from proyectos.models import Proyecto

User = get_user_model()


def test_actualizacion_invalida_no_cierra_sesion(admin_client, empresa_user):
    sesion_empresa = Client()
    sesion_empresa.force_login(empresa_user)
    clave = sesion_empresa.session.session_key

    response = admin_client.put(
        reverse('api_actualizar_usuario', args=[empresa_user.id]),
        data=json.dumps({'estado': 'suspendido', 'identificacion': 'incorrecta'}),
        content_type='application/json',
    )

    assert response.status_code == 400
    empresa_user.refresh_from_db()
    assert empresa_user.estado == 'activo'
    assert Session.objects.filter(session_key=clave).exists()
    assert sesion_empresa.get(reverse('api_sesion')).status_code == 200


@pytest.mark.parametrize('ruta', ['individual', 'api', 'masiva'])
def test_suspension_invalida_sesiones_solo_del_usuario(admin_client, empresa_user, desarrollador_user, ruta):
    clientes = [Client(), Client()]
    for cliente in clientes:
        cliente.force_login(empresa_user)
    otra_sesion = Client()
    otra_sesion.force_login(desarrollador_user)
    claves = [cliente.session.session_key for cliente in clientes]
    otra_clave = otra_sesion.session.session_key

    if ruta == 'individual':
        response = admin_client.post(reverse('admin_toggle_usuario', args=[empresa_user.id]))
        assert response.status_code == 302
    elif ruta == 'api':
        response = admin_client.put(
            reverse('api_actualizar_usuario', args=[empresa_user.id]),
            data=json.dumps({'estado': 'suspendido'}), content_type='application/json',
        )
        assert response.status_code == 200
    else:
        response = admin_client.post(
            reverse('api_bulk_toggle'), data=json.dumps({'ids': [empresa_user.id], 'action': 'suspend'}),
            content_type='application/json',
        )
        assert response.status_code == 200

    empresa_user.refresh_from_db()
    assert not empresa_user.is_active
    assert not Session.objects.filter(session_key__in=claves).exists()
    assert Session.objects.filter(session_key=otra_clave).exists()
    for cliente in clientes:
        assert cliente.get(reverse('api_sesion')).status_code == 401
    assert otra_sesion.get(reverse('api_sesion')).status_code == 200


def test_dashboard_empresa_no_muestra_proyectos_ajenos(auth_client, empresa_user):
    otra = User.objects.create_user(username='empresa_ajena', email='ajena@example.test', rol='empresa')
    Proyecto.objects.create(empresa=empresa_user, titulo='Proyecto propio centinela', descripcion='Propio', tipo_solucion='sitio_web', estado='publicado')
    Proyecto.objects.create(empresa=otra, titulo='Proyecto ajeno centinela', descripcion='Ajeno', tipo_solucion='sitio_web', estado='publicado')

    response = auth_client.get(reverse('dashboard_empresa'))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'Proyecto propio centinela' in html
    assert 'Proyecto ajeno centinela' not in html


def test_editar_perfil_empresa_persiste_sin_cambiar_email(auth_client, empresa_user, desarrollador_user):
    email_original = empresa_user.email
    response = auth_client.post(reverse('editar_perfil'), {
        'nombre_empresa': 'Empresa Actualizada', 'sector': 'Tecnología',
        'telefono': '3001234567', 'ciudad': 'Bogotá',
        'descripcion': 'Descripción actualizada', 'stack_interes': 'Python',
        'email': 'no-autorizado@example.test',
    })
    assert response.status_code == 302
    empresa_user.refresh_from_db()
    perfil = empresa_user.perfil_empresa
    assert perfil.nombre_empresa == 'Empresa Actualizada'
    assert perfil.descripcion == 'Descripción actualizada'
    assert perfil.ciudad == 'Bogotá'
    assert empresa_user.email == email_original
    visitante = Client()
    visitante.force_login(desarrollador_user)
    detalle = visitante.get(reverse('detalle_empresa', args=[empresa_user.id]))
    assert detalle.status_code == 200
    assert 'Descripción actualizada' in detalle.content.decode()


def test_desarrollador_actualiza_perfil_sin_modificar_datos_verificados(dev_client, desarrollador_user):
    perfil = desarrollador_user.perfil_desarrollador
    perfil.ficha = '2670123'
    perfil.programa_formacion = 'ADSO'
    perfil.save()
    email_original = desarrollador_user.email

    response = dev_client.post(reverse('dashboard_desarrollador'), {
        'accion': 'perfil', 'telefono': '3001234567',
        'habilidades': 'Python y Django', 'ficha': '9999999',
        'programa_formacion': 'Otro programa', 'email': 'otro@example.test',
    })

    assert response.status_code == 302
    perfil.refresh_from_db()
    desarrollador_user.refresh_from_db()
    assert perfil.telefono == '3001234567'
    assert perfil.habilidades == 'Python y Django'
    assert perfil.ficha == '2670123'
    assert perfil.programa_formacion == 'ADSO'
    assert desarrollador_user.email == email_original
