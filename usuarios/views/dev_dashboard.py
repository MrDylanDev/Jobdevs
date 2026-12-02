
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from config.http import es_htmx as es_htmx_request
from config.http import espera_json
from contrataciones.models import Contratacion
from disputas.services import datos_dashboard_disputas
from favoritos.models import Favorito
from logs.services import registrar_auditoria
from mensajes.models import Mensaje
from proyectos.models import CategoriaSolucion, Proyecto, Valoracion

from .. import selectors_desarrollador as selectors
from ..decorators import requiere_rol, requiere_usuario_activo
from ..forms import PerfilDesarrolladorForm
from ..models import PerfilDesarrollador, Usuario
from ..utils import get_admin_id
from ._helpers import get_notificaciones_context

# Secciones navegables del dashboard (usadas para ?seccion= y el estado inicial).
SECCIONES_DASHBOARD = {
    'inicio', 'centro-chat', 'explorar', 'postulaciones', 'activos',
    'completados', 'contratos', 'favoritos', 'disputas', 'perfil',
}


def _manejar_post_perfil_dev(request, perfil):
    """Validate and persist developer profile updates for AJAX and HTML POST requests."""
    es_ajax = espera_json(request)
    perfil_form = PerfilDesarrolladorForm(
        request.POST, request.FILES, instance=perfil
    )
    if perfil_form.is_valid():
        perfil_form.save()
        registrar_auditoria(
            usuario=request.user,
            accion=f"Actualizó su perfil de {request.user.rol}",
            tabla_afectada=f"perfil_{request.user.rol}",
            registro_id=request.user.id,
        )
        if es_ajax:
            foto_url = perfil.foto_perfil.url if perfil.foto_perfil else ''
            return perfil_form, JsonResponse({
                'ok': True,
                'mensaje': 'Perfil actualizado correctamente',
                'nombre': request.user.nombre or request.user.username,
                'foto_url': foto_url,
            })
        messages.success(request, 'Perfil actualizado')
        return perfil_form, redirect(reverse('dashboard_desarrollador'))

    if es_ajax:
        return perfil_form, JsonResponse({
            'ok': False,
            'errores': {
                field: [str(e) for e in errs]
                for field, errs in perfil_form.errors.items()
            },
            'mensaje': 'Por favor corrige los errores del formulario.',
        }, status=400)

    return perfil_form, None


