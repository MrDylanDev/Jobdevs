import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from logs.services import registrar_auditoria
from notificaciones.services import depurar_notificaciones, notificar_usuario
from postulaciones import services as postulaciones_services
from proyectos.models import Proyecto
from proyectos.services import (
    regularizar_cierre_historico,
)

from .. import selectors_admin as selectors
from ..decorators import requiere_rol, requiere_usuario_activo
from ..models import Usuario
from ..utils import get_admin_ids, invalidar_sesiones_activas_usuario
from ._helpers import cached_or_compute, get_notificaciones_context
from .admin_sections import (
    _contexto_sec_chat_config,
    _contexto_sec_proyectos,
    _contexto_sec_verificaciones,
    _es_htmx_request,
    _htmx_admin_section_response,
)
from .admin_sena import (
    admin_crear_excepcion_ficha_sena,
    admin_crear_ficha_sena,
    admin_revocar_excepcion_ficha_sena,
    admin_toggle_ficha_sena,
)

__all__ = [
    '_contexto_sec_chat_config',
    '_contexto_sec_proyectos',
    '_contexto_sec_verificaciones',
    '_es_htmx_request',
    '_htmx_admin_section_response',
    'admin_actualizar_configuracion_negociacion',
    'admin_crear_excepcion_ficha_sena',
    'admin_crear_ficha_sena',
    'admin_depurar_notificaciones',
    'admin_reactivar_proyecto',
    'admin_regularizar_cierre_proyecto',
    'admin_revocar_excepcion_ficha_sena',
    'admin_toggle_ficha_sena',
    'admin_toggle_usuario',
    'dashboard_admin',
]


@login_required
@requiere_usuario_activo
@requiere_rol('administrador')
def dashboard_admin(request):
    # RNF-10: agregados globales cacheados (TTL 60s) — son consultas de solo
    # lectura sobre tablas completas, las más costosas con +10.000 registros.
    user_stats, proy_stats, post_pen, promedio_global, p_ret = cached_or_compute(
        'admin:global_stats', 60, selectors.calcular_estadisticas_globales
    )
    # Durante un despliegue puede sobrevivir hasta 60 s el esquema anterior.
    # Mantener la clave compartida conserva la invalidación de admin_api.
    if 'total_usuarios' not in user_stats or 'total_proyectos' not in proy_stats:
        user_stats, proy_stats, post_pen, promedio_global, p_ret = selectors.calcular_estadisticas_globales()

    user_q = request.GET.get('user_q', '').strip()
    user_rol = request.GET.get('user_rol', '').strip()
    user_estado = request.GET.get('user_estado', '').strip()
    fecha_desde = request.GET.get('fecha_desde', '').strip()
    fecha_hasta = request.GET.get('fecha_hasta', '').strip()

    usuarios_qs = selectors.usuarios_filtrados(
        texto=user_q, rol=user_rol, estado=user_estado,
        fecha_desde=fecha_desde, fecha_hasta=fecha_hasta,
    )
    usuarios_lista = Paginator(usuarios_qs, 25).get_page(request.GET.get('user_page', 1))

    admin_ids = get_admin_ids()
    ranking_top, ranking_bajo = selectors.ranking_desarrolladores()
    ranking_empresas_top, ranking_empresas_bajo = selectors.ranking_empresas()
    notificaciones_admin, notificaciones_pendientes_count = get_notificaciones_context(request.user.id)

    context = {
        'tendencia_mensual_json': json.dumps(selectors.tendencia_6_meses()),
        'total_usuarios': user_stats['total_usuarios'],
        'total_devs': user_stats['total_devs'],
        'total_empresas': user_stats['total_empresas'],
        'empresas_activas': user_stats['empresas_activas'],
        'desarrolladores_activos': user_stats['desarrolladores_activos'],
        'usuarios_activos': user_stats['usuarios_activos'],
        'post_pen': post_pen,
        'promedio_global': promedio_global,
        'usuarios_todos': usuarios_lista,
        'user_q': user_q,
        'user_rol': user_rol,
        'user_estado': user_estado,
        'fecha_desde': fecha_desde,
        'fecha_hasta': fecha_hasta,
        'usuarios_inactivos': user_stats['inactivos'],
        'usuarios_suspendidos': user_stats['suspendidos'],
        'logs_auditoria': selectors.logs_recientes(),
        'ranking_talento': ranking_top,
        'ranking_bajo': ranking_bajo,
        'ranking_empresas': ranking_empresas_top,
        'ranking_empresas_bajo': ranking_empresas_bajo,
        'resenas_auditoria': selectors.resenas_recientes(),
        'salud_global': (promedio_global, p_ret),
        'notificaciones': notificaciones_admin,
        'notificaciones_pendientes_count': notificaciones_pendientes_count,
        'admin_id': request.user.id,
        'admin_ids': list(admin_ids),
    }
    context.update(_contexto_sec_verificaciones())
    context.update(_contexto_sec_proyectos(request, proy_stats=proy_stats, p_ret=p_ret))
    context.update(_contexto_sec_chat_config(incluir_catalogo_y_chat=True, admin_ids=admin_ids))
    return render(request, 'administrador/Administrador.html', context)


