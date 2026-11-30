"""Unit tests for avances.services domain layer."""

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from avances.models import Avance
from avances.services import (
    hitos_pendientes_para_desarrollador,
    registrar_avance_proyecto,
    revisar_avance_empresa,
    validar_archivo_adjunto,
)
from contrataciones.models import Contratacion
from notificaciones.models import Notificacion
from proyectos.models import Entregable, Proyecto


class TestValidarArchivoAdjunto:
    def test_accepts_valid_pdf_and_rejects_spoofed_header(self):
        valid_pdf = SimpleUploadedFile('doc.pdf', b'%PDF-1.4\nbody', content_type='application/pdf')
        bad_pdf = SimpleUploadedFile('doc.pdf', b'NOTAPDF', content_type='application/pdf')

        assert validar_archivo_adjunto(None) is None
        assert validar_archivo_adjunto(valid_pdf) is None
        assert 'PDF válido' in validar_archivo_adjunto(bad_pdf)

    def test_rejects_disallowed_extension(self):
        exe = SimpleUploadedFile('run.exe', b'MZ', content_type='application/octet-stream')
        assert 'no permitido' in validar_archivo_adjunto(exe)


@pytest.mark.django_db
class TestAvancesServices:
    def test_registrar_avance_updates_deliverable_and_transitions_last_milestone(
        self, empresa_user, desarrollador_user
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto Servicio', estado=Proyecto.Estado.EN_DESARROLLO
        )
        Contratacion.objects.create(
            proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user
        )
        hito = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito único', estado=Entregable.Estado.PENDIENTE
        )

        assert list(hitos_pendientes_para_desarrollador(proyecto, desarrollador_user)) == [hito]

        avance, paso_revision = registrar_avance_proyecto(
            proyecto_id=proyecto.id,
            desarrollador=desarrollador_user,
            entregable=hito,
            descripcion='Entrega completada',
        )
        proyecto.refresh_from_db()
        hito.refresh_from_db()

        assert avance.estado == Avance.Estado.PENDIENTE
        assert hito.estado == Entregable.Estado.EN_REVISION
        assert proyecto.estado == Proyecto.Estado.EN_REVISION
        assert paso_revision is True
        assert Notificacion.objects.filter(
            usuario=empresa_user, proyecto=proyecto, tipo=Notificacion.Tipo.AVANCE
        ).exists()

    def test_revisar_avance_accept_and_reject_transitions(self, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto Revisión', estado=Proyecto.Estado.EN_DESARROLLO
        )
        Contratacion.objects.create(
            proyecto=proyecto, empresa=empresa_user, desarrollador=desarrollador_user
        )
        hito1 = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito 1', estado=Entregable.Estado.EN_REVISION
        )
        Entregable.objects.create(
            proyecto=proyecto, titulo='Hito 2', estado=Entregable.Estado.PENDIENTE
        )
        avance = Avance.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            entregable=hito1,
            descripcion='Entrega 1',
            estado=Avance.Estado.PENDIENTE,
        )

        updated, finalized = revisar_avance_empresa(
            avance.id, empresa_user, 'rechazar', comentario='Faltan pruebas'
        )
        hito1.refresh_from_db()
        assert updated.estado == Avance.Estado.RECHAZADO
        assert hito1.estado == Entregable.Estado.PENDIENTE
        assert finalized is False

        with pytest.raises(ValidationError, match='ya fue'):
            revisar_avance_empresa(avance.id, empresa_user, 'aceptar')
