"""Company NIT/identity verification views and admin resolution."""

import os

from django.conf import settings as django_settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from logs.models import LogAuditoria
from notificaciones.models import Notificacion

from ..decorators import requiere_rol, requiere_usuario_activo
from ..models import PerfilEmpresa, Usuario
from ..services_sena import (
    MAX_INTENTOS_VERIFICACION,
    depurar_usuario_por_verificacion,
)
from ..utils_dian import calcular_dv_dian, limpiar_documento
from .admin_sections import (
    _contexto_sec_verificaciones,
    _es_htmx_request,
    _htmx_admin_section_response,
)

MAX_SOPORTE_BYTES = 5 * 1024 * 1024  # 5 MB


def _validar_solicitud(request, perfil):
    """Valida el POST; retorna (datos_limpios, errores)."""
    errores = {}
    tipos_persona = [c[0] for c in PerfilEmpresa.TIPO_PERSONA_CHOICES]
    tipos_documento = [c[0] for c in PerfilEmpresa.TIPO_DOCUMENTO_CHOICES]

    tipo_persona = request.POST.get('tipo_persona', '').strip()
    if tipo_persona not in tipos_persona:
        errores['tipo_persona'] = 'Selecciona un tipo de persona válido.'

    tipo_documento = request.POST.get('tipo_documento', '').strip()
    if tipo_documento not in tipos_documento:
        errores['tipo_documento'] = 'Selecciona un tipo de documento válido.'

    if tipo_persona == 'juridica' and tipo_documento != 'NIT' and 'tipo_documento' not in errores:
        errores['tipo_documento'] = 'Las personas jurídicas deben identificarse con NIT.'

    numero = limpiar_documento(request.POST.get('numero_documento', ''))
    dv = None
    if not numero:
        errores['numero_documento'] = 'El número de documento es obligatorio.'
    else:
        try:
            # El DV DIAN solo aplica a NIT; para CC/CE solo se valida el formato.
            calculado = calcular_dv_dian(numero)
            if tipo_documento == 'NIT':
                dv = calculado
        except ValueError as exc:
            mensaje = str(exc)
            if 'dígitos' in mensaje and 'más de' not in mensaje:
                mensaje = 'El número de documento solo puede contener dígitos.'
            errores['numero_documento'] = mensaje

    razon_social = request.POST.get('razon_social', '').strip()
    if not razon_social:
        errores['razon_social'] = 'La razón social es obligatoria.'
    elif len(razon_social) > 255:
        errores['razon_social'] = 'La razón social no puede superar 255 caracteres.'

    archivo = request.FILES.get('documento_soporte')
    if archivo is None:
        if not perfil.documento_soporte or perfil.estado_verificacion == 'sin_verificar':
            errores['documento_soporte'] = (
                'Adjunta el documento de soporte (Cámara de Comercio o RUT) en formato PDF.'
            )
    elif os.path.splitext(archivo.name)[1].lower() != '.pdf':
        errores['documento_soporte'] = 'El documento de soporte debe ser un archivo PDF.'
    elif archivo.size > MAX_SOPORTE_BYTES:
        errores['documento_soporte'] = 'El documento de soporte no puede superar los 5 MB.'
    else:
        cabecera = archivo.read(1024)
        archivo.seek(0)
        if not cabecera.startswith(b'%PDF-'):
            errores['documento_soporte'] = 'El archivo debe ser un documento PDF válido.'

    datos = {
        'tipo_persona': tipo_persona,
        'tipo_documento': tipo_documento,
        'numero_documento': numero,
        'digito_verificacion': dv,
        'razon_social': razon_social,
        'documento_soporte': archivo,
    }
    return datos, errores