@login_required
@requiere_usuario_activo
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_actualizar_configuracion_negociacion(request):
    try:
        plazo_dias = int(request.POST.get('plazo_dias', ''))
        postulaciones_services.actualizar_plazo_negociacion_dias(
            plazo_dias, request.user
        )
        toast_tipo = 'success'
        toast_msg = 'Plazo global de negociación actualizado.'
    except (TypeError, ValueError, ValidationError) as exc:
        mensaje = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
        toast_tipo = 'error'
        toast_msg = mensaje or 'El plazo debe estar entre 1 y 30 días.'

    if _es_htmx_request(request):
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_chat_config.html',
            _contexto_sec_chat_config(active_section='configSection'),
            toast_tipo,
            toast_msg,
        )

    if toast_tipo == 'success':
        messages.success(request, toast_msg)
    else:
        messages.error(request, toast_msg)
    return redirect(reverse('dashboard_admin') + '?section=configSection')


@login_required
@requiere_usuario_activo
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_regularizar_cierre_proyecto(request, proyecto_id):

    destino = redirect(reverse('dashboard_admin') + '?section=projectsSection')
    fecha_cierre = parse_datetime(request.POST.get('fecha_cierre', ''))
    if fecha_cierre is not None and timezone.is_naive(fecha_cierre):
        fecha_cierre = timezone.make_aware(fecha_cierre, timezone.get_current_timezone())

    try:
        regularizar_cierre_historico(
            proyecto_id=proyecto_id,
            fecha_cierre=fecha_cierre,
            motivo=request.POST.get('motivo', ''),
            referencia_evidencia=request.POST.get('referencia_evidencia', ''),
            registrado_por=request.user,
        )
    except Proyecto.DoesNotExist:
        raise Http404 from None
    except ValidationError as exc:
        toast_tipo = 'error'
        toast_msg = ' '.join(exc.messages)
    else:
        toast_tipo = 'success'
        toast_msg = 'Fecha de cierre histórico registrada con auditoría.'

    if _es_htmx_request(request):
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_proyectos.html',
            _contexto_sec_proyectos(active_section='projectsSection'),
            toast_tipo,
            toast_msg,
        )

    if toast_tipo == 'success':
        messages.success(request, toast_msg)
    else:
        messages.error(request, toast_msg)
    return destino


@login_required
@require_POST
@requiere_rol('administrador')
def admin_toggle_usuario(request, usuario_id):
    user = get_object_or_404(Usuario, id=usuario_id)

    if user.id == request.user.id:
        messages.error(request, 'No puedes suspender tu propia cuenta.')
        return redirect(f"{reverse('dashboard_admin')}?section=usersSection")

    if user.rol == 'administrador':
        messages.error(request, 'No puedes modificar la cuenta de otro administrador desde el panel.')
        return redirect(f"{reverse('dashboard_admin')}?section=usersSection")

    if user.estado == 'activo':
        user.estado = 'inactivo'
        user.is_active = False
        user.bloqueado_por_intentos = False
        invalidar_sesiones_activas_usuario(user.id)
    else:
        user.estado = 'activo'
        user.is_active = True
        user.intentos_fallidos = 0
        user.bloqueado_por_intentos = False
        
    user.save()
    registrar_auditoria(
        usuario=request.user,
        accion=f"Cambió estado del usuario {user.username} a {user.estado}",
        tabla_afectada='usuarios',
        registro_id=user.id,
    )
    from .admin_api import invalidar_cache_administradores
    invalidar_cache_administradores()
    messages.info(request, f"Estado del usuario {user.username} actualizado a {user.estado}.")
    return redirect(reverse('dashboard_admin') + '?section=usersSection')


