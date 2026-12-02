"""Contrato del contexto de dashboard_admin (golden normalizado por etiqueta)."""

import datetime
import json

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from logs.services import registrar_auditoria
from postulaciones.models import Postulacion
from proyectos.models import Proyecto, Valoracion
from usuarios.tests.contexto_dashboard import (
    Etiquetas,
    capturar_contexto,
    comparar_con_golden,
    normalizar,
)

User = get_user_model()
VISTA = 'usuarios.views.admin_dashboard'
PASADO = datetime.date(2020, 1, 1)


def _escenario(empresa, dev):
    dev2 = User.objects.create_user(
        username='adm_dev2', email='adm_dev2@test.jobdevs', nombre='Dev Bajo',
        rol='desarrollador', estado='activo', password='TestPass123!',
    )
    empresa2 = User.objects.create_user(
        username='adm_emp2', email='adm_emp2@test.jobdevs', nombre='Empresa Baja',
        rol='empresa', estado='suspendido', password='TestPass123!',
    )

    def proy(titulo, estado, due, **extra):
        return Proyecto.objects.create(
            empresa=due, titulo=titulo, descripcion='D', tipo_solucion='sitio_web',
            estado=estado, vacantes=2, **extra,
        )

    publicado = proy('Adm publicado', 'publicado', empresa)
    proy('Adm vencido', 'en_desarrollo', empresa, fecha_cumplimiento=PASADO)
    fin1 = proy('Adm fin 1', 'finalizado', empresa)
    fin2 = proy('Adm fin 2', 'finalizado', empresa)
    fin3 = proy('Adm fin 3', 'finalizado', empresa2)
    Valoracion.objects.create(proyecto=fin1, empresa=empresa, desarrollador=dev,
                              rol_evaluador='empresa', puntuacion=5, comentario='Excelente trabajo')
    Valoracion.objects.create(proyecto=fin2, empresa=empresa, desarrollador=dev2,
                              rol_evaluador='empresa', puntuacion=2, comentario='Mejorable bastante')
    Valoracion.objects.create(proyecto=fin1, empresa=empresa, desarrollador=dev,
                              rol_evaluador='desarrollador', puntuacion=5, comentario='Buena empresa')
    Valoracion.objects.create(proyecto=fin3, empresa=empresa2, desarrollador=dev,
                              rol_evaluador='desarrollador', puntuacion=2, comentario='Poco clara')
    Postulacion.objects.create(proyecto=publicado, desarrollador=dev, estado='pendiente')
    registrar_auditoria(usuario=empresa, accion='Accion A', tabla_afectada='tabla_a', registro_id=1)
    registrar_auditoria(usuario=dev, accion='Accion B', tabla_afectada='tabla_b', registro_id=2)


def _sin_ids(capturado, etiquetas):
    """Reemplaza los pks incrustados en tuplas por etiquetas y descarta ids de log."""
    contexto = dict(capturado)
    usuario = lambda pk: etiquetas.id('usuario', pk)  # noqa: E731
    contexto['logs_auditoria'] = [row[1:] for row in capturado['logs_auditoria']]
    for clave in ('ranking_talento', 'ranking_bajo'):
        contexto[clave] = [(*r[:3], usuario(r[3]), r[4]) for r in capturado[clave]]
    for clave in ('ranking_empresas', 'ranking_empresas_bajo'):
        contexto[clave] = [(*r[:4], usuario(r[4]), r[5]) for r in capturado[clave]]
    tendencia = json.loads(capturado['tendencia_mensual_json'])
    contexto['tendencia_mensual_json'] = {
        'meses': len(tendencia),
        'usuarios': sum(m['usuarios'] for m in tendencia),
        'proyectos': sum(m['proyectos'] for m in tendencia),
    }
    return contexto


@pytest.fixture
def contexto_admin(monkeypatch, admin_client, empresa_user, desarrollador_user):
    _escenario(empresa_user, desarrollador_user)
    etiquetas = Etiquetas()
    for usuario in User.objects.all():
        etiquetas.poner(usuario, usuario.username)
    capturado = capturar_contexto(monkeypatch, VISTA)
    # Las secciones ya viven en admin_sections y no forman parte de este refactor.
    for nombre in ('_contexto_sec_verificaciones', '_contexto_sec_proyectos', '_contexto_sec_chat_config'):
        monkeypatch.setattr(f'{VISTA}.{nombre}', lambda *a, **k: {})
    return capturado, etiquetas, admin_client


def test_contexto_del_dashboard_admin_coincide_con_el_golden(contexto_admin):
    capturado, etiquetas, cliente = contexto_admin
    assert cliente.get(reverse('dashboard_admin')).status_code == 200
    comparar_con_golden('dashboard_admin_contexto', normalizar(_sin_ids(capturado, etiquetas), etiquetas))


def test_filtros_de_usuarios_por_rol_estado_y_texto(contexto_admin):
    capturado, _, cliente = contexto_admin
    cliente.get(reverse('dashboard_admin') + '?user_rol=empresa&user_estado=suspendido')
    assert [u.username for u in capturado['usuarios_todos']] == ['adm_emp2']
    capturado.clear()
    cliente.get(reverse('dashboard_admin') + '?user_q=adm_dev2')
    assert [u.username for u in capturado['usuarios_todos']] == ['adm_dev2']
    assert capturado['user_q'] == 'adm_dev2'


def test_filtro_de_fechas_y_valores_invalidos(contexto_admin):
    capturado, _, cliente = contexto_admin
    cliente.get(reverse('dashboard_admin') + '?fecha_desde=2999-01-01')
    assert capturado['usuarios_todos'].paginator.count == 0
    capturado.clear()
    cliente.get(reverse('dashboard_admin') + '?fecha_desde=no-es-fecha&fecha_hasta=tampoco')
    assert capturado['usuarios_todos'].paginator.count > 0
