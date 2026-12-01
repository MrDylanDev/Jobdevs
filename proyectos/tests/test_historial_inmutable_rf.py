"""RF-N29: la inmutabilidad también rige para operaciones ORM masivas."""

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.test import RequestFactory

from proyectos.admin import HistorialEstadoProyectoAdmin
from proyectos.models import HistorialEstadoProyecto, Proyecto


@pytest.fixture
def entrada_historial(empresa_user):
    proyecto = Proyecto.objects.create(
        empresa=empresa_user, titulo='Historia inmutable', descripcion='D',
        tipo_solucion='sitio_web', estado='en_desarrollo',
    )
    proyecto.registrar_cambio_estado('en_desarrollo', empresa_user, estado_anterior='publicado')
    return proyecto.historial_estados.get()


@pytest.mark.parametrize('operacion', ['update', 'delete', 'bulk_update', 'upsert', 'reemplazar_pk'])
def test_historial_existente_no_se_muta_por_orm(entrada_historial, operacion):
    entrada = entrada_historial
    original = (entrada.proyecto_id, entrada.estado_anterior, entrada.estado_nuevo, entrada.cambiado_por_id, entrada.fecha)
    with pytest.raises(ValidationError):
        if operacion == 'update':
            HistorialEstadoProyecto.objects.filter(pk=entrada.pk).update(estado_nuevo='finalizado')
        elif operacion == 'delete':
            entrada.proyecto.historial_estados.all().delete()
        elif operacion == 'bulk_update':
            entrada.estado_nuevo = 'finalizado'
            HistorialEstadoProyecto.objects.bulk_update([entrada], ['estado_nuevo'])
        elif operacion == 'upsert':
            HistorialEstadoProyecto.objects.bulk_create([
                HistorialEstadoProyecto(pk=entrada.pk, proyecto=entrada.proyecto, estado_nuevo='finalizado'),
            ], update_conflicts=True, update_fields=['estado_nuevo'], unique_fields=['id'])
        else:
            HistorialEstadoProyecto(
                pk=entrada.pk, proyecto=entrada.proyecto, estado_nuevo='finalizado', fecha=entrada.fecha,
            ).save()
    entrada.refresh_from_db()
    assert (entrada.proyecto_id, entrada.estado_anterior, entrada.estado_nuevo, entrada.cambiado_por_id, entrada.fecha) == original


def test_historial_permanece_consultable_y_admite_nuevas_transiciones(entrada_historial, empresa_user):
    proyecto = entrada_historial.proyecto
    proyecto.registrar_cambio_estado('en_revision', empresa_user, estado_anterior='en_desarrollo')
    entradas = list(proyecto.historial_estados.order_by('fecha', 'pk'))
    assert len(entradas) == 2
    assert [e.estado_nuevo for e in entradas] == ['en_desarrollo', 'en_revision']
    assert all(e.cambiado_por == empresa_user and e.fecha is not None for e in entradas)


def test_admin_historial_es_solo_consulta(entrada_historial, admin_user):
    model_admin = HistorialEstadoProyectoAdmin(HistorialEstadoProyecto, admin.site)
    request = RequestFactory().get('/django-admin/proyectos/historialestadoproyecto/')
    request.user = admin_user
    assert model_admin.has_view_permission(request, entrada_historial)
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request, entrada_historial)
    assert not model_admin.has_delete_permission(request, entrada_historial)
    assert 'delete_selected' not in model_admin.get_actions(request)
