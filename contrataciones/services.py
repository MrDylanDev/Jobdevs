"""Operaciones de negocio de la app contrataciones (SCRUM-156, Fase 2).

Patrón de la capa de servicios:
- una transacción (`transaction.atomic`) por operación;
- la contratación se bloquea con `select_for_update` para evitar dobles
  cancelaciones por peticiones concurrentes;
- los fallos se comunican con `PermissionDenied` / `ValidationError`;
- la autorización se consulta en `contrataciones/policies.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from logs.services import registrar_auditoria
from notificaciones.services import notificar_usuario, notificar_usuarios
from postulaciones.models import Postulacion
from proyectos.models import Equipo, Proyecto

from .models import Contratacion, ContratoDigital, SolicitudCancelacion
from .policies import es_parte_del_contrato, puede_confirmar_acuerdo


def solicitar_cancelacion(
    contratacion_id: int,
    empresa: Any,
    causal: str,
    motivo: str,
    evidencia: str = '',
) -> SolicitudCancelacion:
    """Cualquiera de las partes propone; solo la contraparte puede aceptar.

    `empresa` conserva el nombre del argumento histórico, pero admite también
    al desarrollador titular. Fuerza mayor no implica incumplimiento.
    """
    if causal in ('incumplimiento', 'inactividad'):
        raise ValidationError('Para una terminación unilateral usa el proceso de disputa.')
    motivo = (motivo or '').strip()
    evidencia = (evidencia or '').strip()
    if causal not in dict(SolicitudCancelacion.CAUSALES):
        raise ValidationError('Selecciona una causal válida.')
    if not motivo:
        raise ValidationError('Debes indicar el motivo de la cancelación.')
    if len(motivo) < 10:
        raise ValidationError('El motivo de cancelación debe tener al menos 10 caracteres.')

    with transaction.atomic():
        contrato = Contratacion.objects.select_for_update().filter(pk=contratacion_id).first()
        if contrato is None or not es_parte_del_contrato(empresa, contrato):
            raise PermissionDenied('No tienes autorización sobre este contrato.')
        if contrato.proyecto.estado == 'en_disputa':
            raise ValidationError('El proyecto está en disputa; espera la resolución antes de proponer un acuerdo.')
        if contrato.estado != 'activa':
            raise ValidationError('Solo se pueden cancelar contratos activos.')
        if SolicitudCancelacion.objects.filter(
            contratacion=contrato, estado__in=['pendiente_acuerdo', 'pendiente_revision'],
        ).exists():
            raise ValidationError('Ya existe una solicitud de cancelación pendiente.')

        estado = 'pendiente_acuerdo'
        solicitud = SolicitudCancelacion.objects.create(
            contratacion=contrato, solicitante=empresa, causal=causal,
            motivo=motivo, evidencia=evidencia, estado=estado,
        )
        destinatarios = [
            contrato.desarrollador_id if empresa.pk == contrato.empresa_id else contrato.empresa_id,
        ]

        notificar_usuarios(
            usuario_ids=set(destinatarios),
            proyecto_id=contrato.proyecto_id,
            tipo='alerta',
            mensaje=f'Solicitud de cancelación #{solicitud.pk} pendiente de tu confirmación. El contrato sigue activo.',
        )
        registrar_auditoria(
            usuario=empresa, accion=f'Solicitó cancelación de contratación #{contrato.pk} ({causal})',
            tabla_afectada='solicitudes_cancelacion', registro_id=solicitud.pk,
            valor_nuevo=estado,
        )
    return solicitud


def resolver_solicitud_cancelacion(
    solicitud_id: int,
    ejecutado_por: Any,
    aprobar: bool,
    dictamen: str = '',
) -> SolicitudCancelacion:
    """Decide la contraparte en acuerdos o el admin en expedientes heredados."""
    with transaction.atomic():
        referencia = SolicitudCancelacion.objects.filter(pk=solicitud_id).values(
            'contratacion_id',
        ).first()
        if referencia is None:
            raise PermissionDenied('No tienes autorización sobre esta solicitud.')
        contrato = Contratacion.objects.select_for_update().get(pk=referencia['contratacion_id'])
        solicitud = SolicitudCancelacion.objects.select_for_update().get(pk=solicitud_id)
        if solicitud.contratacion_id != contrato.pk:
            raise ValidationError('La solicitud no pertenece al contrato.')

        es_acuerdo = (
            solicitud.causal == 'acuerdo_mutuo'
            or solicitud.estado == 'pendiente_acuerdo'
        )
        if es_acuerdo:
            if not puede_confirmar_acuerdo(ejecutado_por, contrato, solicitud):
                raise PermissionDenied('Solo la contraparte puede confirmar este acuerdo.')
            esperado = 'pendiente_acuerdo'
        else:
            if getattr(ejecutado_por, 'rol', None) != 'administrador':
                raise PermissionDenied('Solo un administrador puede revisar esta causa.')
            esperado = 'pendiente_revision'
        if solicitud.estado != esperado:
            raise ValidationError('La solicitud ya no está pendiente de decisión.')
        if contrato.estado != 'activa':
            raise ValidationError('El contrato ya no está activo.')
        if contrato.proyecto.estado == 'en_disputa':
            raise ValidationError('El proyecto está en disputa; espera su resolución.')
        dictamen = (dictamen or '').strip()
        if not es_acuerdo and not dictamen:
            raise ValidationError('Indica el dictamen que fundamenta la decisión.')
        if es_acuerdo and not dictamen:
            dictamen = ('Acuerdo confirmado por ambas partes.' if aprobar
                        else 'La contraparte no confirmó el acuerdo.')

        solicitud.estado = 'aprobada' if aprobar else 'rechazada'
        solicitud.resuelto_por = ejecutado_por
        solicitud.dictamen = dictamen
        solicitud.fecha_resolucion = timezone.now()
        solicitud.save(update_fields=['estado', 'resuelto_por', 'dictamen', 'fecha_resolucion'])
        if aprobar:
            cancelar_contratacion(contrato.pk, ejecutado_por, solicitud_id=solicitud.pk)
        for usuario_id in {contrato.empresa_id, contrato.desarrollador_id}:
            notificar_usuario(
                usuario_id=usuario_id, proyecto_id=contrato.proyecto_id, tipo='alerta',
                mensaje=f'Solicitud de cancelación #{solicitud.pk} {solicitud.estado}. {dictamen}'[:500],
            )
        registrar_auditoria(
            usuario=ejecutado_por,
            accion=f'Resolvió solicitud de cancelación #{solicitud.pk}: {solicitud.estado}',
            tabla_afectada='solicitudes_cancelacion', registro_id=solicitud.pk,
            valor_anterior=esperado, valor_nuevo=solicitud.estado,
        )
    return solicitud


def cancelar_contratacion(
    contratacion_id: int,
    ejecutado_por: Any,
    motivo: str = '',
    solicitud_id: int | None = None,
) -> Contratacion:
    """Formaliza solo solicitudes aprobadas; nunca una cancelación directa.

    Devuelve la `Contratacion` cancelada. Lanza `PermissionDenied` si el
    usuario no resolvió la solicitud y `ValidationError` si sigue pendiente.
    """
    if solicitud_id is None:
        raise ValidationError('La cancelación requiere una solicitud aprobada.')

    try:
        contexto = Contratacion.objects.select_related('proyecto').get(
            id=contratacion_id
        )
    except Contratacion.DoesNotExist as err:
        raise PermissionDenied('No tienes autorización sobre este contrato.') from err

    with transaction.atomic():
        contrato = Contratacion.objects.select_for_update().get(
            id=contexto.id, empresa=contexto.empresa_id
        )
        solicitud = SolicitudCancelacion.objects.select_for_update().filter(
            pk=solicitud_id, contratacion=contrato, estado='aprobada',
            resuelto_por=ejecutado_por,
        ).first()
        if solicitud is None:
            raise PermissionDenied('No tienes autorización sobre esta solicitud.')
        if solicitud.causal == 'acuerdo_mutuo' or (
            solicitud.causal == 'fuerza_mayor' and ejecutado_por.rol != 'administrador'
        ):
            autorizado = puede_confirmar_acuerdo(ejecutado_por, contrato, solicitud)
        else:
            autorizado = ejecutado_por.rol == 'administrador'
        if not autorizado:
            raise PermissionDenied('No puedes formalizar esta cancelación.')
        if contrato.estado != 'activa':
            raise ValidationError(
                f"Solo se pueden cancelar contratos activos (estado actual: '{contrato.get_estado_display()}')."
            )

        motivo = solicitud.motivo
        estado_previo = contrato.estado
        contrato.estado = 'cancelada'
        contrato.motivo_cancelacion = motivo
        contrato.save(update_fields=['estado', 'motivo_cancelacion'])

        from mensajes.consumers import desconectar_websockets_usuario
        transaction.on_commit(
            lambda: desconectar_websockets_usuario(
                contrato.desarrollador_id, code=4403, proyecto_id=contrato.proyecto_id
            )
        )

        # RF 3.4.1: la vacante se libera al cancelar. Si el proyecto seguía en
        # desarrollo pero ya tiene cupo libre, vuelve a la vitrina.
        proyecto = Proyecto.objects.select_for_update().get(id=contrato.proyecto_id)
        contratos_restantes = Contratacion.objects.filter(
            proyecto=proyecto, estado='activa'
        ).count()
        if proyecto.estado == 'en_desarrollo' and contratos_restantes < proyecto.vacantes:
            estado_anterior = proyecto.estado
            proyecto.estado = 'publicado'
            proyecto.save()
            proyecto.registrar_cambio_estado(
                'publicado', ejecutado_por, estado_anterior=estado_anterior
            )

        notificar_usuario(
            usuario=contrato.desarrollador,
            proyecto=contrato.proyecto,
            tipo='alerta',
            mensaje=(
                f"Tu contratación para el proyecto '{contrato.proyecto.titulo}' "
                f"ha finalizado tras la aprobación de la solicitud de cancelación. Motivo: {motivo}"
            )[:500],
        )

        registrar_auditoria(
            usuario=ejecutado_por,
            accion=f"Canceló contratación en {contrato.proyecto.titulo}: {motivo}"[:300],
            tabla_afectada='contrataciones',
            registro_id=contrato.id,
            valor_anterior=estado_previo,
            valor_nuevo='cancelada',
        )

    return contrato


def datos_dashboard_cancelaciones(empresa: Any) -> dict[str, Any]:
    """Datos de la pestaña de cancelaciones del panel de Empresa.

    Replica las reglas de la página histórica para que la empresa no vea dos
    universos distintos: solo contratos activos, fuera de disputa y sin una
    solicitud viva, más el historial completo de sus propias solicitudes.
    """
    solicitudes = SolicitudCancelacion.objects.filter(
        contratacion__empresa=empresa,
    ).select_related(
        'contratacion__proyecto', 'contratacion__desarrollador',
        'solicitante', 'resuelto_por',
    ).order_by('-fecha_creacion')
    contratos = Contratacion.objects.filter(
        empresa=empresa, estado='activa',
    ).exclude(
        proyecto__estado='en_disputa',
    ).exclude(
        solicitudes_cancelacion__estado__in=['pendiente_acuerdo', 'pendiente_revision'],
    ).select_related('proyecto', 'desarrollador').order_by('-fecha_inicio', '-id')

    pendientes = [
        s for s in solicitudes
        if s.estado in ('pendiente_acuerdo', 'pendiente_revision')
    ]

    return {
        'solicitudes_cancelacion': solicitudes,
        'contratos_cancelables': contratos,
        'cancelaciones_pendientes_count': len(pendientes),
    }


def activar_contratacion_formal(contrato: ContratoDigital, empresa: Any) -> Contratacion:
    """Formaliza la contratación cuando ambas partes firmaron. Debe llamarse dentro de una transacción."""
    if not contrato.esta_firmado:
        raise ValidationError('La contratación requiere ambas firmas.')
    postulacion = contrato.postulacion
    proyecto = Proyecto.objects.select_for_update().get(id=postulacion.proyecto_id)
    if empresa.pk != proyecto.empresa_id:
        raise ValidationError('La empresa no es propietaria del proyecto.')
    desarrollador = postulacion.desarrollador

    contrataciones_activas = Contratacion.objects.filter(proyecto=proyecto, estado='activa').count()
    if contrataciones_activas >= proyecto.vacantes:
        raise ValidationError(
            f"El proyecto '{proyecto.titulo}' ya ha alcanzado el límite de vacantes disponibles ({proyecto.vacantes})."
        )

    contrato.estado = 'firmado'

    postulacion.estado = 'aceptada'
    postulacion.save()

    contratacion = Contratacion.objects.create(
        proyecto=proyecto, empresa=empresa, desarrollador=desarrollador, estado='activa',
    )
    contrato.contratacion = contratacion

    nombre_equipo = f'Equipo {proyecto.titulo}'[:100]
    equipo, _ = Equipo.objects.get_or_create(
        proyecto=proyecto,
        nombre=nombre_equipo,
        defaults={'nombre': nombre_equipo},
    )
    equipo.miembros.add(desarrollador)

    if proyecto.estado == 'publicado':
        estado_anterior = proyecto.estado
        proyecto.estado = 'en_desarrollo'
        proyecto.save()
        proyecto.registrar_cambio_estado('en_desarrollo', empresa, estado_anterior=estado_anterior)

    contrataciones_activas = Contratacion.objects.filter(proyecto=proyecto, estado='activa').count()
    if contrataciones_activas >= proyecto.vacantes:
        pendientes_rechazadas = list(
            Postulacion.objects.filter(proyecto=proyecto, estado='pendiente')
            .select_related('desarrollador')
        )
        if pendientes_rechazadas:
            Postulacion.objects.filter(
                id__in=[p.id for p in pendientes_rechazadas]
            ).update(estado='rechazada')
            notificar_usuarios(
                usuarios=[p.desarrollador for p in pendientes_rechazadas],
                proyecto=proyecto,
                tipo='postulacion',
                mensaje=(
                    f"Tu postulación al proyecto '{proyecto.titulo}' fue rechazada "
                    "porque se completaron las vacantes disponibles."
                ),
            )

    notificar_usuarios(
        usuarios=(empresa, desarrollador),
        proyecto=proyecto,
        tipo='aprobacion',
        mensaje=(
            f"El contrato digital del proyecto '{proyecto.titulo}' fue firmado por ambas partes "
            f"y la contratación quedó formalizada."
        ),
    )

    registrar_auditoria(
        usuario=empresa,
        accion=(
            f"Contrato digital #{contrato.id} firmado por ambas partes; contratación formalizada de "
            f"{desarrollador.nombre} en {proyecto.titulo}"
        )[:300],
        tabla_afectada='contratos_digitales',
        registro_id=contrato.id,
    )
    return contratacion


class ErrorFirmaContrato(Exception):
    """Domain error raised when a digital contract cannot be signed."""

    def __init__(self, mensaje: str, *, status: int = 400, nivel: str = 'error') -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status
        self.nivel = nivel


def _aplicar_firma(contrato: ContratoDigital, usuario: Any, rol_contrato: str, activar_cb: Any) -> str:
    """Registra la firma de una parte sobre un contrato ya bloqueado y devuelve el mensaje de resultado."""
    postulacion = contrato.postulacion
    ya_firmo = contrato.firmado_empresa if rol_contrato == 'empresa' else contrato.firmado_desarrollador
    if ya_firmo:
        raise ErrorFirmaContrato("Ya firmaste este contrato.", nivel='warning')

    if contrato.hash_documento:
        if contrato.hash_documento != contrato.calcular_hash_documento():
            raise ErrorFirmaContrato(
                "El contenido firmado fue alterado; no se puede continuar.",
                status=409,
            )
    if not contrato.hash_documento:
        contrato.perfil_profesional = contrato.obtener_perfil_profesional()

    ahora = timezone.now()
    if rol_contrato == 'empresa':
        contrato.firmado_empresa = True
        contrato.fecha_firma_empresa = ahora
        otra_parte = postulacion.desarrollador
    else:
        contrato.firmado_desarrollador = True
        contrato.fecha_firma_desarrollador = ahora
        otra_parte = postulacion.proyecto.empresa
    contrato.hash_documento = contrato.hash_documento or contrato.calcular_hash_documento()
    contrato.hash_contrato = contrato.calcular_hash()

    if contrato.esta_firmado:
        activar_cb(contrato, postulacion.proyecto.empresa)
        mensaje = "Contrato firmado por ambas partes. ¡La contratación quedó formalizada!"
        valor_anterior = contrato.hash_documento
        valor_nuevo = contrato.hash_contrato
    else:
        contrato.estado = ContratoDigital.Estado.PENDIENTE_FIRMA
        notificar_usuario(
            usuario=otra_parte,
            proyecto=postulacion.proyecto,
            tipo='alerta',
            mensaje=(
                f"{usuario.nombre} firmó el contrato digital del proyecto "
                f"'{postulacion.proyecto.titulo}'. El contrato espera tu firma."
            ),
        )
        mensaje = "Has firmado el contrato. Queda pendiente la firma de la otra parte."
        valor_anterior = None
        valor_nuevo = contrato.hash_documento

    registrar_auditoria(
        usuario=usuario,
        accion=f"Firmó el contrato digital #{contrato.id} ({rol_contrato})",
        tabla_afectada='contratos_digitales',
        registro_id=contrato.id,
        valor_anterior=valor_anterior,
        valor_nuevo=valor_nuevo,
    )

    contrato.save()
    return mensaje


def firmar_contrato_digital_service(
    contrato_id: int,
    usuario: Any,
    rol_contrato: str,
    *,
    activar_cb: Any,
) -> tuple[ContratoDigital, str]:
    """Atomically sign a digital contract, verify SHA integrity, and activate when both sign."""
    plazo_vencido = False
    with transaction.atomic():
        contrato = ContratoDigital.objects.select_for_update().select_related(
            'postulacion__proyecto__empresa', 'postulacion__desarrollador'
        ).get(id=contrato_id)
        postulacion = contrato.postulacion

        if (
            contrato.estado not in (ContratoDigital.Estado.BORRADOR, ContratoDigital.Estado.PENDIENTE_FIRMA)
            or postulacion.estado != 'en_negociacion'
        ):
            raise ErrorFirmaContrato("Este contrato ya no está disponible para firma.", status=409)

        if postulacion.fecha_limite_negociacion and postulacion.fecha_limite_negociacion < timezone.now():
            from postulaciones.services import expirar_negociacion

            expirar_negociacion(postulacion.id)
            # El error se lanza al salir del bloque: dentro revertiría la expiración.
            plazo_vencido = True

        if not plazo_vencido:
            mensaje = _aplicar_firma(contrato, usuario, rol_contrato, activar_cb)

    if plazo_vencido:
        raise ErrorFirmaContrato("El plazo para formalizar este contrato ha expirado.", status=409)
    return contrato, mensaje


MENSAJE_CONTRATO_NO_EDITABLE = (
    "El contrato ya no puede editarse porque tiene firmas o no está en negociación."
)
MONTO_MAXIMO_EXCLUSIVO = Decimal('10000000000')


class ErrorTerminosContrato(Exception):
    """Domain error raised when the contract terms cannot be validated or edited."""

    def __init__(self, errores: list[str] | str, *, status: int = 400) -> None:
        self.errores = [errores] if isinstance(errores, str) else list(errores)
        self.mensaje = ' '.join(self.errores)
        self.status = status
        super().__init__(self.mensaje)


def contrato_es_editable(contrato: ContratoDigital) -> bool:
    """Los términos solo se editan mientras no exista ninguna firma ni formalización."""
    return (
        contrato.estado in (ContratoDigital.Estado.BORRADOR, ContratoDigital.Estado.PENDIENTE_FIRMA)
        and not contrato.firmado_empresa
        and not contrato.firmado_desarrollador
        and contrato.postulacion.estado == 'en_negociacion'
    )


def expirar_si_vencido(contrato: ContratoDigital) -> bool:
    """Expira la negociación si su plazo venció y recarga contrato y postulación.

    Devuelve True cuando el plazo estaba vencido (y se intentó expirar).
    """
    postulacion = contrato.postulacion
    vencido = bool(
        contrato.estado in (ContratoDigital.Estado.BORRADOR, ContratoDigital.Estado.PENDIENTE_FIRMA)
        and postulacion.estado == 'en_negociacion'
        and postulacion.fecha_limite_negociacion
        and postulacion.fecha_limite_negociacion < timezone.now()
    )
    if not vencido:
        return False

    from postulaciones.services import expirar_negociacion

    expirar_negociacion(postulacion.id)
    contrato.refresh_from_db()
    postulacion.refresh_from_db()
    return True


def _parsear_monto(valor: str) -> Decimal | None:
    try:
        monto = Decimal(valor.strip().replace(',', '.'))
        if not monto.is_finite() or monto < 0 or monto >= MONTO_MAXIMO_EXCLUSIVO:
            raise InvalidOperation
        return monto.quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return None


def validar_terminos_contrato(
    datos: Mapping[str, str], *, medio_pago_actual: str | None = None,
) -> dict[str, Any]:
    """Valida y normaliza los términos enviados; acumula todos los errores en uno solo."""
    errores: list[str] = []

    monto = _parsear_monto(datos.get('monto', ''))
    if monto is None:
        errores.append("El monto debe ser un número válido mayor o igual a cero.")

    moneda = datos.get('moneda', '')
    if moneda not in dict(ContratoDigital.MONEDAS):
        errores.append("Moneda no válida.")
    forma_pago = datos.get('forma_pago', '')
    if forma_pago not in dict(ContratoDigital.FORMAS_PAGO):
        errores.append("Forma de pago no válida.")
    medio_pago = datos.get('medio_pago', '').strip() or medio_pago_actual or 'transferencia'
    if medio_pago not in dict(ContratoDigital.MEDIOS_PAGO):
        errores.append("Medio de pago no válido.")

    if errores:
        raise ErrorTerminosContrato(errores)

    return {
        'monto': monto,
        'moneda': moneda,
        'forma_pago': forma_pago,
        'medio_pago': medio_pago,
        'comentarios_adicionales': datos.get('comentarios_adicionales', '').strip(),
    }


def actualizar_terminos_contrato(
    contrato_id: int, usuario: Any, terminos: Mapping[str, Any],
) -> ContratoDigital:
    """Atomically update contract terms, serialized against concurrent signatures (H-03)."""
    editable = False
    with transaction.atomic():
        # Bloquear y releer dentro de la transacción: nunca sobrescribir firmas
        # ni hashes con un estado obsoleto.
        contrato = (
            ContratoDigital.objects.select_for_update()
            .select_related('postulacion__proyecto__empresa', 'postulacion__desarrollador')
            .get(id=contrato_id)
        )
        expirar_si_vencido(contrato)

        editable = contrato_es_editable(contrato)
        if editable:
            contrato.monto = terminos['monto']
            contrato.moneda = terminos['moneda']
            contrato.forma_pago = terminos['forma_pago']
            contrato.medio_pago = terminos['medio_pago']
            contrato.comentarios_adicionales = terminos['comentarios_adicionales']
            contrato.save(
                update_fields=['monto', 'moneda', 'forma_pago', 'medio_pago', 'comentarios_adicionales']
            )
            registrar_auditoria(
                usuario=usuario,
                accion=f"Actualizó los términos del contrato digital #{contrato.id}",
                tabla_afectada='contratos_digitales',
                registro_id=contrato.id,
            )

    # Se lanza fuera del atomic: si la expiración se aplicó dentro del lock,
    # su commit debe conservarse (lanzar adentro lo revertiría).
    if not editable:
        raise ErrorTerminosContrato(MENSAJE_CONTRATO_NO_EDITABLE, status=409)
    return contrato
