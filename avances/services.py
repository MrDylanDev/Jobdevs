"""Domain services for project milestone advances and company review workflows."""

from __future__ import annotations

import os
import zipfile
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from PIL import Image

from contrataciones.models import Contratacion
from notificaciones.models import Notificacion
from notificaciones.services import notificar_usuario
from proyectos.models import Entregable, Proyecto

from .models import Avance

EXTENSIONES_PERMITIDAS = {'.pdf', '.zip', '.png', '.jpg', '.jpeg'}
MAX_AVANCE_BYTES = 10 * 1024 * 1024  # 10 MB

# SCRUM-220: solo se revisan avances mientras el proyecto siga activo
ESTADOS_PROYECTO_REVISABLES = (
    Proyecto.Estado.EN_DESARROLLO,
    Proyecto.Estado.EN_REVISION,
)


def validar_archivo_adjunto(archivo: Any) -> str | None:
    """Validate size, extension, magic bytes, and structural integrity of an attachment."""
    if not archivo:
        return None
    if archivo.size > MAX_AVANCE_BYTES:
        return "El archivo adjunto no puede superar los 10 MB."

    _, ext = os.path.splitext(archivo.name.lower())
    if ext not in EXTENSIONES_PERMITIDAS:
        return (
            f"Tipo de archivo no permitido ({ext}). "
            "Solo se admiten archivos PDF, ZIP, PNG y JPG."
        )

    cabecera = archivo.read(16)
    archivo.seek(0)

    if ext == '.pdf':
        if not cabecera.startswith(b'%PDF-'):
            return "El archivo no es un documento PDF válido."
    elif ext == '.zip':
        if not (cabecera.startswith(b'PK\x03\x04') or cabecera.startswith(b'PK\x05\x06')):
            return "El archivo no es un archivo ZIP válido."
        if not zipfile.is_zipfile(archivo):
            return "El archivo no es un archivo ZIP válido o está dañado."
        archivo.seek(0)
    elif ext in ('.png', '.jpg', '.jpeg'):
        if ext == '.png' and not cabecera.startswith(b'\x89PNG\r\n\x1a\n'):
            return "El archivo no es una imagen PNG válida."
        if ext in ('.jpg', '.jpeg') and not cabecera.startswith(b'\xff\xd8\xff'):
            return "El archivo no es una imagen JPG válida."
        try:
            with Image.open(archivo) as img:
                img.verify()
        except (OSError, SyntaxError, ValueError):
            return f"El archivo no es una imagen {ext[1:].upper()} válida o está dañada."
        finally:
            archivo.seek(0)

    return None


def hitos_pendientes_para_desarrollador(
    proyecto: Proyecto,
    desarrollador: Any,
) -> QuerySet[Entregable]:
    """Return pending deliverables available to a developer (assigned directly, team, or general)."""
    return Entregable.objects.filter(
        Q(proyecto=proyecto)
        & Q(estado=Entregable.Estado.PENDIENTE)
        & (
            Q(desarrollador=desarrollador)
            | (
                Q(desarrollador__isnull=True)
                & (Q(equipo__miembros=desarrollador) | Q(equipo__isnull=True))
            )
        )
    ).distinct()


