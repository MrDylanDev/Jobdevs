"""Línea temporal inicial, conservación e idempotencia de la continuación."""
import pytest
from django.urls import reverse
from django.utils import timezone

from contrataciones.models import Contratacion
from notificaciones.models import Notificacion
from proyectos.models import Entregable, Equipo, HistorialEstadoProyecto, Proyecto

pytestmark = pytest.mark.django_db


def test_sucesor_registra_inicio_con_actor_sin_mutar_original(client, admin_user, empresa_user, desarrollador_user):
    original = Proyecto.objects.create(
        empresa=empresa_user, titulo='Original cerrado', descripcion='Historia',
        tipo_solucion='sitio_web', estado='finalizado',
    )
    contrato = Contratacion.objects.create(
        proyecto=original, empresa=empresa_user, desarrollador=desarrollador_user,
        estado='finalizada',
    )
    equipo = Equipo.objects.create(proyecto=original, nombre='Equipo histórico')
    equipo.miembros.add(desarrollador_user)
    Entregable.objects.create(proyecto=original, equipo=equipo, titulo='Hito histórico', estado='completado')
    HistorialEstadoProyecto.objects.create(
        proyecto=original, estado_anterior='en_revision', estado_nuevo='finalizado',
        cambiado_por=empresa_user,
    )
    antes = {
        'proyecto': list(Proyecto.objects.filter(pk=original.pk).values()),
        'contrato': list(Contratacion.objects.filter(pk=contrato.pk).values()),
        'hitos': list(original.entregables.values()),
        'equipos': list(original.equipos.values()),
        'miembros': list(equipo.miembros.values_list('pk', flat=True)),
        'historial': list(original.historial_estados.values()),
    }
    client.force_login(admin_user)
    inicio = timezone.now()
    url = reverse('admin_reactivar_proyecto', args=[original.pk])
    assert client.post(url).status_code == 302
    sucesor = original.proyectos_sucesores.get()
    registro, = sucesor.historial_estados.all()
    assert (registro.estado_anterior, registro.estado_nuevo, registro.cambiado_por_id) == (
        None, 'publicado', admin_user.pk,
    )
    assert inicio <= registro.fecha <= timezone.now()
    assert sucesor.estado == 'publicado'
    assert not sucesor.contrataciones.exists()
    assert not sucesor.entregables.exists()
    assert not sucesor.equipos.exists()
    assert {
        'proyecto': list(Proyecto.objects.filter(pk=original.pk).values()),
        'contrato': list(Contratacion.objects.filter(pk=contrato.pk).values()),
        'hitos': list(original.entregables.values()),
        'equipos': list(original.equipos.values()),
        'miembros': list(equipo.miembros.values_list('pk', flat=True)),
        'historial': list(original.historial_estados.values()),
    } == antes
    notificaciones = list(Notificacion.objects.filter(proyecto=sucesor).values())
    assert client.post(url).status_code == 302
    assert original.proyectos_sucesores.count() == 1
    assert list(sucesor.historial_estados.values_list('pk', flat=True)) == [registro.pk]
    assert list(Notificacion.objects.filter(proyecto=sucesor).values()) == notificaciones
