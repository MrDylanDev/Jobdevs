import json
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from config.http import es_htmx as es_htmx_request
from config.http import espera_json
from contrataciones.services import datos_dashboard_cancelaciones
from disputas.services import datos_dashboard_disputas
from mensajes.models import Mensaje
from proyectos.models import CategoriaSolucion, Proyecto, Valoracion

from .. import selectors_empresa as selectors
from ..decorators import requiere_rol, requiere_usuario_activo
from ..models import PerfilEmpresa, Usuario
from ..utils import get_admin_id
from ._helpers import get_notificaciones_context
from .empresa_analytics import (
    build_escrow_metrics,
    build_ledger_analytics,
    build_stack_breakdown,
)
from .empresa_analytics import (
    build_inicio_activity_series as _build_inicio_activity_series,
)


@login_required
@requiere_usuario_activo
@requiere_rol('empresa', json_response=True, error_message='No autorizado')
def api_inicio_actividad_empresa(request):
    """Devuelve las series diarias reales de #inicio para actualización en vivo."""
    return JsonResponse(_build_inicio_activity_series(request.user))


@login_required
@requiere_usuario_activo
@requiere_rol('empresa')
def dashboard_empresa(request):
    usuario = request.user
    hoy = timezone.localdate()

    resumen = selectors.resumen_cuenta(usuario)
    ha_publicado = resumen['ha_publicado']
    ha_contratado = resumen['ha_contratado']

    en_desarrollo = selectors.proyectos_en_desarrollo(usuario)
    proyectos_roadmap, proxima_entrega_info = selectors.roadmap_proyectos(en_desarrollo['filas'], hoy)

    perfil = selectors.perfil_o_transitorio(usuario)
    mis_ofertas = selectors.ofertas_publicadas(usuario, hoy)
    onboarding = selectors.pasos_onboarding(perfil, ha_publicado, ha_contratado)
    valoraciones = selectors.valoraciones_recibidas(usuario)

    notificaciones_recientes, notificaciones_pendientes_count = get_notificaciones_context(usuario.id)

    # Módulo 8 / SCRUM-204: contratos digitales gestionados 100% in-situ desde el panel.
    mis_contratos_digitales = selectors.contratos_digitales(usuario)
    contratos_pendientes_firma_count = sum(
        1 for c in mis_contratos_digitales
        if not c.firmado_empresa and c.estado in ('borrador', 'pendiente_firma')
    )

    # Flujo Financiero y Fondos en Custodia (Command Center)
    escrow_ctx = build_escrow_metrics(mis_contratos_digitales)

    historial = selectors.historial_proyectos(usuario, request.GET.get('historial_estado', ''))

    # Métricas de Auditoría, Ledger (6m/12m) y distribución por área de solución
    ledger_ctx = build_ledger_analytics(usuario, mis_contratos_digitales, hoy)
    breakdown_stack, tiene_datos_reales_stack = build_stack_breakdown(usuario, mis_contratos_digitales)

    context = {
        'proyectos_roadmap': proyectos_roadmap,
        'proxima_entrega_info': proxima_entrega_info,
        **ledger_ctx,
        'breakdown_stack': breakdown_stack,
        'tiene_datos_reales_stack': tiene_datos_reales_stack,
        'inicio_activity_json': json.dumps(_build_inicio_activity_series(usuario, hoy=hoy)),
        'ha_publicado': ha_publicado,
        'ha_contratado': ha_contratado,
        'es_cuenta_nueva': not ha_publicado and not ha_contratado,
        'total_proyectos': len(mis_ofertas),
        'proyectos_activos': resumen['proyectos_activos'],
        'total_postulaciones': resumen['postulaciones_pendientes'],
        'total_contratados': resumen['contratados_activos'],
        'mis_ofertas': mis_ofertas,
        'fecha_minima_reapertura': (hoy + timedelta(days=1)).isoformat(),
        'total_vacantes_ofertas': sum(p.vacantes for p in mis_ofertas),
        'pasos_onboarding': onboarding['pasos'],
        'onboarding_completados': onboarding['completados'],
        'onboarding_porcentaje': onboarding['porcentaje'],
        'avances_pendientes_revision': en_desarrollo['avances_revision'],
        'total_avances_pendientes': en_desarrollo['total_avances'],
        'en_desarrollo_v': en_desarrollo['filas'],
        'colaboradores_activos': selectors.colaboradores_activos(usuario),
        'mis_contratos_digitales': mis_contratos_digitales,
        'contratos_pendientes_firma_count': contratos_pendientes_firma_count,
        **escrow_ctx,
        'historial': historial['finalizados'],
        'historial_inactivos': historial['inactivos'],
        'historial_inactivos_count': len(historial['inactivos']),
        'historial_por_estado': historial['por_estado'],
        'historial_estado_actual': historial['estado_actual'],
        'valoraciones_recibidas': valoraciones['lista'],
        'total_valoraciones': valoraciones['total'],
        'conteo_estrellas': valoraciones['conteo'],
        'porcentaje_estrellas': valoraciones['porcentaje'],
        'promedio_empresa': round(float(valoraciones['promedio']), 1),
        'postulaciones_pendientes': selectors.postulaciones_pendientes(usuario),
        'notificaciones': notificaciones_recientes,
        'notificaciones_pendientes_count': notificaciones_pendientes_count,
        'mensajes_no_leidos': Mensaje.objects.filter(receptor=usuario, leido=False).count(),
        'perfil': perfil,
        'tipos_persona': PerfilEmpresa.TIPO_PERSONA_CHOICES,
        'tipos_documento': PerfilEmpresa.TIPO_DOCUMENTO_CHOICES,
        'admin_id': get_admin_id(),
        'categorias_solucion': CategoriaSolucion.objects.filter(activo=True),
    }
    context.update(datos_dashboard_disputas(usuario, estado=request.GET.get('estado')))
    context.update(datos_dashboard_cancelaciones(usuario))
    context['disputas_activas_count'] = len(context['disputas_activas'])
    return render(request, 'empresa/empresa.html', context)