@login_required
@requiere_usuario_activo
@requiere_rol('empresa', raise_exception=True)
def solicitar_verificacion_empresa(request):
    perfil, _ = PerfilEmpresa.objects.get_or_create(usuario=request.user)

    if request.method == 'POST':
        if perfil.estado_verificacion == 'verificada':
            messages.info(request, 'Tu empresa ya está verificada.')
            return redirect('solicitar_verificacion_empresa')
        if perfil.estado_verificacion == 'en_revision':
            messages.warning(
                request,
                'Tu solicitud ya se encuentra en revisión por el equipo del SENA. '
                'No es posible modificarla hasta obtener una respuesta.',
            )
            return redirect('solicitar_verificacion_empresa')

        datos, errores = _validar_solicitud(request, perfil)
        if not errores:
            with transaction.atomic():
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

                LogAuditoria.objects.create(
                    usuario=request.user,
                    accion=f'Solicitud de verificación de empresa ({perfil.documento_completo})'[:300],
                    tabla_afectada='perfil_empresa',
                    registro_id=perfil.id,
                )
                Notificacion.objects.bulk_create([
                    Notificacion(
                        usuario=admin,
                        tipo='alerta',
                        mensaje=(
                            f'La empresa {perfil.razon_social} ({request.user.nombre}) '
                            'solicitó verificación de identidad.'
                        ),
                    )
                    for admin in Usuario.objects.filter(rol='administrador')
                ])
                from usuarios.tasks import analizar_documento_soporte_task
                transaction.on_commit(
                    lambda: analizar_documento_soporte_task.delay(perfil.id, 'empresa')
                )
            messages.success(
                request,
                'Tu solicitud fue enviada y está en revisión. Te notificaremos el resultado.',
            )
            next_url = request.POST.get('next')
            if next_url and url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return HttpResponseRedirect(next_url)
            return redirect('solicitar_verificacion_empresa')

        valores = {
            'tipo_persona': datos['tipo_persona'],
            'tipo_documento': datos['tipo_documento'],
            'numero_documento': request.POST.get('numero_documento', ''),
            'razon_social': datos['razon_social'],
        }
        return render(request, 'empresa/verificacion.html', {
            'perfil': perfil,
            'errores': errores,
            'valores': valores,
            'tipos_persona': PerfilEmpresa.TIPO_PERSONA_CHOICES,
            'tipos_documento': PerfilEmpresa.TIPO_DOCUMENTO_CHOICES,
        })

    valores = {
        'tipo_persona': perfil.tipo_persona,
        'tipo_documento': perfil.tipo_documento,
        'numero_documento': perfil.numero_documento or '',
        'razon_social': perfil.razon_social or '',
    }
    return render(request, 'empresa/verificacion.html', {
        'perfil': perfil,
        'errores': {},
        'valores': valores,
        'tipos_persona': PerfilEmpresa.TIPO_PERSONA_CHOICES,
        'tipos_documento': PerfilEmpresa.TIPO_DOCUMENTO_CHOICES,
    })


@login_required
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_resolver_verificacion_empresa(request, perfil_id):
    """Aprueba, rechaza o solicita un nuevo documento de verificación de empresa."""

    destino = redirect(reverse('dashboard_admin') + '?section=verificacionEmpresasSection')
    es_htmx = _es_htmx_request(request)
    accion = request.POST.get('accion', '').strip()
    notas = request.POST.get('notas', '').strip()

    def _htmx_verif_resp(tipo, msg):
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_verificaciones.html',
            _contexto_sec_verificaciones(active_section='verificacionEmpresasSection'),
            tipo,
            msg,
        )

    if accion not in ('aprobar', 'rechazar', 'solicitar_documento'):
        msg = 'Acción de verificación no válida.'
        if es_htmx:
            return _htmx_verif_resp('error', msg)
        messages.error(request, msg)
        return destino
    if accion in ('rechazar', 'solicitar_documento') and not notas:
        msg = 'Debes indicar el motivo del rechazo.'
        if es_htmx:
            return _htmx_verif_resp('error', msg)
        messages.error(request, msg)
        return destino

    dashboard_url = request.build_absolute_uri(reverse('solicitar_verificacion_empresa'))

    with transaction.atomic():
        perfil = get_object_or_404(
            PerfilEmpresa.objects.select_for_update().select_related('usuario'),
            id=perfil_id,
        )
        if perfil.estado_verificacion != 'en_revision':
            msg = 'Esta solicitud ya no está en revisión.'
            if es_htmx:
                return _htmx_verif_resp('warning', msg)
            messages.warning(request, msg)
            return destino

        nombre = perfil.razon_social or perfil.usuario.nombre
        perfil.fecha_verificacion = timezone.now()
        perfil.verificado_por = request.user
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
            if not es_htmx:
                messages.success(request, toast_msg)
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
                if not es_htmx:
                    messages.info(request, toast_msg)
            else:
                perfil.intentos_verificacion += 1
                accion_log = f'Rechazó la verificación de la empresa {nombre} ({perfil.documento_completo})'
                mensaje = (
                    f'Tu solicitud de verificación para {nombre} fue rechazada. '
                    f'Motivo: {notas}. Puedes corregir tus datos y enviarla nuevamente.'
                )
                toast_tipo = 'info'
                toast_msg = f'Solicitud de {nombre} rechazada.'
                if not es_htmx:
                    messages.info(request, toast_msg)
        perfil.save()

        LogAuditoria.objects.create(
            usuario=request.user,
            accion=accion_log[:300],
            tabla_afectada='perfil_empresa',
            registro_id=perfil.id,
        )

        email_destinatario = perfil.usuario.email
        datos_usuario_email = {
            'nombre': perfil.usuario.nombre,
            'username': perfil.usuario.username,
            'email': email_destinatario,
        }

        max_intentos = getattr(django_settings, 'MAX_INTENTOS_VERIFICACION', MAX_INTENTOS_VERIFICACION)
        resultado_depuracion = None
        if accion == 'rechazar' and perfil.intentos_verificacion >= max_intentos:
            resultado_depuracion = depurar_usuario_por_verificacion(
                perfil.usuario,
                admin_user=request.user,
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
            if not es_htmx:
                messages.warning(request, toast_msg)

        if resultado_depuracion != 'eliminada':
            Notificacion.objects.create(
                usuario=perfil.usuario,
                tipo='aprobacion' if accion == 'aprobar' else 'alerta',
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

    if es_htmx:
        return _htmx_verif_resp(toast_tipo, toast_msg)
    return destino
