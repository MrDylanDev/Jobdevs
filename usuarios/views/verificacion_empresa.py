"""Company NIT/identity verification views and admin resolution."""

import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from ..decorators import requiere_rol, requiere_usuario_activo
from ..models import PerfilEmpresa
from ..services_verificacion import (
    registrar_solicitud_verificacion_empresa,
    resolver_verificacion_empresa,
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
            registrar_solicitud_verificacion_empresa(perfil, request.user, datos)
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

    _, toast_tipo, toast_msg = resolver_verificacion_empresa(
        perfil_id=perfil_id,
        admin_user=request.user,
        accion=accion,
        notas=notas,
        dashboard_url=request.build_absolute_uri(reverse('solicitar_verificacion_empresa')),
    )

    if es_htmx:
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_verificaciones.html',
            _contexto_sec_verificaciones(active_section='verificacionEmpresasSection'),
            toast_tipo,
            toast_msg,
        )

    getattr(messages, toast_tipo, messages.info)(request, toast_msg)
    return destino
