from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from contrataciones.models import Contratacion
from proyectos.models import Proyecto

User = get_user_model()


def test_nueva_publicacion_visible_para_otro_desarrollador(auth_client, empresa_user, desarrollador_user):
    response = auth_client.post(reverse('crear_proyecto'), {
        'titulo': 'Publicacion visible de auditoria',
        'descripcion': 'Proyecto para verificar visibilidad',
        'tipo_solucion': 'sitio_web',
        'vacantes': '2',
        'fecha_cumplimiento': (timezone.localdate() + timedelta(days=30)).isoformat(),
    })
    assert response.status_code == 302
    proyecto = Proyecto.objects.get(titulo='Publicacion visible de auditoria', empresa=empresa_user)
    assert proyecto.estado == 'publicado'

    visitante = Client()
    visitante.force_login(desarrollador_user)
    catalogo = visitante.get(reverse('listar_proyectos'))
    assert catalogo.status_code == 200
    assert 'Publicacion visible de auditoria' in catalogo.content.decode()


@pytest.mark.parametrize('ruta', ['editar_proyecto', 'desactivar_proyecto'])
def test_empresa_no_puede_modificar_proyecto_ajeno(auth_client, empresa_user, ruta):
    otra_empresa = User.objects.create_user(username='empresa_ajena_rf2', email='ajena_rf2@example.test', rol='empresa')
    proyecto = Proyecto.objects.create(
        empresa=otra_empresa, titulo='Proyecto privado', descripcion='Sin cambios',
        tipo_solucion='sitio_web', estado='publicado',
    )
    response = auth_client.post(reverse(ruta, args=[proyecto.id]), {
        'titulo': 'Modificado', 'descripcion': 'Alterado', 'tipo_solucion': 'sitio_web',
        'prioridad': 'alta', 'vacantes': '2',
    })
    assert response.status_code == 404
    proyecto.refresh_from_db()
    assert proyecto.titulo == 'Proyecto privado'
    assert proyecto.descripcion == 'Sin cambios'
    assert proyecto.estado == 'publicado'


def test_con_contrato_activo_edicion_restringida_a_titulo_y_prioridad_y_retiro_bloqueado(
    auth_client, empresa_user, desarrollador_user
):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Proyecto contratado', descripcion='Condiciones originales',
        tipo_solucion='sitio_web', prioridad='media', estado='publicado', vacantes=1,
    )
    Contratacion.objects.create(
        proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user, estado='activa',
    )
    # Retiro directo sigue bloqueado con contrato activo (Decisión §9 / RF 2.2.3)
    resp_retiro = auth_client.post(reverse('desactivar_proyecto', args=[proyecto.id]))
    assert resp_retiro.status_code == 302
    proyecto.refresh_from_db()
    assert proyecto.estado == 'publicado'

    # Edición solo permite título y prioridad, nunca condiciones técnicas ni vacantes (Decisión §9 / RF 2.2.2)
    resp_edit = auth_client.post(reverse('editar_proyecto', args=[proyecto.id]), {
        'titulo': 'Modificado', 'descripcion': 'Alterado', 'tipo_solucion': 'aplicacion_movil',
        'prioridad': 'alta', 'vacantes': '2',
    })
    assert resp_edit.status_code == 302
    proyecto.refresh_from_db()
    assert proyecto.titulo == 'Modificado'
    assert proyecto.prioridad == 'alta'
    assert proyecto.descripcion == 'Condiciones originales'
    assert proyecto.tipo_solucion == 'sitio_web'
    assert proyecto.estado == 'publicado'
    assert proyecto.vacantes == 1
