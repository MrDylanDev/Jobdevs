"""Edición de vacantes vs. nuevas negociaciones: concurrencia real sobre PostgreSQL."""
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, connections, transaction

from postulaciones.models import Postulacion
from proyectos.models import CategoriaSolucion, Proyecto
from proyectos.services import ErrorProyectoInvalido, actualizar_proyecto

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requiere bloqueos reales de PostgreSQL'),
]
User = get_user_model()


def _reducir_vacantes(proyecto_id, vacantes):
    close_old_connections()
    try:
        proyecto = Proyecto.objects.get(pk=proyecto_id)
        datos = {
            'titulo': proyecto.titulo, 'descripcion': proyecto.descripcion,
            'tipo_solucion': 'sitio_web', 'vacantes': str(vacantes), 'modalidad': 'remoto',
        }
        try:
            actualizar_proyecto(proyecto, datos, CategoriaSolucion.objects.all())
        except ErrorProyectoInvalido as exc:
            return str(exc)
        return None
    finally:
        connections.close_all()


def test_reducir_vacantes_espera_a_la_negociacion_que_se_esta_abriendo():
    empresa = User.objects.create_user(
        username='ce_emp', email='ce_emp@example.test', nombre='CE Emp',
        rol='empresa', estado='activo', password='TestPass123!')
    proyecto = Proyecto.objects.create(
        empresa=empresa, titulo='Edicion concurrente', descripcion='D',
        tipo_solucion='sitio_web', estado='publicado', vacantes=3)
    devs = [
        User.objects.create_user(
            username=f'ce_dev{i}', email=f'ce_dev{i}@example.test', nombre=f'CE Dev {i}',
            rol='desarrollador', estado='activo', password='TestPass123!')
        for i in range(2)
    ]
    postulaciones = [Postulacion.objects.create(proyecto=proyecto, desarrollador=d, estado='pendiente')
                     for d in devs]

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            # Igual que iniciar_negociacion_service: el proyecto se bloquea antes de contar cupos.
            Proyecto.objects.select_for_update().get(pk=proyecto.pk)
            futuro = executor.submit(_reducir_vacantes, proyecto.pk, 1)
            time.sleep(1.5)  # la edición ya habría contado cupos si no esperara el lock
            Postulacion.objects.filter(pk__in=[p.pk for p in postulaciones]).update(estado='en_negociacion')
        error = futuro.result(timeout=30)

    proyecto.refresh_from_db()
    assert error is not None and 'comprometida' in error, error
    assert proyecto.vacantes == 3