@login_required
@requiere_usuario_activo
def detalle_empresa(request, empresa_id):
    """
    Vista de perfil público institucional y reputación de la empresa (RF 3.1.2 / SCRUM-56).
    Permite a desarrolladores y usuarios consultar:
    - Información corporativa (razón social / nombre, sector, ciudad, descripción, logo).
    - Estado e insignia de verificación oficial (Empresa Verificada / Negocio Verificado / Sin Verificar).
    - Métricas de proyectos (publicados disponibles, en desarrollo, finalizados).
    - Resumen y desglose de reputación por estrellas.
    - Historial de comentarios previos y valoraciones realizadas por desarrolladores.
    - Proyectos abiertos actualmente disponibles para postulación.
    """
    empresa = get_object_or_404(Usuario, id=empresa_id, rol='empresa')
    perfil, _ = PerfilEmpresa.objects.get_or_create(usuario=empresa)

    # Reseñas dejadas por desarrolladores a esta empresa
    resenas = list(
        Valoracion.objects.filter(empresa=empresa, rol_evaluador='desarrollador')
        .select_related('desarrollador', 'desarrollador__perfil_desarrollador', 'proyecto')
        .order_by('-fecha')
    )

    from proyectos.services import (
        obtener_metricas_reputacion_empresa,
        serializar_metricas_reputacion,
    )

    total_resenas = len(resenas)
    metricas_reputacion = obtener_metricas_reputacion_empresa(empresa.id)
    promedio = float(metricas_reputacion['promedio_simple']) if metricas_reputacion['cantidad'] else 0.0

    # Desglose de estrellas para barra de distribución
    conteo_estrellas = {5: 0, 4: 0, 3: 0, 2: 0, 1: 0}
    for r in resenas:
        if r.puntuacion in conteo_estrellas:
            conteo_estrellas[r.puntuacion] += 1

    # Proyectos publicados abiertos de esta empresa
    proyectos_abiertos = list(
        Proyecto.objects.filter(empresa=empresa, estado='publicado')
        .select_related('categoria')
        .order_by('-fecha_publicacion')
    )
    proyectos_finalizados_count = Proyecto.objects.filter(empresa=empresa, estado='finalizado').count()
    proyectos_activos_count = Proyecto.objects.filter(empresa=empresa, estado='en_desarrollo').count()

    es_htmx = es_htmx_request(request, allow_format_param=True)
    quiere_json = espera_json(request, allow_format_param=True)

    if es_htmx or quiere_json:
        resenas_data = [
            {
                'desarrollador': r.desarrollador.nombre or r.desarrollador.username,
                'puntuacion': r.puntuacion,
                'comentario': r.comentario,
                'fecha': r.fecha.strftime('%d/%m/%Y'),
                'proyecto_titulo': r.proyecto.titulo,
            }
            for r in resenas[:5]
        ]
        logo_url = None
        if perfil.logo:
            try:
                logo_url = perfil.logo.url
            except (ValueError, OSError):
                logo_url = None

        nombre_empresa = perfil.nombre_empresa or empresa.nombre or empresa.username
        sector = perfil.sector or 'No especificado'
        ciudad = perfil.ciudad or 'No especificada'
        descripcion = perfil.descripcion or 'Sin descripción registrada.'
        promedio_redondeado = round(float(promedio), 1)

        if es_htmx:
            return render(request, 'empresa/partials/_modal_perfil_publico.html', {
                'empresa': empresa,
                'perfil': perfil,
                'nombre_empresa': nombre_empresa,
                'sector': sector,
                'ciudad': ciudad,
                'descripcion': descripcion,
                'badge_label': perfil.badge_info['label'] if perfil.badge_info else 'Sin verificar',
                'logo_url': logo_url,
                'promedio_reputacion': promedio_redondeado,
                'metricas_reputacion': metricas_reputacion,
                'total_resenas': total_resenas,
                'proyectos_activos_count': proyectos_activos_count,
                'proyectos_finalizados_count': proyectos_finalizados_count,
                'resenas_modal': resenas_data,
            })

        return JsonResponse({
            'ok': True,
            'empresa': {
                'id': empresa.id,
                'nombre': nombre_empresa,
                'username': empresa.username,
                'sector': sector,
                'ciudad': ciudad,
                'descripcion': descripcion,
                'es_verificada': perfil.es_verificada,
                'badge_label': perfil.badge_info['label'] if perfil.badge_info else 'Sin Verificar',
                'reputacion': promedio_redondeado,
                'reputacion_bayesiana': float(metricas_reputacion['reputacion']),
                'metricas_reputacion': serializar_metricas_reputacion(metricas_reputacion),
                'total_resenas': total_resenas,
                'proyectos_activos': proyectos_activos_count,
                'proyectos_finalizados': proyectos_finalizados_count,
                'logo_url': logo_url,
                'resenas': resenas_data,
            }
        })

    context = {
        'empresa': empresa,
        'perfil': perfil,
        'resenas': resenas,
        'total_resenas': total_resenas,
        'promedio_reputacion': round(float(promedio), 1),
        'metricas_reputacion': metricas_reputacion,
        'conteo_estrellas': conteo_estrellas,
        'proyectos_abiertos': proyectos_abiertos,
        'total_proyectos_abiertos': len(proyectos_abiertos),
        'proyectos_finalizados_count': proyectos_finalizados_count,
        'proyectos_activos_count': proyectos_activos_count,
    }
    return render(request, 'empresa/detalle_publico.html', context)

