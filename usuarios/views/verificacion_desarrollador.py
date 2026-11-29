"""SENA developer identity verification views and admin resolution."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from ..decorators import requiere_rol, requiere_usuario_activo
from ..models import PerfilDesarrollador
from ..services_sena import (
    admin_resolver_verificacion_desarrollador as resolver_desarrollador_sena_service,
)
from ..services_sena import (
    solicitar_verificacion_manual_desarrollador,
    verificar_desarrollador_automatico,
)
from .admin_sections import (
    _contexto_sec_verificaciones,
    _es_htmx_request,
    _htmx_admin_section_response,
)


def _respuesta_verificacion_inline(perfil, ok, mensaje='', errores=None, valores=None):
    """Respuesta JSON para el modal de verificación embebido en el dashboard."""
    perfil.refresh_from_db()
    return JsonResponse(
        {
            'ok': ok,
            'mensaje': mensaje,
            'errores': errores or {},
            'valores': valores or {},
            'estado': perfil.estado_verificacion,
            'badge': perfil.badge_info.get('label', ''),
            'verificado': bool(perfil.es_verificado_sena),
        },
        status=200 if ok else 400,
    )


@login_required
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_resolver_verificacion_desarrollador(request, perfil_id):
    """Aprueba o rechaza una solicitud de verificación manual de aprendiz SENA (solo administrador)."""

    destino = redirect(reverse('dashboard_admin') + '?section=verificacionDevsSection')
    accion = request.POST.get('accion', '').strip()
    notas = request.POST.get('notas', '').strip()

    ok, msg = resolver_desarrollador_sena_service(
        perfil_id=perfil_id,
        admin_user=request.user,
        accion=accion,
        notas=notas,
        dashboard_url=request.build_absolute_uri(reverse('solicitar_verificacion_desarrollador')),
    )
    if ok:
        toast_tipo = 'success' if accion == 'aprobar' else 'info'
    else:
        toast_tipo = 'error'

    if _es_htmx_request(request):
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_verificaciones.html',
            _contexto_sec_verificaciones(active_section='verificacionDevsSection'),
            toast_tipo,
            msg,
        )

    if ok:
        if accion == 'aprobar':
            messages.success(request, msg)
        else:
            messages.info(request, msg)
    else:
        messages.error(request, msg)

    return destino


@login_required
@requiere_usuario_activo
@requiere_rol('desarrollador', raise_exception=True)
def solicitar_verificacion_desarrollador(request):
    """Permite al desarrollador verificar su identidad SENA de forma automática o manual."""

    perfil, _ = PerfilDesarrollador.objects.get_or_create(usuario=request.user)
    # El dashboard envía el formulario del modal; en ese caso respondemos JSON
    # para no abandonar nunca la página del panel.
    es_inline = request.POST.get('origen') == 'dashboard'

    if request.method == 'POST':
        if perfil.estado_verificacion == 'verificado':
            msg = 'Tu perfil ya se encuentra verificado como aprendiz SENA.'
            if es_inline:
                return _respuesta_verificacion_inline(perfil, True, msg)
            messages.info(request, msg)
            return redirect('solicitar_verificacion_desarrollador')
        if perfil.estado_verificacion == 'en_revision':
            msg = (
                'Tu solicitud ya se encuentra en revisión administrativa. '
                'No es posible modificarla hasta obtener una respuesta.'
            )
            if es_inline:
                return _respuesta_verificacion_inline(perfil, False, msg)
            messages.warning(request, msg)
            return redirect('solicitar_verificacion_desarrollador')

        metodo = request.POST.get('metodo', 'automatica').strip()
        condicion = request.POST.get('condicion_sena', 'aprendiz').strip()
        ficha = request.POST.get('ficha', '').strip()
        programa = request.POST.get('programa_formacion', '').strip()

        if metodo == 'automatica':
            ok, msg = verificar_desarrollador_automatico(
                perfil=perfil,
                numero_ficha=ficha,
                programa_formacion=programa,
                usuario_solicitante=request.user,
            )
            if ok:
                if es_inline:
                    return _respuesta_verificacion_inline(perfil, True, msg)
                messages.success(request, msg)
                return redirect('solicitar_verificacion_desarrollador')
            errores = {'ficha': msg}
            valores = {
                'ficha': ficha,
                'programa_formacion': programa,
                'metodo': metodo,
                'condicion_sena': condicion,
            }
            if es_inline:
                return _respuesta_verificacion_inline(perfil, False, msg, errores, valores)
            return render(request, 'desarrollador/verificacion.html', {
                'perfil': perfil,
                'errores': errores,
                'valores': valores,
            })

        elif metodo == 'manual':
            archivo = request.FILES.get('documento_soporte')
            ok, msg, errores = solicitar_verificacion_manual_desarrollador(
                perfil=perfil,
                numero_ficha=ficha,
                programa_formacion=programa,
                documento_soporte=archivo,
                usuario_solicitante=request.user,
                condicion_sena=condicion,
            )
            valores = {
                'ficha': ficha,
                'programa_formacion': programa,
                'metodo': metodo,
                'condicion_sena': condicion,
            }
            if ok:
                if es_inline:
                    return _respuesta_verificacion_inline(perfil, True, msg)
                messages.success(request, msg)
                return redirect('solicitar_verificacion_desarrollador')
            if es_inline:
                return _respuesta_verificacion_inline(perfil, False, msg, errores, valores)
            return render(request, 'desarrollador/verificacion.html', {
                'perfil': perfil,
                'errores': errores,
                'valores': valores,
            })
        else:
            msg = 'Método de verificación no válido.'
            if es_inline:
                return _respuesta_verificacion_inline(perfil, False, msg)
            messages.error(request, msg)
            return redirect('solicitar_verificacion_desarrollador')

    valores = {
        'ficha': perfil.ficha or '',
        'programa_formacion': perfil.programa_formacion or '',
        'condicion_sena': perfil.condicion_sena or 'aprendiz',
        'metodo': 'automatica',
    }
    return render(request, 'desarrollador/verificacion.html', {
        'perfil': perfil,
        'errores': {},
        'valores': valores,
    })
