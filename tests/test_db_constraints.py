"""Database-level integrity constraint tests (CheckConstraint & partial UniqueConstraint)."""

from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction

from avances.models import Avance
from contrataciones.models import Contratacion
from disputas.models import Disputa
from proyectos.models import Entregable, Proyecto, Valoracion
from usuarios.models import PerfilDesarrollador, Usuario


@pytest.mark.django_db
class TestDatabaseConstraints:
    def test_only_one_active_dispute_per_contract(self, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Disputa Unique', estado=Proyecto.Estado.EN_DESARROLLO
        )
        contrato = Contratacion.objects.create(
            proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user
        )
        Disputa.objects.create(
            proyecto=proyecto,
            contratacion=contrato,
            iniciado_por=desarrollador_user,
            motivo='Primera disputa',
            estado=Disputa.Estado.ABIERTA,
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            Disputa.objects.create(
                proyecto=proyecto,
                contratacion=contrato,
                iniciado_por=empresa_user,
                motivo='Segunda disputa simultánea',
                estado=Disputa.Estado.EN_MEDIACION,
            )

    def test_valoracion_puntuacion_must_be_between_1_and_5(self, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Val Check', estado=Proyecto.Estado.FINALIZADO
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            Valoracion.objects.bulk_create([
                Valoracion(
                    proyecto=proyecto,
                    empresa=empresa_user,
                    desarrollador=desarrollador_user,
                    rol_evaluador='empresa',
                    puntuacion=6,
                )
            ])

    def test_proyecto_vacantes_must_be_positive(self, empresa_user):
        with pytest.raises(IntegrityError), transaction.atomic():
            Proyecto.objects.create(empresa=empresa_user, titulo='Sin cupos', vacantes=0)

    def test_usuario_intentos_fallidos_non_negative(self, desarrollador_user):
        with pytest.raises(IntegrityError), transaction.atomic():
            Usuario.objects.filter(pk=desarrollador_user.pk).update(intentos_fallidos=-1)

    def test_perfil_dev_calificacion_between_0_and_5(self, desarrollador_user):
        perfil = PerfilDesarrollador.objects.get(usuario=desarrollador_user)
        with pytest.raises(IntegrityError), transaction.atomic():
            PerfilDesarrollador.objects.filter(pk=perfil.pk).update(
                calificacion_promedio=Decimal('5.50')
            )

    def test_only_one_pending_avance_per_deliverable(self, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Avance Unique', estado=Proyecto.Estado.EN_DESARROLLO
        )
        hito = Entregable.objects.create(proyecto=proyecto, titulo='Hito 1')
        Avance.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            entregable=hito,
            descripcion='Primero',
            estado=Avance.Estado.PENDIENTE,
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            Avance.objects.create(
                proyecto=proyecto,
                desarrollador=desarrollador_user,
                entregable=hito,
                descripcion='Duplicado pendiente',
                estado=Avance.Estado.PENDIENTE,
            )