@login_required
@requiere_usuario_activo
@requiere_rol('desarrollador')
def dashboard_desarrollador(request):
    usuario = request.user
    metricas = selectors.metricas_basicas(usuario)
    postulaciones = selectors.postulaciones_desarrollador(usuario)
    contratos = selectors.contratos_desarrollador(usuario)
    cancelaciones = selectors.cancelaciones_desarrollador(usuario)

    ids_con_accion = selectors.ids_proyectos_con_accion(
        postulaciones['todas'], contratos['activos_q'], contratos['finalizados_q'],
    )
    favoritos = selectors.favoritos_disponibles(usuario, ids_con_accion)
    finalizados, pendientes_calificar = selectors.finalizados_con_valoracion(
        usuario, contratos['finalizados_q'],
    )
    proyectos_activos = selectors.proyectos_activos_equipo(usuario)
    conversaciones = selectors.conversaciones_chat(proyectos_activos, postulaciones['todas'])
    contratos_dig = selectors.contratos_digitales(usuario, request.GET.get('page_contratos', 1))

    notificaciones_recientes, notificaciones_pendientes_count = get_notificaciones_context(usuario.id)

    proyectos_explorar, proyectos_explorar_page, proyectos_explorar_total = selectors.proyectos_explorar(
        usuario, ids_con_accion,
        request.GET.get('page') or request.GET.get('page_explorar', 1),
    )

    from proyectos.services import obtener_metricas_reputacion_desarrollador

    metricas_reputacion_dev = obtener_metricas_reputacion_desarrollador(usuario.id)
    favoritos_ids = list(Favorito.objects.filter(desarrollador=usuario).values_list('proyecto_id', flat=True))
    categorias_solucion = list(CategoriaSolucion.objects.filter(activo=True).order_by('nombre'))

    perfil, _ = PerfilDesarrollador.objects.get_or_create(usuario=usuario)

    # Mi Perfil integrado en el dashboard (sin abrir otra página)
    perfil_form = PerfilDesarrolladorForm(instance=perfil)
    seccion_activa = request.GET.get('seccion', 'inicio')
    if seccion_activa not in SECCIONES_DASHBOARD:
        seccion_activa = 'inicio'
    if request.method == 'POST' and request.POST.get('accion') == 'perfil':
        perfil_form, post_response = _manejar_post_perfil_dev(request, perfil)
        if post_response is not None:
            return post_response
        seccion_activa = 'perfil'

    valores_verificacion = {
        'ficha': perfil.ficha or '',
        'programa_formacion': perfil.programa_formacion or '',
        'condicion_sena': perfil.condicion_sena or 'aprendiz',
        'metodo': 'automatica',
    }

    # Serie de actividad para la gráfica de evolución del dev (últimos 6 meses)
    from .dev_analytics import build_dev_activity_series

    serie_puntos, total_hitos_6m, total_posts_6m = build_dev_activity_series(
        usuario, postulaciones['todas']
    )

    presupuesto_total_dev = contratos_dig['presupuesto_total']
    proximo_proyecto, proxima_entrega = selectors.proximo_proyecto(proyectos_activos)

    context = {
        'serie_actividad_json': json.dumps(serie_puntos),
        'total_hitos_6m': total_hitos_6m,
        'total_posts_6m': total_posts_6m,
        'presupuesto_total_dev': presupuesto_total_dev,
        'presupuesto_total_dev_formateado': f"{int(presupuesto_total_dev):,}".replace(",", "."),
        'proximo_proyecto': proximo_proyecto,
        'proxima_entrega': proxima_entrega,
        'proyectos_explorar': proyectos_explorar,
        'proyectos_explorar_page': proyectos_explorar_page,
        'proyectos_explorar_total': proyectos_explorar_total,
        'categorias_solucion': categorias_solucion,
        'favoritos_ids': favoritos_ids,
        'proyectos_activos_count': metricas['activos'],
        'proyectos_completados': metricas['completados'],
        'calificacion_promedio': round(float(metricas['promedio']), 1) if metricas['promedio'] else 0,
        'metricas_reputacion': metricas_reputacion_dev,
        'favoritos_count': metricas['favoritos'],
        'nuevos_proyectos': Proyecto.objects.filter(estado='publicado').count(),
        'notificaciones': notificaciones_recientes,
        'notificaciones_pendientes_count': notificaciones_pendientes_count,
        'mensajes_no_leidos': Mensaje.objects.filter(receptor=usuario, leido=False).count(),
        'mis_proyectos_activos_v': proyectos_activos,
        'conversaciones_chat': conversaciones,
        'mis_proyectos_finalizados': finalizados,
        'contrataciones_pendientes_calificar': pendientes_calificar,
        'pendientes_calificar_empresa_count': len(pendientes_calificar),
        'mis_postulaciones': postulaciones['todas'],
        'postulaciones_vigentes': postulaciones['vigentes'],
        'postulaciones_en_evaluacion': postulaciones['en_evaluacion'],
        'postulaciones_historial': postulaciones['historial'],
        'postulaciones_vigentes_count': postulaciones['vigentes'].count(),
        'postulaciones_historial_count': postulaciones['historial'].count(),
        'postulaciones_revision_count': postulaciones['en_evaluacion'].count(),
        'contratos_vigentes': contratos['vigentes'],
        'contratos_historial': contratos['historial'],
        'mis_contratos_digitales': contratos_dig['items'],
        'contratos_digitales_page': contratos_dig['pagina'],
        'total_contratos_digitales': contratos_dig['total'],
        'contratos_pendientes_firma_count': contratos_dig['pendientes_firma'],
        'contratos_formalizados_count': contratos_dig['formalizados'],
        'contratos_vigentes_count': contratos_dig['total'],
        'solicitudes_cancelacion_dev': cancelaciones['solicitudes'],
        'contratos_cancelables_dev': cancelaciones['cancelables'],
        'cancelaciones_pendientes_dev_count': len(cancelaciones['pendientes']),
        'hitos_pendientes_count': sum(p.get('hitos_pendientes', 0) for p in proyectos_activos),
        'postulaciones_negociacion_count': postulaciones['vigentes'].filter(estado='en_negociacion').count(),
        'favoritos': favoritos,
        'perfil': perfil,
        'perfil_form': perfil_form,
        'seccion_activa': seccion_activa,
        'valores': valores_verificacion,
        'errores': {},
        'abrir_verificacion': request.GET.get('verificacion') == '1',
        'admin_id': get_admin_id(),
    }
    context.update(datos_dashboard_disputas(usuario, estado=request.GET.get('estado')))
    context['disputas_activas_count'] = len(context['disputas_activas'])
    return render(request, 'desarrollador/Desarrollador.html', context)