@transaction.atomic
def registrar_avance_proyecto(
    proyecto_id: int,
    desarrollador: Any,
    entregable: Entregable,
    descripcion: str,
    archivo_url: str | None = None,
    archivo_adjunto: Any = None,
    archivo_r2_key: str = '',
) -> tuple[Avance, bool]:
    """Atomically register an advance, update deliverable state, notify company, and transition project.

    Returns ``(avance, paso_a_revision_final)``.
    """
    proyecto = Proyecto.objects.select_for_update().get(id=proyecto_id)
    # M-03: orden de bloqueo Proyecto -> Entregable. of=('self',) evita FOR UPDATE sobre el
    # lado nullable del LEFT JOIN (equipo es opcional).
    entregable = (
        Entregable.objects.select_for_update(of=('self',))
        .select_related('equipo')
        .filter(id=entregable.id, proyecto=proyecto)
        .first()
    )
    if entregable is None:
        raise ValidationError("El hito ya no existe en este proyecto.")
    if not Contratacion.objects.filter(
        proyecto=proyecto, desarrollador=desarrollador, estado='activa'
    ).exists():
        raise ValidationError("No tienes un contrato activo para registrar avances en este proyecto.")
    if entregable.estado != Entregable.Estado.PENDIENTE or Avance.objects.filter(
        entregable=entregable, estado__in=('pendiente', 'aceptado')
    ).exists():
        raise ValidationError(
            f"El hito '{entregable.titulo}' ya no se encuentra pendiente y no admite nuevos avances."
        )
    if entregable.desarrollador_id and entregable.desarrollador_id != desarrollador.id:
        raise ValidationError(
            f"El hito '{entregable.titulo}' está asignado a otro desarrollador y no puedes registrar avances sobre él."
        )
    if entregable.equipo_id and not entregable.equipo.miembros.filter(id=desarrollador.id).exists():
        raise ValidationError(
            f"No eres miembro del equipo '{entregable.equipo.nombre}' asignado al hito "
            f"'{entregable.titulo}', por lo que no puedes registrar avances."
        )
    hitos_pendientes_count = Entregable.objects.filter(
        proyecto=proyecto, estado=Entregable.Estado.PENDIENTE
    ).count()

    if proyecto.estado == Proyecto.Estado.EN_REVISION and hitos_pendientes_count > 0:
        estado_anterior = proyecto.estado
        proyecto.estado = Proyecto.Estado.EN_DESARROLLO
        proyecto.save()
        proyecto.registrar_cambio_estado(
            Proyecto.Estado.EN_DESARROLLO, desarrollador, estado_anterior=estado_anterior
        )
    elif proyecto.estado != Proyecto.Estado.EN_DESARROLLO:
        raise ValidationError(
            f"El proyecto '{proyecto.titulo}' ya no se encuentra en estado de desarrollo."
        )

    try:
        with transaction.atomic():
            avance = Avance.objects.create(
                proyecto=proyecto,
                desarrollador=desarrollador,
                entregable=entregable,
                descripcion=descripcion,
                archivo_url=archivo_url or None,
                archivo_adjunto=archivo_adjunto,
                archivo_r2_key=archivo_r2_key or '',
                estado=Avance.Estado.PENDIENTE,
            )
    except IntegrityError as exc:
        raise ValidationError(
            f"El hito '{entregable.titulo}' ya tiene un avance registrado en curso."
        ) from exc

    entregable.estado = Entregable.Estado.EN_REVISION
    entregable.save()

    notificar_usuario(
        usuario=proyecto.empresa,
        proyecto=proyecto,
        tipo=Notificacion.Tipo.AVANCE,
        mensaje=(
            f"{desarrollador.nombre or desarrollador.username} completó el hito "
            f"'{entregable.titulo}' en el proyecto: {proyecto.titulo}"
        ),
    )

    hitos_restantes = Entregable.objects.filter(
        proyecto=proyecto, estado=Entregable.Estado.PENDIENTE
    ).count()
    paso_a_revision_final = False
    if hitos_restantes == 0:
        estado_anterior = proyecto.estado
        proyecto.estado = Proyecto.Estado.EN_REVISION
        proyecto.save()
        proyecto.registrar_cambio_estado(
            Proyecto.Estado.EN_REVISION, desarrollador, estado_anterior=estado_anterior
        )
        paso_a_revision_final = True

    return avance, paso_a_revision_final


@transaction.atomic
def revisar_avance_empresa(
    avance_id: int,
    empresa: Any,
    accion: str,
    comentario: str = '',
) -> tuple[Avance, bool]:
    """Atomically accept or reject a pending advance on behalf of the owning company.

    Returns ``(avance, proyecto_recien_finalizado)``.
    Raises ``ValidationError`` when project or advance state does not allow review.
    """
    avance = (
        Avance.objects.select_for_update()
        .select_related('proyecto', 'entregable', 'desarrollador')
        .get(id=avance_id, proyecto__empresa=empresa)
    )
    proyecto = Proyecto.objects.select_for_update().get(id=avance.proyecto_id)

    if proyecto.estado not in ESTADOS_PROYECTO_REVISABLES:
        raise ValidationError(
            f"No se pueden revisar avances en un proyecto con estado '{proyecto.get_estado_display()}'."
        )

    if avance.estado != Avance.Estado.PENDIENTE:
        raise ValidationError(
            f"Este avance ya fue {avance.get_estado_display().lower()} y no puede volver a revisarse."
        )

    proyecto_recien_finalizado = False

    if accion == 'aceptar':
        avance.estado = Avance.Estado.ACEPTADO
        avance.comentario_revision = comentario
        avance.save()

        avance.entregable.estado = Entregable.Estado.COMPLETADO
        avance.entregable.save()

        # RF 5.1.1 oficial: aprobar el último hito finaliza el proyecto.
        if not avance.proyecto.entregables.exclude(estado=Entregable.Estado.COMPLETADO).exists():
            from proyectos.services import (
                desarrolladores_pendientes,
                finalizar_proyecto,
            )

            finalizar_proyecto(avance.proyecto_id, empresa)
            proyecto_recien_finalizado = desarrolladores_pendientes(avance.proyecto).exists()

        notificar_usuario(
            usuario=avance.desarrollador,
            proyecto=avance.proyecto,
            tipo=Notificacion.Tipo.APROBACION,
            mensaje=f"Tu avance en el hito '{avance.entregable.titulo}' ha sido ACEPTADO.",
        )
    else:
        avance.estado = Avance.Estado.RECHAZADO
        avance.comentario_revision = comentario
        avance.save()

        avance.entregable.estado = Entregable.Estado.PENDIENTE
        avance.entregable.save(cambiado_por=empresa)

        notificar_usuario(
            usuario=avance.desarrollador,
            proyecto=avance.proyecto,
            tipo=Notificacion.Tipo.ALERTA,
            mensaje=(
                f"Tu avance en el hito '{avance.entregable.titulo}' ha sido RECHAZADO. "
                "Revisa los comentarios."
            ),
        )

    return avance, proyecto_recien_finalizado
