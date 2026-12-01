"""Operaciones de negocio de la app postulaciones (SCRUM-156, Fase 2).

Patrón de la capa de servicios:
- una transacción (`transaction.atomic`) por operación;
- los recursos compartidos (cupos de vacantes) se bloquean con
  `select_for_update` para cerrar las race conditions;
- los fallos se comunican con `PermissionDenied` / `ValidationError`,
  nunca con mensajes de Django ni redirects: eso lo decide la vista;
- la autorización se consulta en `postulaciones/policies.py`.

Las vistas quedan reducidas a: validar sesión/rol, parsear el input, llamar
al servicio y traducir la excepción en un mensaje para el usuario.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from logs.services import registrar_auditoria
from notificaciones.services import notificar_usuario

from .models import ConfiguracionNegociacion, Postulacion
from .policies import puede_rechazar_postulacion


def obtener_plazo_negociacion_dias() -> int:
    configuracion, _ = ConfiguracionNegociacion.objects.get_or_create(pk=1)
    return configuracion.plazo_dias


def actualizar_plazo_negociacion_dias(
    nuevo_plazo: int,
    ejecutado_por: Any,
) -> ConfiguracionNegociacion:
    if ejecutado_por.rol != 'administrador':
        raise PermissionDenied('Solo un administrador puede cambiar este plazo.')

    with transaction.atomic():
        configuracion, _ = ConfiguracionNegociacion.objects.select_for_update().get_or_create(pk=1)
        anterior = configuracion.plazo_dias
        configuracion.plazo_dias = nuevo_plazo
        configuracion.full_clean()
        configuracion.save(update_fields=['plazo_dias', 'actualizado_en'])
        if anterior != nuevo_plazo:
            registrar_auditoria(
                usuario=ejecutado_por,
                accion='Actualizó el plazo global de negociación',
                tabla_afectada='configuracion_negociacion',
                registro_id=1,
                valor_anterior=f'plazo_dias={anterior}',
                valor_nuevo=f'plazo_dias={nuevo_plazo}',
            )
        return configuracion


def aceptar_postulacion(postulacion_id: int, ejecutado_por: Any) -> Any:
    """Bloquea el antiguo acceso directo, incluso para llamadas fuera de la vista."""
    if not Postulacion.objects.filter(
        id=postulacion_id, proyecto__empresa=ejecutado_por,
    ).exists():
        raise PermissionDenied('No tienes autorización sobre esta postulación.')
    raise ValidationError('La contratación requiere ambas firmas; inicia la negociación.')


def expirar_negociacion(postulacion_id: int) -> bool:
    """Expira una postulación en negociación vencida y libera el cupo (RF 8.1.2 / SCRUM-217).

    - Bloquea la fila de la postulación dentro de una transacción.
    - Cambia postulacion.estado = 'rechazada'.
    - Si existe ContratoDigital asociado, cambia estado = 'expirado'.
    - Notifica a ambas partes (empresa y desarrollador).
    - Registra auditoría en LogAuditoria.
    """
    with transaction.atomic():
        try:
            postulacion = (
                Postulacion.objects.select_for_update()
                .select_related('proyecto', 'desarrollador', 'proyecto__empresa')
                .get(id=postulacion_id)
            )
        except Postulacion.DoesNotExist:
            return False

        if postulacion.estado != 'en_negociacion':
            return False

        from contrataciones.models import ContratoDigital
        try:
            contrato = ContratoDigital.objects.select_for_update().get(postulacion_id=postulacion.id)
            if contrato.estado == 'firmado':
                # Ya fue firmado concurrentemente por ambas partes
                return False
            if contrato.estado in ('borrador', 'pendiente_firma'):
                contrato.estado = 'expirado'
                contrato.save(update_fields=['estado', 'fecha_actualizacion'])
        except ContratoDigital.DoesNotExist:
            pass

        postulacion.estado = 'rechazada'
        postulacion.save(update_fields=['estado'])

        # Notificar al desarrollador
        notificar_usuario(
            usuario=postulacion.desarrollador,
            proyecto=postulacion.proyecto,
            tipo='alerta',
            mensaje=(
                f"El plazo para formalizar la negociación del proyecto "
                f"'{postulacion.proyecto.titulo}' ha expirado."
            ),
        )

        # Notificar a la empresa
        if postulacion.proyecto.empresa:
            notificar_usuario(
                usuario=postulacion.proyecto.empresa,
                proyecto=postulacion.proyecto,
                tipo='alerta',
                mensaje=(
                    f"La negociación con {postulacion.desarrollador.nombre or postulacion.desarrollador.username} "
                    f"para el proyecto '{postulacion.proyecto.titulo}' ha expirado por superar el límite de tiempo."
                ),
            )

        registrar_auditoria(
            usuario=postulacion.proyecto.empresa,
            accion=(
                f"Expiró negociación de {postulacion.desarrollador.username} "
                f"en {postulacion.proyecto.titulo} por límite de tiempo"
            )[:300],
            tabla_afectada='postulaciones',
            registro_id=postulacion.id,
        )

        return True


def expirar_negociaciones_vencidas(referencia_tiempo: datetime | None = None) -> int:
    """Busca todas las postulaciones en negociación cuya fecha límite haya vencido y las expira.

    Retorna la cantidad de negociaciones expiradas.
    """
    ahora = referencia_tiempo or timezone.now()
    vencidas_ids = list(
        Postulacion.objects.filter(
            estado='en_negociacion',
            fecha_limite_negociacion__isnull=False,
            fecha_limite_negociacion__lt=ahora,
        ).values_list('id', flat=True)
    )

    expiradas = 0
    for p_id in vencidas_ids:
        if expirar_negociacion(p_id):
            expiradas += 1

    return expiradas


def rechazar_postulacion(
    postulacion_id: int,
    ejecutado_por: Any,
    motivo: str = '',
) -> Postulacion:
    """Rechaza formalmente una postulación individual por la empresa (SCRUM-310).

    - Bloquea la postulación dentro de una transacción con select_for_update.
    - Valida autorización con puede_rechazar_postulacion.
    - Si existe un contrato digital asociado en borrador o pendiente de firma, se pasa a 'rechazado'.
    - Notifica al desarrollador sobre el rechazo.
    - Registra auditoría en LogAuditoria.
    """
    with transaction.atomic():
        try:
            postulacion = (
                Postulacion.objects.select_for_update()
                .select_related('proyecto', 'desarrollador', 'proyecto__empresa')
                .get(id=postulacion_id)
            )
        except Postulacion.DoesNotExist as err:
            raise ValidationError('La postulación no existe.') from err

        if not puede_rechazar_postulacion(ejecutado_por, postulacion):
            raise PermissionDenied('No tienes autorización para rechazar esta postulación.')

        postulacion.estado = 'rechazada'
        postulacion.save(update_fields=['estado'])

        from contrataciones.models import ContratoDigital
        try:
            contrato = ContratoDigital.objects.select_for_update().get(postulacion_id=postulacion.id)
            if contrato.estado in ('borrador', 'pendiente_firma'):
                contrato.estado = 'rechazado'
                contrato.save(update_fields=['estado', 'fecha_actualizacion'])
        except ContratoDigital.DoesNotExist:
            pass

        mensaje_notif = (
            f"Tu postulación al proyecto '{postulacion.proyecto.titulo}' "
            f"no ha sido seleccionada por la empresa."
        )
        if motivo.strip():
            mensaje_notif += f" Motivo: {motivo.strip()}"

        notificar_usuario(
            usuario=postulacion.desarrollador,
            proyecto=postulacion.proyecto,
            tipo='alerta',
            mensaje=mensaje_notif[:500],
        )

        registrar_auditoria(
            usuario=ejecutado_por,
            accion=(
                f"Rechazó postulación de {postulacion.desarrollador.username} "
                f"en {postulacion.proyecto.titulo}"
            )[:300],
            tabla_afectada='postulaciones',
            registro_id=postulacion.id,
        )

        return True


class ErrorPostulacion(Exception):
    """Domain error raised when a developer cannot apply to a project."""

    def __init__(self, mensaje: str, *, status: int = 409, nivel: str = 'error') -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status
        self.nivel = nivel


def crear_postulacion(proyecto: Any, desarrollador: Any, mensaje: str) -> Postulacion:
    """Atomically lock the developer, enforce uniqueness and the 3-active limit, and create application."""
    from contrataciones.models import Contratacion
    from usuarios.models import Usuario

    with transaction.atomic():
        Usuario.objects.select_for_update().get(id=desarrollador.id)

        if Postulacion.objects.filter(proyecto=proyecto, desarrollador=desarrollador).exists():
            raise ErrorPostulacion(
                "Ya te habías postulado a este proyecto anteriormente.",
                nivel='warning',
                status=409,
            )

        active_count = (
            Postulacion.objects.filter(
                desarrollador=desarrollador,
                estado__in=[Postulacion.Estado.PENDIENTE, Postulacion.Estado.EN_NEGOCIACION],
            ).count()
            + Contratacion.objects.filter(
                desarrollador=desarrollador, estado=Contratacion.Estado.ACTIVA
            ).count()
        )
        if active_count >= 3:
            raise ErrorPostulacion(
                "Límite alcanzado: No puedes tener más de 3 postulaciones o proyectos activos.",
                status=409,
            )

        postulacion = Postulacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador,
            mensaje=mensaje,
            estado=Postulacion.Estado.PENDIENTE,
        )

        notificar_usuario(
            usuario=proyecto.empresa,
            proyecto=proyecto,
            tipo='postulacion',
            mensaje=(
                f"{desarrollador.nombre} se postuló a tu proyecto "
                f"'{proyecto.titulo}'."
            ),
        )

    return postulacion


def iniciar_negociacion_service(
    *,
    postulacion_id: int,
    proyecto_id: int,
    empresa: Any,
) -> tuple[Any, Postulacion]:
    """Atomically lock project & application, enforce vacancy/quota rules, open ContratoDigital, notify & audit."""
    from contrataciones.models import Contratacion, ContratoDigital
    from proyectos.models import Proyecto

    with transaction.atomic():
        proyecto = Proyecto.objects.select_for_update().get(id=proyecto_id, empresa=empresa)
        postulacion = Postulacion.objects.select_for_update().get(
            id=postulacion_id, proyecto=proyecto
        )

        from proyectos.services import contar_calificaciones_pendientes_empresa

        pendientes_emp = contar_calificaciones_pendientes_empresa(empresa.id)
        if pendientes_emp > 0:
            raise ErrorPostulacion(
                f"Debes calificar a los desarrolladores pendientes ({pendientes_emp}) de tus proyectos "
                "finalizados antes de iniciar nuevas negociaciones.",
                status=400,
            )

        if postulacion.estado != 'pendiente':
            raise ErrorPostulacion(
                "Solo se puede iniciar negociación con postulaciones pendientes.",
                status=400,
            )

        if proyecto.estado not in ('publicado', 'en_desarrollo'):
            raise ErrorPostulacion(
                f"No se puede negociar en un proyecto con estado '{proyecto.get_estado_display()}'.",
                status=400,
            )

        contrataciones_activas = Contratacion.objects.filter(
            proyecto=proyecto, estado='activa'
        ).count()
        postulaciones_en_negociacion = Postulacion.objects.filter(
            proyecto=proyecto, estado='en_negociacion'
        ).count()
        if contrataciones_activas + postulaciones_en_negociacion >= proyecto.vacantes:
            raise ErrorPostulacion(
                "El proyecto ya ha alcanzado el límite de vacantes disponibles.",
                status=400,
            )

        postulacion.estado = 'en_negociacion'
        plazo_dias = obtener_plazo_negociacion_dias()
        postulacion.fecha_limite_negociacion = timezone.now() + timezone.timedelta(
            days=plazo_dias
        )
        postulacion.save()

        ContratoDigital.objects.get_or_create(postulacion=postulacion)

        notificar_usuario(
            usuario=postulacion.desarrollador,
            proyecto=proyecto,
            tipo='postulacion',
            mensaje=(
                f"{empresa.nombre} inició una negociación contigo para el proyecto "
                f"'{proyecto.titulo}'. Tienes {plazo_dias} días para revisar y firmar el contrato digital."
            ),
        )

        notificar_usuario(
            usuario=empresa,
            proyecto=proyecto,
            tipo='alerta',
            mensaje=(
                f"Tu contrato digital del proyecto '{proyecto.titulo}' espera tu firma. "
                f"Completá los términos y firmá para que "
                f"{postulacion.desarrollador.nombre} pueda iniciar labores."
            ),
        )

        registrar_auditoria(
            usuario=empresa,
            accion=f"Inició negociación con {postulacion.desarrollador.nombre} en {proyecto.titulo}",
            tabla_afectada='postulaciones',
            registro_id=postulacion.id,
        )

    return proyecto, postulacion
