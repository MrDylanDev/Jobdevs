"""Regression tests ensuring all Celery tasks define resilience limits and acks_late."""

import pytest

from notificaciones.tasks import (
    enviar_avisos_cumplimiento_task,
    enviar_email_transaccional_task,
    purgar_notificaciones_antiguas_task,
)
from postulaciones.tasks import expirar_negociaciones_vencidas_task
from usuarios.tasks import (
    analizar_documento_soporte_task,
    depurar_cuentas_sin_verificar_task,
)

ALL_TASKS = [
    analizar_documento_soporte_task,
    depurar_cuentas_sin_verificar_task,
    expirar_negociaciones_vencidas_task,
    enviar_email_transaccional_task,
    purgar_notificaciones_antiguas_task,
    enviar_avisos_cumplimiento_task,
]


@pytest.mark.parametrize('task', ALL_TASKS, ids=lambda t: t.name)
def test_celery_task_has_acks_late_and_time_limits(task):
    assert task.acks_late is True
    assert isinstance(task.soft_time_limit, int) and task.soft_time_limit > 0
    assert isinstance(task.time_limit, int) and task.time_limit > task.soft_time_limit