@login_required
@requiere_usuario_activo
def detalle_desarrollador(request, desarrollador_id):
    """
    Vista de perfil público y reputación del desarrollador (RF 5.3.1 / SCRUM-222).
    Permite consultar:
    - Identidad profesional: nombre, foto, insignia SENA, programa de formación, ficha.
    - Habilidades técnicas destacadas y enlace al portafolio.
    - Métricas de trayectoria: reputación promedio, reseñas recibidas y proyectos finalizados.
    - Testimonios y valoraciones dejados por las empresas contratantes.
    """
    desarrollador = get_object_or_404(Usuario, id=desarrollador_id, rol='desarrollador')
    perfil, _ = PerfilDesarrollador.objects.get_or_create(usuario=desarrollador)

    # Reseñas que las empresas dejaron a este desarrollador
    resenas = list(
        Valoracion.objects.filter(desarrollador=desarrollador, rol_evaluador='empresa')
        .select_related('empresa', 'empresa__perfil_empresa', 'proyecto')
        .order_by('-fecha')
    )

    from proyectos.services import (
        obtener_metricas_reputacion_desarrollador,
        serializar_metricas_reputacion,
    )

    total_resenas = len(resenas)
    metricas_reputacion = obtener_metricas_reputacion_desarrollador(desarrollador.id)
    promedio = float(metricas_reputacion['promedio_simple']) if metricas_reputacion['cantidad'] else 0.0

    # Desglose de estrellas (1 a 5) para la barra de distribución
    conteo_estrellas = {5: 0, 4: 0, 3: 0, 2: 0, 1: 0}
    for r in resenas:
        if r.puntuacion in conteo_estrellas:
            conteo_estrellas[r.puntuacion] += 1

    proyectos_finalizados_count = Contratacion.objects.filter(
        desarrollador=desarrollador, estado='finalizada'
    ).count()
    proyectos_activos_count = Contratacion.objects.filter(
        desarrollador=desarrollador, estado='activa'
    ).count()

    habilidades_lista = [
        h.strip() for h in (perfil.habilidades or '').split(',') if h.strip()
    ]

    es_htmx = es_htmx_request(request, allow_format_param=True)
    quiere_json = espera_json(request, allow_format_param=True)

    if es_htmx or quiere_json:
        foto_url = None
        if perfil.foto_perfil:
            try:
                foto_url = perfil.foto_perfil.url
            except (ValueError, OSError):
                foto_url = None

        resenas_data = [
            {
                'empresa': (
                    (r.empresa.perfil_empresa.nombre_empresa if hasattr(r.empresa, 'perfil_empresa') and r.empresa.perfil_empresa.nombre_empresa else None)
                    or r.empresa.nombre
                    or r.empresa.username
                ),
                'puntuacion': r.puntuacion,
                'comentario': r.comentario,
                'fecha': r.fecha.strftime('%d/%m/%Y'),
                'proyecto_titulo': r.proyecto.titulo,
            }
            for r in resenas[:5]
        ]

        nombre_desarrollador = desarrollador.nombre or desarrollador.username
        programa_formacion = perfil.programa_formacion or 'No especificado'
        ficha = perfil.ficha or 'Sin registrar'
        condicion_sena = (
            perfil.get_condicion_sena_display()
            if hasattr(perfil, 'get_condicion_sena_display')
            else 'Aprendiz'
        )
        badge_label = perfil.badge_info['label'] if perfil.badge_info else 'Sin verificar'
        promedio_redondeado = round(float(promedio), 1)

        if es_htmx:
            return render(request, 'desarrollador/partials/_modal_perfil_publico.html', {
                'desarrollador': desarrollador,
                'perfil': perfil,
                'nombre_desarrollador': nombre_desarrollador,
                'programa_formacion': programa_formacion,
                'ficha': ficha,
                'condicion_sena': condicion_sena,
                'badge_label': badge_label,
                'foto_url': foto_url,
                'habilidades_lista': habilidades_lista,
                'promedio_reputacion': promedio_redondeado,
                'metricas_reputacion': metricas_reputacion,
                'total_resenas': total_resenas,
                'proyectos_activos_count': proyectos_activos_count,
                'proyectos_finalizados_count': proyectos_finalizados_count,
                'resenas_modal': resenas_data,
            })

        return JsonResponse({
            'ok': True,
            'desarrollador': {
                'id': desarrollador.id,
                'nombre': nombre_desarrollador,
                'username': desarrollador.username,
                'programa_formacion': programa_formacion,
                'ficha': ficha,
                'condicion_sena': condicion_sena,
                'portafolio_url': perfil.portafolio_url or '',
                'habilidades': habilidades_lista,
                'es_verificado_sena': perfil.es_verificado_sena,
                'badge_label': badge_label,
                'reputacion': promedio_redondeado,
                'reputacion_bayesiana': float(metricas_reputacion['reputacion']),
                'metricas_reputacion': serializar_metricas_reputacion(metricas_reputacion),
                'total_resenas': total_resenas,
                'proyectos_activos': proyectos_activos_count,
                'proyectos_finalizados': proyectos_finalizados_count,
                'foto_url': foto_url,
                'resenas': resenas_data,
            }
        })

    context = {
        'desarrollador': desarrollador,
        'perfil': perfil,
        'resenas': resenas,
        'total_resenas': total_resenas,
        'promedio_reputacion': round(float(promedio), 1),
        'metricas_reputacion': metricas_reputacion,
        'conteo_estrellas': conteo_estrellas,
        'proyectos_finalizados_count': proyectos_finalizados_count,
        'habilidades_lista': habilidades_lista,
    }
    return render(request, 'desarrollador/detalle_publico.html', context)
