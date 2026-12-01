import json
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Prefetch, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone

from avances.models import Avance
from config.http import es_htmx as es_htmx_request
from config.http import espera_json
from contrataciones.models import Contratacion, ContratoDigital
from contrataciones.services import datos_dashboard_cancelaciones
from disputas.services import datos_dashboard_disputas
from mensajes.models import Mensaje
from postulaciones.models import Postulacion
from proyectos.models import CategoriaSolucion, Entregable, Proyecto, Valoracion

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

# SCRUM-228 (RF 2.2.1): estados que representan proyectos fuera del ciclo activo.
ESTADOS_HISTORIAL = ('finalizado', 'rechazado', 'inactivo', 'en_disputa')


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
    
    hoy = timezone.localdate()
    resumen_proyectos = Proyecto.objects.filter(empresa=request.user).aggregate(
        total=Count('id', distinct=True),
        activos=Count('id', filter=Q(estado='en_desarrollo'), distinct=True),
        postulaciones_pendientes=Count(
            'postulaciones',
            filter=Q(
                postulaciones__estado='pendiente',
                estado__in=['publicado', 'en_desarrollo'],
            ),
        ),
    )
    resumen_contratos = Contratacion.objects.filter(empresa=request.user).aggregate(
        total=Count('id'),
        activos=Count('id', filter=Q(estado='activa')),
    )
    p_act = resumen_proyectos['activos']
    dev_con = resumen_contratos['activos']
    ha_publicado = resumen_proyectos['total'] > 0
    ha_contratado = resumen_contratos['total'] > 0
    post_pen = resumen_proyectos['postulaciones_pendientes']

    en_desarrollo_qs = Proyecto.objects.filter(
        empresa=request.user, estado__in=['en_desarrollo', 'en_revision']
    ).select_related('categoria').annotate(
        hitos_completados=Count('entregables', filter=Q(entregables__estado='completado')),
        hitos_totales=Count('entregables'),
    ).prefetch_related(
        Prefetch('contrataciones',
            queryset=Contratacion.objects.filter(estado='activa').select_related('desarrollador'),
            to_attr='contratos_activos'),
        Prefetch('entregables',
            queryset=Entregable.objects.order_by('fecha_creacion'),
            to_attr='lista_hitos'),
    )
    # RNF-10: precarga los conteos de postulaciones 'en_negociacion' en una
    # sola query en lugar de una consulta por proyecto (evita N+1).
    en_desarrollo_list = list(en_desarrollo_qs)
    negociacion_counts = dict(
        Postulacion.objects.filter(
            proyecto_id__in=[p.id for p in en_desarrollo_list],
            estado='en_negociacion',
        ).values('proyecto_id').annotate(c=Count('id')).values_list('proyecto_id', 'c')
    )
    avances_pendientes = list(
        Avance.objects.filter(
            proyecto_id__in=[p.id for p in en_desarrollo_list],
            estado='pendiente'
        ).select_related('desarrollador', 'entregable', 'proyecto').order_by('-fecha_hora')
    )
    avances_pendientes_revision = [
        {
            'id': a.id,
            'proyecto_id': a.proyecto_id,
            'proyecto_titulo': a.proyecto.titulo if a.proyecto else '',
            'entregable_id': a.entregable_id,
            'entregable_titulo': a.entregable.titulo if a.entregable else '',
            'desarrollador_nombre': (a.desarrollador.nombre or a.desarrollador.username) if a.desarrollador else '',
            'descripcion': a.descripcion,
            'archivo_url': a.evidencia_url,
            'archivo_adjunto': reverse('descargar_archivo_avance', args=[a.id]) if a.archivo_adjunto else None,
            'fecha_hora': a.fecha_hora,
        }
        for a in avances_pendientes
    ]
    total_avances_pendientes = len(avances_pendientes_revision)
    avances_map = {}
    for a in avances_pendientes:
        if a.proyecto_id not in avances_map:
            avances_map[a.proyecto_id] = a

    en_desarrollo_v = []
    for p in en_desarrollo_list:
        dev_ids = [c.desarrollador_id for c in p.contratos_activos]
        dev_nombres = ', '.join([c.desarrollador.nombre for c in p.contratos_activos])
        cupos_comprometidos = len(dev_ids) + negociacion_counts.get(p.id, 0)
        vacantes_disponibles = max(0, p.vacantes - cupos_comprometidos) if p.estado == 'en_desarrollo' else 0
        ap = avances_map.get(p.id)
        en_desarrollo_v.append({
            'proyecto_id': p.id,
            'titulo': p.titulo,
            'desarrolladores': dev_nombres,
            'hitos_completados': p.hitos_completados,
            'hitos_totales': p.hitos_totales,
            'lista_hitos': [
                {
                    'id': h.id,
                    'titulo': h.titulo,
                    'estado': h.estado,
                    'descripcion': h.descripcion,
                }
                for h in getattr(p, 'lista_hitos', [])
            ],
            'avance_pendiente': {
                'id': ap.id,
                'entregable_titulo': ap.entregable.titulo if ap.entregable else '',
                'desarrollador_nombre': ap.desarrollador.nombre if ap.desarrollador else '',
                'descripcion': ap.descripcion,
                'archivo_url': ap.evidencia_url,
                'archivo_adjunto': reverse('descargar_archivo_avance', args=[ap.id]) if ap.archivo_adjunto else None,
                'fecha_hora': ap.fecha_hora,
            } if ap else None,
            'ultimo_avance': None,
            'fecha_fin': p.fecha_cumplimiento,
            'cumplimiento_vencido': bool(
                p.fecha_cumplimiento and p.fecha_cumplimiento < timezone.localdate()
            ),
            'estado': p.estado,
            'ids': ','.join(map(str, dev_ids)),
            'primer_dev_id': dev_ids[0] if dev_ids else None,
            'num_desarrolladores': len(dev_ids),
            'permite_edicion_basica': p.estado in ('en_desarrollo', 'en_revision'),
            'vacantes_totales': p.vacantes,
            'vacantes_disponibles': vacantes_disponibles,
        })

    # Información de próxima entrega técnica y roadmap por proyecto (Command Center)
    proyectos_roadmap = []
    for idx, p in enumerate(en_desarrollo_v):
        hito_activo = None
        for h in p.get('lista_hitos', []):
            if h['estado'] in ('en_revision', 'pendiente'):
                hito_activo = h
                break

        dias_restantes = None
        if p.get('fecha_fin'):
            dias_restantes = (p['fecha_fin'] - hoy).days

        pct = round(p['hitos_completados'] / p['hitos_totales'] * 100) if p['hitos_totales'] > 0 else 0

        proyectos_roadmap.append({
            'proyecto_id': p['proyecto_id'],
            'titulo': p['titulo'],
            'hitos_completados': p['hitos_completados'],
            'hitos_totales': p['hitos_totales'],
            'porcentaje': pct,
            'dias_restantes': dias_restantes,
            'vencido': dias_restantes is not None and dias_restantes < 0,
            'hito_activo_titulo': hito_activo['titulo'] if hito_activo else 'Entregable técnico final',
            'fecha': p.get('fecha_fin'),
            'hitos': p.get('lista_hitos', []),
            'es_primero': idx == 0,
        })
    proxima_entrega_info = proyectos_roadmap[0] if proyectos_roadmap else None

    # El GET del dashboard no debe crear datos. Los registros normales ya
    # reciben su perfil en el formulario de registro; para cuentas heredadas
    # sin perfil basta una instancia transitoria con los valores por defecto.
    perfil = (
        PerfilEmpresa.objects.filter(usuario=request.user).first()
        or PerfilEmpresa(usuario=request.user)
    )
    mis_ofertas = list(
        Proyecto.objects.filter(empresa=request.user, estado='publicado')
        .select_related('categoria')
        .annotate(
            num_candidatos=Count(
                'postulaciones',
                filter=Q(postulaciones__estado__in=['pendiente', 'en_negociacion']),
                distinct=True
            ),
            num_pendientes=Count(
                'postulaciones',
                filter=Q(postulaciones__estado='pendiente'),
                distinct=True
            ),
            num_contratos=Count('contrataciones', distinct=True),
            num_contratos_cancelados=Count(
                'contrataciones', filter=Q(contrataciones__estado='cancelada'),
                distinct=True,
            ),
            num_contratos_activos=Count(
                'contrataciones', filter=Q(contrataciones__estado='activa'),
                distinct=True,
            ),
            num_negociaciones=Count(
                'postulaciones',
                filter=Q(postulaciones__estado='en_negociacion'), distinct=True,
            ),
        )
        .order_by('-fecha_publicacion')
    )
    p_pub = len(mis_ofertas)
    total_vacantes_ofertas = sum(p.vacantes for p in mis_ofertas)

    # RF 2.2.1: marca las convocatorias que cierran en las próximas 48 horas.
    hoy = timezone.localdate()
    limite_48h = hoy + timedelta(days=2)
    for proyecto in mis_ofertas:
        proyecto.cierra_pronto = bool(
            proyecto.fecha_limite and hoy <= proyecto.fecha_limite <= limite_48h
        )
        proyecto.puede_reabrir = bool(
            proyecto.fecha_limite and proyecto.fecha_limite < hoy
            and proyecto.num_contratos_cancelados
            and proyecto.vacantes > proyecto.num_contratos_activos + proyecto.num_negociaciones
        )

    # Onboarding: 4 pasos iniciales para que la empresa active su cuenta.
    pasos_onboarding = [
        {
            'clave': 'perfil',
            'titulo': 'Completa el perfil de tu empresa',
            'descripcion': 'Añade el logo y una descripción que genere confianza en el talento.',
            'completado': bool(perfil.logo and (perfil.descripcion or '').strip()),
            'en_revision': False,
        },
        {
            'clave': 'verificacion',
            'titulo': 'Verifica tu NIT',
            'descripcion': 'Obtén el sello de empresa verificada y publica con mayor respaldo.',
            'completado': perfil.estado_verificacion == 'verificada',
            'en_revision': perfil.estado_verificacion == 'en_revision',
        },
        {
            'clave': 'publicar',
            'titulo': 'Publica tu primera convocatoria',
            'descripcion': 'Describe tu proyecto y encuentra el talento que necesitas.',
            'completado': ha_publicado,
            'en_revision': False,
        },
        {
            'clave': 'contratar',
            'titulo': 'Contrata tu primer talento',
            'descripcion': 'Inicia un contrato activo con un desarrollador de la plataforma.',
            'completado': ha_contratado,
            'en_revision': False,
        },
    ]
    onboarding_completados = sum(1 for paso in pasos_onboarding if paso['completado'])
    total_pasos_onboarding = len(pasos_onboarding)
    onboarding_porcentaje = round((onboarding_completados / total_pasos_onboarding) * 100)
    
    postulaciones_pendientes_obj = Postulacion.objects.filter(
        proyecto__empresa=request.user, 
        estado='pendiente',
        proyecto__estado__in=['publicado', 'en_desarrollo']
    )
    admin_id = get_admin_id()

    valoraciones_dev = list(
        Valoracion.objects.filter(empresa=request.user, rol_evaluador='desarrollador')
        .select_related('desarrollador', 'desarrollador__perfil_desarrollador', 'proyecto')
        .order_by('-fecha')
    )
    total_valoraciones = len(valoraciones_dev)
    promedio_empresa = (
        sum(v.puntuacion for v in valoraciones_dev) / total_valoraciones
        if total_valoraciones > 0 else 0.0
    )

    conteo_estrellas = {5: 0, 4: 0, 3: 0, 2: 0, 1: 0}
    for val in valoraciones_dev:
        if val.puntuacion in conteo_estrellas:
            conteo_estrellas[val.puntuacion] += 1
    porcentaje_estrellas = {
        k: round((conteo_estrellas[k] / total_valoraciones) * 100) if total_valoraciones > 0 else 0
        for k in conteo_estrellas
    }

    notificaciones_recientes, notificaciones_pendientes_count = get_notificaciones_context(request.user.id)

    colaboradores_activos = Contratacion.objects.filter(
        empresa=request.user, 
        estado='activa',
        proyecto__estado='en_desarrollo'
    ).select_related('desarrollador__perfil_desarrollador', 'proyecto')

    # Módulo 8 / SCRUM-204: contratos digitales gestionados 100% in-situ desde el panel.
    mis_contratos_digitales = ContratoDigital.objects.filter(
        postulacion__proyecto__empresa=request.user
    ).select_related(
        'postulacion__proyecto',
        'postulacion__desarrollador',
        'postulacion__desarrollador__perfil_desarrollador',
        'contratacion',
    ).order_by('-fecha_actualizacion')
    contratos_pendientes_firma_count = sum(
        1 for c in mis_contratos_digitales
        if not c.firmado_empresa and c.estado in ('borrador', 'pendiente_firma')
    )

    # Flujo Financiero y Fondos en Custodia (Command Center)
    escrow_ctx = build_escrow_metrics(mis_contratos_digitales)

    historial_v = Proyecto.objects.filter(
        empresa=request.user, 
        estado='finalizado'
    ).select_related('categoria').annotate(num_desarrolladores=Count('contrataciones')).prefetch_related('contrataciones__desarrollador').order_by('-fecha_publicacion')

    # SCRUM-228 (RF 2.2.1): historial completo (finalizado, rechazado, inactivo,
    # en_disputa) con filtro opcional por estado vía GET 'historial_estado'.
    historial_estado_actual = request.GET.get('historial_estado', '')
    historial_inactivos_qs = Proyecto.objects.filter(
        empresa=request.user, estado__in=ESTADOS_HISTORIAL
    )
    if historial_estado_actual in ESTADOS_HISTORIAL:
        historial_inactivos_qs = historial_inactivos_qs.filter(estado=historial_estado_actual)
    else:
        historial_estado_actual = ''

    historial_inactivos = list(historial_inactivos_qs.select_related('categoria').annotate(
        num_desarrolladores=Count('contrataciones', distinct=True),
        hitos_completados=Count('entregables', filter=Q(entregables__estado='completado'), distinct=True),
        hitos_totales=Count('entregables', distinct=True),
    ).prefetch_related(
        'contrataciones__desarrollador',
        'contrataciones__desarrollador__perfil_desarrollador',
    ).order_by('-fecha_publicacion'))
    historial_inactivos_count = len(historial_inactivos)

    finalizados_ids = [p.id for p in historial_inactivos if p.estado == 'finalizado']
    valorados_por_proyecto = {}
    if finalizados_ids:
        for pid, did in Valoracion.objects.filter(
            proyecto_id__in=finalizados_ids, rol_evaluador='empresa'
        ).values_list('proyecto_id', 'desarrollador_id'):
            valorados_por_proyecto.setdefault(pid, set()).add(did)
    for p in historial_inactivos:
        if p.estado == 'finalizado':
            ya_valorados = valorados_por_proyecto.get(p.id, set())
            p.tiene_pendientes_calificar = any(
                c.estado in ('activa', 'finalizada') and c.desarrollador_id not in ya_valorados
                for c in p.contrataciones.all()
            )
        else:
            p.tiene_pendientes_calificar = False

    conteos_historial = dict(
        Proyecto.objects.filter(empresa=request.user, estado__in=ESTADOS_HISTORIAL)
        .values('estado')
        .annotate(c=Count('id'))
        .values_list('estado', 'c')
    )
    historial_por_estado = {estado: conteos_historial.get(estado, 0) for estado in ESTADOS_HISTORIAL}

    # Métricas de Auditoría, Ledger (6m/12m) y distribución por área de solución
    ledger_ctx = build_ledger_analytics(request.user, mis_contratos_digitales, hoy)
    breakdown_stack, tiene_datos_reales_stack = build_stack_breakdown(
        request.user, mis_contratos_digitales
    )

    context = {
        'proyectos_roadmap': proyectos_roadmap,
        'proxima_entrega_info': proxima_entrega_info,
        **ledger_ctx,
        'breakdown_stack': breakdown_stack,
        'tiene_datos_reales_stack': tiene_datos_reales_stack,
        'inicio_activity_json': json.dumps(_build_inicio_activity_series(request.user, hoy=hoy)),
        'ha_publicado': ha_publicado,
        'ha_contratado': ha_contratado,
        'es_cuenta_nueva': not ha_publicado and not ha_contratado,
        'total_proyectos': p_pub,
        'proyectos_activos': p_act,
        'total_postulaciones': post_pen,
        'total_contratados': dev_con,
        'mis_ofertas': mis_ofertas,
        'fecha_minima_reapertura': (hoy + timedelta(days=1)).isoformat(),
        'total_vacantes_ofertas': total_vacantes_ofertas,
        'pasos_onboarding': pasos_onboarding,
        'onboarding_completados': onboarding_completados,
        'onboarding_porcentaje': onboarding_porcentaje,
        'avances_pendientes_revision': avances_pendientes_revision,
        'total_avances_pendientes': total_avances_pendientes,
        'en_desarrollo_v': en_desarrollo_v,
        'colaboradores_activos': colaboradores_activos,
        'mis_contratos_digitales': mis_contratos_digitales,
        'contratos_pendientes_firma_count': contratos_pendientes_firma_count,
        **escrow_ctx,
        'historial': historial_v,
        'historial_inactivos': historial_inactivos,
        'historial_inactivos_count': historial_inactivos_count,
        'historial_por_estado': historial_por_estado,
        'historial_estado_actual': historial_estado_actual,
        'valoraciones_recibidas': valoraciones_dev,
        'total_valoraciones': total_valoraciones,
        'conteo_estrellas': conteo_estrellas,
        'porcentaje_estrellas': porcentaje_estrellas,
        'promedio_empresa': round(float(promedio_empresa), 1),
        'postulaciones_pendientes': postulaciones_pendientes_obj,
        'notificaciones': notificaciones_recientes,
        'notificaciones_pendientes_count': notificaciones_pendientes_count,
        'mensajes_no_leidos': Mensaje.objects.filter(receptor=request.user, leido=False).count(),
        'perfil': perfil,
        'tipos_persona': PerfilEmpresa.TIPO_PERSONA_CHOICES,
        'tipos_documento': PerfilEmpresa.TIPO_DOCUMENTO_CHOICES,
        'admin_id': admin_id,
        'categorias_solucion': CategoriaSolucion.objects.filter(activo=True),
    }
    context.update(datos_dashboard_disputas(request.user, estado=request.GET.get('estado')))
    context.update(datos_dashboard_cancelaciones(request.user))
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

