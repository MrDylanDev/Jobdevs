"""Evidencia focalizada para cerrar criterios documentales RF 1.*."""
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from usuarios.forms import RegistroUsuarioForm
from usuarios.models import PerfilDesarrollador, PerfilEmpresa, Usuario


@pytest.mark.parametrize('rol', ['empresa', 'desarrollador'])
def test_registro_save_repetido_no_duplica_perfil(rol):
    form = RegistroUsuarioForm(data={
        'nombre': 'Registro Idempotente', 'tipo_documento': 'cedula',
        'identificacion': '1234567898', 'email': 'idempotente@example.test',
        'fecha_nacimiento': '2000-01-01', 'rol': rol,
        'password1': 'AuditSeguro123!', 'password2': 'AuditSeguro123!',
        'acepta_terminos': 'on', 'habilidades': 'Python',
        'programa_formacion': 'ADSO', 'ficha': '9999999',
        'sector': 'Tecnología', 'ciudad': 'Bogotá',
    })
    assert form.is_valid(), form.errors
    usuario = form.save()
    modelo = PerfilEmpresa if rol == 'empresa' else PerfilDesarrollador
    primer_id = modelo.objects.get(usuario=usuario).pk
    repetido = form.save()
    assert repetido.pk == usuario.pk
    assert modelo.objects.filter(usuario=usuario).count() == 1
    perfil = modelo.objects.get(usuario=usuario)
    assert perfil.pk == primer_id
    if rol == 'desarrollador':
        assert (perfil.habilidades, perfil.programa_formacion, perfil.ficha) == ('Python', 'ADSO', '9999999')
    else:
        assert (perfil.nombre_empresa, perfil.sector, perfil.ciudad) == ('Registro Idempotente', 'Tecnología', 'Bogotá')


@pytest.mark.parametrize('operacion', ['save', 'save_update_fields', 'queryset_update'])
def test_rol_sincroniza_superusuario_al_promover_y_degradar(desarrollador_user, operacion):
    usuario = desarrollador_user
    for rol, esperado in [('administrador', True), ('empresa', False)]:
        if operacion == 'queryset_update':
            Usuario.objects.filter(pk=usuario.pk).update(rol=rol)
        else:
            usuario.rol = rol
            usuario.save(**({'update_fields': ['rol']} if operacion == 'save_update_fields' else {}))
        usuario.refresh_from_db()
        assert usuario.rol == rol
        assert usuario.is_superuser is esperado
        assert usuario.is_staff is esperado


def test_api_promocion_sincroniza_superusuario(admin_client, desarrollador_user):
    response = admin_client.put(
        reverse('api_actualizar_usuario', args=[desarrollador_user.pk]),
        {'rol': 'administrador'}, content_type='application/json',
    )
    assert response.status_code == 200
    desarrollador_user.refresh_from_db()
    assert desarrollador_user.rol == 'administrador'
    assert desarrollador_user.is_superuser is True


def test_admin_raiz_redirige_al_panel_personalizado(admin_client):
    response = admin_client.get('/admin/')
    assert response.status_code == 302
    assert response.url == reverse('dashboard_admin')


def test_perfil_empresa_guarda_telefono_y_muestra_ciudad_publica(auth_client, empresa_user):
    PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
    email = empresa_user.email
    response = auth_client.post(reverse('editar_perfil'), {
        'nombre_empresa': 'Empresa Teléfono', 'telefono': '3009876543',
        'ciudad': 'Medellín', 'descripcion': 'Descripción visible',
        'email': 'no-cambiar@example.test',
    })
    assert response.status_code == 302
    perfil = PerfilEmpresa.objects.get(usuario=empresa_user)
    empresa_user.refresh_from_db()
    assert perfil.telefono == '3009876543'
    assert perfil.ciudad == 'Medellín'
    assert empresa_user.email == email
    publico = auth_client.get(reverse('detalle_empresa', args=[empresa_user.pk]))
    assert publico.status_code == 200
    assert 'Descripción visible' in publico.content.decode()
    assert 'Medellín' in publico.content.decode()


def test_perfil_desarrollador_persiste_avatar_habilidades_y_telefono(dev_client, desarrollador_user, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    imagen = io.BytesIO()
    Image.new('RGB', (2, 2), 'blue').save(imagen, format='PNG')
    contenido = imagen.getvalue()
    avatar = SimpleUploadedFile('avatar.png', contenido, content_type='image/png')
    response = dev_client.post(reverse('editar_perfil'), {
        'foto_perfil': avatar, 'telefono': '3001234567',
        'habilidades': 'Django y PostgreSQL', 'portafolio_url': 'https://example.test/perfil',
    })
    assert response.status_code == 302
    perfil = PerfilDesarrollador.objects.get(usuario=desarrollador_user)
    assert perfil.telefono == '3001234567'
    assert perfil.habilidades == 'Django y PostgreSQL'
    assert perfil.foto_perfil.name.endswith('.png')
    with perfil.foto_perfil.open('rb') as archivo:
        assert archivo.read() == contenido