@login_required
@require_POST
def admin_reactivar_proyecto(request, proyecto_id):
    if request.user.rol != 'administrador':
        messages.error(request, "Acceso denegado.")
        return redirect('inicio')
    
    with transaction.atomic():
        proyecto = Proyecto.objects.select_for_update().get(id=proyecto_id)
        
        if proyecto.estado != 'finalizado':
            messages.warning(request, "Solo se puede crear una continuación desde un proyecto finalizado.")
            return redirect('ver_avances', proyecto_id=proyecto.id)

        if proyecto.proyectos_sucesores.exists():
            messages.info(request, "Este proyecto ya tiene una continuación publicada.")
            return redirect('ver_avances', proyecto_id=proyecto.id)

        sucesor = Proyecto.objects.create(
            empresa=proyecto.empresa,
            titulo=f'Continuación de {proyecto.titulo}'[:200],
            descripcion=proyecto.descripcion,
            tipo_solucion=proyecto.tipo_solucion,
            categoria=proyecto.categoria,
            prioridad=proyecto.prioridad,
            modalidad=proyecto.modalidad,
            ciudad=proyecto.ciudad,
            vacantes=proyecto.vacantes,
            estado='publicado',
            proyecto_origen=proyecto,
        )
        # Publicación inicial independiente: no hay estado anterior.
        sucesor.historial_estados.create(
            estado_anterior=None,
            estado_nuevo='publicado',
            cambiado_por=request.user,
        )
        registrar_auditoria(
            usuario=request.user,
            accion=f"Creó el proyecto sucesor '{sucesor.titulo}' sin reactivar '{proyecto.titulo}'",
            tabla_afectada='proyectos',
            registro_id=sucesor.pk,
            valor_anterior=f'proyecto_origen={proyecto.pk}; estado=finalizado',
            valor_nuevo='estado=publicado; contratos=0',
        )
        notificar_usuario(
            usuario=proyecto.empresa,
            proyecto=sucesor,
            tipo='avance',
            mensaje=(
                f"Se creó '{sucesor.titulo}' como continuación independiente. "
                'Revisa fechas y condiciones antes de recibir postulaciones.'
            ),
        )

    messages.success(
        request,
        f"Se creó '{sucesor.titulo}'. El proyecto finalizado y sus contratos no se modificaron.",
    )
    return redirect('ver_avances', proyecto_id=sucesor.id)


@login_required
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_depurar_notificaciones(request):
    """SCRUM-316 (HU-A16): depura notificaciones antiguas desde el panel admin."""

    destino = reverse('dashboard_admin') + '?section=reportsSection'

    try:
        dias = int(request.POST.get('dias', 90))
    except (TypeError, ValueError):
        dias = 90
    if dias < 0:
        msg = 'Los días deben ser un entero positivo o cero.'
        if _es_htmx_request(request):
            return _htmx_admin_section_response(
                request,
                'administrador/partials/_sec_chat_config.html',
                _contexto_sec_chat_config(active_section='configSection'),
                'error',
                msg,
            )
        messages.error(request, msg)
        return redirect(destino)

    incluir_no_leidas = request.POST.get('incluir_no_leidas') in ('on', 'true', '1')
    dry_run = request.POST.get('dry_run') in ('on', 'true', '1')

    borradas = depurar_notificaciones(
        dias=dias, incluir_no_leidas=incluir_no_leidas, dry_run=dry_run
    )

    accion = (
        f"Simulación de depuración: {borradas} elegibles (> {dias} días)"
        if dry_run else
        f"Depuración de notificaciones: {borradas} eliminadas (> {dias} días)"
    )
    registrar_auditoria(
        usuario=request.user,
        accion=accion[:300],
        tabla_afectada='notificaciones',
    )
    msg = (
        f"Simulación: {borradas} notificaciones elegibles; no se eliminó ninguna."
        if dry_run else
        f"Se depuraron {borradas} notificaciones antiguas exitosamente."
    )
    if _es_htmx_request(request):
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_chat_config.html',
            _contexto_sec_chat_config(active_section='configSection'),
            'success',
            msg,
        )
    messages.success(request, msg)
    return redirect(destino)

