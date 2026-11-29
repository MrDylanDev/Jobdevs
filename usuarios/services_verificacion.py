"""Domain services for company NIT/identity verification and admin resolution."""

from __future__ import annotations

from typing import Any

from django.conf import settings as django_settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from logs.services import registrar_auditoria
from notificaciones.models import Notificacion
from notificaciones.services import notificar_usuario, notificar_usuarios

from .models import PerfilEmpresa, Usuario
from .services_sena import (
    MAX_INTENTOS_VERIFICACION,
    depurar_usuario_por_verificacion,
)


@transaction.atomic
def registrar_solicitud_verificacion_empresa(
    perfil: PerfilEmpresa,
    usuario: Usuario,
    datos: dict[str, Any],
) -> PerfilEmpresa:
    """Persist company verification request, audit log, admin notifications, and AI triage task."""
    perfil.tipo_persona = datos['tipo_persona']
    perfil.tipo_documento = datos['tipo_documento']
    perfil.numero_documento = datos['numero_documento']
    dv = datos['digito_verificacion']
    perfil.digito_verificacion = (
        str(dv) if datos['tipo_documento'] == 'NIT' and dv is not None else None
    )
    perfil.razon_social = datos['razon_social']
    if datos['documento_soporte'] is not None:
        perfil.documento_soporte = datos['documento_soporte']
    perfil.estado_verificacion = 'en_revision'
    perfil.fecha_solicitud_verificacion = timezone.now()
    perfil.save()

    registrar_auditoria(
        usuario=usuario,
        accion=f'Solicitud de verificación de empresa ({perfil.documento_completo})',
        tabla_afectada='perfil_empresa',
        registro_id=perfil.id,
    )
    notificar_usuarios(
        usuarios=Usuario.objects.filter(rol=Usuario.Rol.ADMINISTRADOR),
        tipo=Notificacion.Tipo.ALERTA,
        mensaje=(
            f'La empresa {perfil.razon_social} ({usuario.nombre}) '
            'solicitó verificación de identidad.'
        ),
    )
    from usuarios.tasks import analizar_documento_soporte_task

    transaction.on_commit(
        lambda: analizar_documento_soporte_task.delay(perfil.id, 'empresa')
    )
    return perfil


def resolver_verificacion_empresa(
    perfil_id: int,
    admin_user: Usuario,
    accion: str,
    notas: str = '',
    dashboard_url: str = '',
) -> tuple[bool, str, str]:
    """Approve, reject, or request a new document for a company verification profile.

    Returns ``(ok, toast_tipo, toast_msg)``.
    """
    if accion not in ('aprobar', 'rechazar', 'solicitar_documento'):
        return False, 'error', 'Acción de verificación no válida.'
    if accion in ('rechazar', 'solicitar_documento') and not notas:
        return False, 'error', 'Debes indicar el motivo del rechazo.'

    with transaction.atomic():
        perfil = get_object_or_404(
            PerfilEmpresa.objects.select_for_update().select_related('usuario'),
            id=perfil_id,
        )
        if perfil.estado_verificacion != 'en_revision':
            return False, 'warning', 'Esta solicitud ya no está en revisión.'

        nombre = perfil.razon_social or perfil.usuario.nombre
        perfil.fecha_verificacion = timezone.now()
        perfil.verificado_por = admin_user
        perfil.notas_auditoria = notas or None

        if accion == 'aprobar':
            perfil.estado_verificacion = 'verificada'
            accion_log = f'Aprobó la verificación de la empresa {nombre} ({perfil.documento_completo})'
            mensaje = (
                f'Tu empresa {nombre} fue verificada. '
                'Ya cuentas con la insignia de empresa verificada.'
            )
            if notas:
                mensaje += f' Observaciones: {notas}'
            toast_tipo = 'success'
            toast_msg = f'Empresa {nombre} verificada correctamente.'
        else:
            perfil.estado_verificacion = 'rechazada'
            if accion == 'solicitar_documento':
                accion_log = (
                    f'Solicitó un nuevo documento de verificación a la empresa '
                    f'{nombre} ({perfil.documento_completo})'
                )
                mensaje = (
                    f'Para continuar con la verificación de {nombre} necesitamos que cargues '
                    f'un nuevo documento. Motivo: {notas}.'
                )
                toast_tipo = 'info'
                toast_msg = f'Solicitud de nuevo documento enviada a {nombre}.'
            else:
                perfil.intentos_verificacion += 1
                accion_log = f'Rechazó la verificación de la empresa {nombre} ({perfil.documento_completo})'
                mensaje = (
                    f'Tu solicitud de verificación para {nombre} fue rechazada. '
                    f'Motivo: {notas}. Puedes corregir tus datos y enviarla nuevamente.'
                )
                toast_tipo = 'info'
                toast_msg = f'Solicitud de {nombre} rechazada.'
        perfil.save()

        registrar_auditoria(
            usuario=admin_user,
            accion=accion_log,
            tabla_afectada='perfil_empresa',
            registro_id=perfil.id,
        )

        email_destinatario = perfil.usuario.email
        datos_usuario_email = {
            'nombre': perfil.usuario.nombre,
            'username': perfil.usuario.username,
            'email': email_destinatario,
        }

        max_intentos = getattr(
            django_settings, 'MAX_INTENTOS_VERIFICACION', MAX_INTENTOS_VERIFICACION
        )
        resultado_depuracion = None
        if accion == 'rechazar' and perfil.intentos_verificacion >= max_intentos:
            resultado_depuracion = depurar_usuario_por_verificacion(
                perfil.usuario,
                admin_user=admin_user,
                motivo_log=f'por agotar los {max_intentos} intentos de verificación',
            )
            mensaje = (
                f'Tu solicitud de verificación para {nombre} fue rechazada y agotaste los {max_intentos} intentos permitidos. '
                f'Tu cuenta fue {resultado_depuracion}. Motivo: {notas}.'
            )
            toast_tipo = 'warning'
            toast_msg = (
                f'Cuenta de {nombre} {resultado_depuracion} por agotar los '
                f'{max_intentos} intentos de verificación.'
            )

        if resultado_depuracion != 'eliminada':
            notificar_usuario(
                usuario=perfil.usuario,
                tipo=Notificacion.Tipo.APROBACION if accion == 'aprobar' else Notificacion.Tipo.ALERTA,
                mensaje=mensaje,
            )

        if accion in ('rechazar', 'solicitar_documento') and email_destinatario:
            contexto_email = {
                'asunto': (
                    'Cuenta depurada por agotar intentos de verificación de empresa'
                    if resultado_depuracion
                    else 'Necesitamos un nuevo documento para tu verificación de empresa'
                ),
                'usuario': datos_usuario_email,
                'sujeto': nombre,
                'tipo_sujeto': 'verificación de empresa',
                'motivo': notas,
                'dashboard_url': dashboard_url,
            }

            def _enviar_email_verificacion():
                from notificaciones.tasks import enviar_email_transaccional_task

                enviar_email_transaccional_task.delay(
                    asunto=contexto_email['asunto'],
                    template_name='emails/verificacion_documento.html',
                    contexto=contexto_email,
                    destinatarios=[email_destinatario],
                )

            transaction.on_commit(_enviar_email_verificacion)

    return True, toast_tipo, toast_msg
