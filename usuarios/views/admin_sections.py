"""Section context builders and HTMX helpers for the admin dashboard."""

import os
from datetime import timedelta

from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import (
    Count,
    Max,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
)
from django.shortcuts import render
from django.utils import timezone

from config.http import es_htmx, htmx_toast_header
from contrataciones.models import Contratacion, SolicitudCancelacion
from disputas.models import Disputa
from mensajes.models import Mensaje
from postulaciones import services as postulaciones_services
from proyectos.models import (
    CategoriaSolucion,
    Proyecto,
    RegularizacionCierreProyecto,
)
from proyectos.services import obtener_metricas_reputacion_empresas

from ..models import (
    ExcepcionFichaSena,
    FichaSena,
    PerfilDesarrollador,
    PerfilEmpresa,
    Usuario,
)
from ..utils import get_admin_ids


def _es_htmx_request(request):
    return es_htmx(request, allow_format_param=True)


def _htmx_admin_section_response(request, template_name, context, toast_tipo, toast_mensaje):
    response = render(request, template_name, context)
    response['HX-Trigger'] = htmx_toast_header(toast_mensaje, tipo=toast_tipo)
    return response


def _contexto_sec_verificaciones(active_section=None):
    disputas_activas = list(
        Disputa.objects.filter(estado__in=('abierta', 'en_mediacion'))
        .select_related('proyecto__empresa', 'iniciado_por', 'mediador')
        .order_by('-fecha_creacion')
    )

    # SCRUM-232 (RF 10.1.2): conteos por estado para el panel de mediación.
    disputas_por_estado = {clave: 0 for clave, _ in Disputa.ESTADO}
    for fila in Disputa.objects.values('estado').annotate(total=Count('id')):
        disputas_por_estado[fila['estado']] = fila['total']

    solicitudes_cancelacion_admin = list(
        SolicitudCancelacion.objects.select_related(
            'contratacion__proyecto', 'contratacion__desarrollador',
            'contratacion__proyecto__empresa', 'solicitante',
        ).order_by('-fecha_creacion')[:50]
    )
    solicitudes_cancelacion_pendientes_count = sum(
        1 for s in solicitudes_cancelacion_admin if s.estado == 'pendiente_revision'
    )
    solicitudes_cancelacion_resueltas_count = sum(
        1 for s in solicitudes_cancelacion_admin if s.estado in ('aprobada', 'rechazada')
    )

    total_empresas_en_revision = PerfilEmpresa.objects.filter(
        estado_verificacion='en_revision'
    ).count()
    empresas_en_revision = list(
        PerfilEmpresa.objects.filter(estado_verificacion='en_revision')
        .select_related('usuario')
        .order_by('fecha_solicitud_verificacion')[:50]
    )

    total_desarrolladores_en_revision = PerfilDesarrollador.objects.filter(
        estado_verificacion='en_revision'
    ).count()
    desarrolladores_en_revision = list(
        PerfilDesarrollador.objects.filter(estado_verificacion='en_revision')
        .select_related('usuario')
        .order_by('fecha_solicitud_verificacion')[:50]
    )

    total_fichas_sena = FichaSena.objects.count()
    fichas_sena = list(FichaSena.objects.all().order_by('-fecha_creacion')[:100])

    # SCRUM-225 (RF 9.1.2): excepciones individuales justificadas a la lista blanca.
    total_excepciones_fichas_sena = ExcepcionFichaSena.objects.count()
    excepciones_fichas_sena = list(
        ExcepcionFichaSena.objects.select_related(
            'desarrollador__usuario', 'autorizado_por'
        ).order_by('-fecha_creacion')[:100]
    )
    desarrolladores_para_excepcion = list(
        PerfilDesarrollador.objects.order_by('usuario__nombre').values_list(
            'id', 'usuario__nombre', 'usuario__username'
        )
    )

    # SCRUM-311: mecanismo oficial de verificación SENA. No existe API pública de
    # SOFIA Plus, así que el padrón institucional SENA (lista blanca local) es el
    # mecanismo primario y SENA_API_URL queda como pasarela institucional opcional.
    sena_api_url = getattr(settings, 'SENA_API_URL', os.environ.get('SENA_API_URL', ''))
    sena_modo_verificacion = 'pasarela_externa' if sena_api_url else 'padron_oficial'

    return {
        'disputas_activas': disputas_activas,
        'total_disputas_activas': len(disputas_activas),
        'disputas_por_estado': disputas_por_estado,
        'solicitudes_cancelacion_admin': solicitudes_cancelacion_admin,
        'solicitudes_cancelacion_pendientes_count': solicitudes_cancelacion_pendientes_count,
        'solicitudes_cancelacion_resueltas_count': solicitudes_cancelacion_resueltas_count,
        'empresas_en_revision': empresas_en_revision,
        'total_empresas_en_revision': total_empresas_en_revision,
        'desarrolladores_en_revision': desarrolladores_en_revision,
        'total_desarrolladores_en_revision': total_desarrolladores_en_revision,
        'fichas_sena': fichas_sena,
        'total_fichas_sena': total_fichas_sena,
        'excepciones_fichas_sena': excepciones_fichas_sena,
        'total_excepciones_fichas_sena': total_excepciones_fichas_sena,
        'desarrolladores_para_excepcion': desarrolladores_para_excepcion,
        'sena_modo_verificacion': sena_modo_verificacion,
        'sena_api_url': sena_api_url,
        'active_section': active_section,
    }


def _contexto_sec_proyectos(request=None, proy_stats=None, p_ret=None, active_section=None):
    if proy_stats is None:
        proy_stats = Proyecto.objects.aggregate(
            total_proyectos=Count('id'),
            p_pub=Count('id', filter=Q(estado='publicado')),
            p_des=Count('id', filter=Q(estado='en_desarrollo')),
            p_fin=Count('id', filter=Q(estado='finalizado')),
        )
    if p_ret is None:
        p_ret = Proyecto.objects.filter(
            estado__in=('en_desarrollo', 'en_revision'),
            fecha_cumplimiento__lt=timezone.localdate(),
        ).count()

    p_pub = proy_stats['p_pub']
    p_des = proy_stats['p_des']
    p_fin = proy_stats['p_fin']
    total_proyectos = proy_stats['total_proyectos']

    proy_q = request.GET.get('proy_q', '').strip() if request is not None else ''
    proy_estado = request.GET.get('proy_estado', '').strip() if request is not None else ''
    proy_page = request.GET.get('proy_page', 1) if request is not None else 1

    proyectos_qs = Proyecto.objects.all()
    if proy_q:
        proyectos_qs = proyectos_qs.filter(
            Q(titulo__icontains=proy_q)
            | Q(empresa__nombre__icontains=proy_q)
            | Q(empresa__username__icontains=proy_q)
        )
    if proy_estado:
        proyectos_qs = proyectos_qs.filter(estado=proy_estado)

    proy_paginator = Paginator(
        proyectos_qs.select_related('empresa').prefetch_related(
            Prefetch(
                'contrataciones',
                queryset=Contratacion.objects.filter(estado='activa').select_related('desarrollador').annotate(
                    hitos_completados=Count('proyecto__entregables', filter=Q(proyecto__entregables__estado='completado')),
                    total_hitos=Count('proyecto__entregables'),
                ),
                to_attr='contratos_activos',
            )
        ).order_by('-fecha_publicacion'),
        25,
    )
    proyectos_lista = proy_paginator.get_page(proy_page)

    proyectos_pendientes_regularizacion = list(
        Proyecto.objects.filter(estado='finalizado')
        .exclude(historial_estados__estado_nuevo='finalizado')
        .exclude(pk__in=RegularizacionCierreProyecto.objects.values('proyecto_id'))
        .select_related('empresa').order_by('-fecha_publicacion')[:25]
    )

    proyectos_cumplimiento_vencido = Proyecto.objects.filter(
        estado__in=('en_desarrollo', 'en_revision'),
        fecha_cumplimiento__lt=timezone.localdate(),
    ).select_related('empresa').order_by('fecha_cumplimiento')[:50]

    # SCRUM-315 (HU-A07): el umbral de inactividad es configurable (15 días por defecto).
    dias_alerta = getattr(settings, 'PROYECTO_DIAS_ALERTA_RETRASO', 15)
    fecha_alerta = timezone.now() - timedelta(days=dias_alerta)
    proyectos_alerta = Proyecto.objects.filter(
        estado='en_desarrollo'
    ).annotate(
        ultimo_avance=Max('entregables__fecha_creacion'),
    ).filter(
        Q(ultimo_avance__lt=fecha_alerta) | Q(ultimo_avance__isnull=True)
    ).select_related('empresa').prefetch_related(
        Prefetch(
            'contrataciones',
            queryset=Contratacion.objects.filter(estado='activa').select_related('desarrollador'),
            to_attr='contratos_activos',
        )
    ).distinct()

    alertas_retraso = []
    for p in proyectos_alerta:
        dev_nombre = p.contratos_activos[0].desarrollador.nombre if p.contratos_activos else ''
        dias = 0
        if p.ultimo_avance:
            dias = (timezone.now() - p.ultimo_avance).days
        elif p.contratos_activos:
            dias = (timezone.now().date() - p.contratos_activos[0].fecha_inicio).days
        alertas_retraso.append((p.titulo, p.empresa.nombre, dev_nombre, dias, p.empresa_id))

    categorias_solucion = CategoriaSolucion.objects.annotate(
        proyectos_count=Count('proyectos')
    ).order_by('nombre')

    return {
        'total_proyectos': total_proyectos,
        'p_pub': p_pub,
        'p_des': p_des,
        'p_fin': p_fin,
        'p_ret': p_ret,
        'proyectos_todos': proyectos_lista,
        'proy_q': proy_q,
        'proy_estado': proy_estado,
        'proyectos_pendientes_regularizacion': proyectos_pendientes_regularizacion,
        'proyectos_cumplimiento_vencido': proyectos_cumplimiento_vencido,
        'alertas_retraso': alertas_retraso,
        'dias_alerta_retraso': dias_alerta,
        'categorias_solucion': categorias_solucion,
        'active_section': active_section,
    }


def _contexto_sec_chat_config(incluir_catalogo_y_chat=False, admin_ids=None, active_section=None):
    ctx = {
        'plazo_negociacion_dias': postulaciones_services.obtener_plazo_negociacion_dias(),
        'active_section': active_section,
    }
    if not incluir_catalogo_y_chat:
        ctx['proyectos_catalogo'] = []
        ctx['conversaciones'] = []
        return ctx

    # Catálogo completo para la sección integrada Explorar en Admin
    proyectos_catalogo = list(Proyecto.objects.select_related(
        'empresa', 'empresa__perfil_empresa', 'categoria'
    ).annotate(
        num_postulaciones=Count('postulaciones', distinct=True),
    ).order_by('-fecha_publicacion')[:60])
    metricas_catalogo_emp = obtener_metricas_reputacion_empresas(
        [p.empresa_id for p in proyectos_catalogo]
    )
    for p in proyectos_catalogo:
        m_emp = metricas_catalogo_emp.get(p.empresa_id)
        p.empresa_metricas_reputacion = m_emp
        p.empresa_reputacion = float(m_emp['reputacion']) if m_emp is not None else 0.0

    if admin_ids is None:
        admin_ids = get_admin_ids()
    mensajes_no_leidos_admin = Mensaje.objects.filter(receptor_id__in=admin_ids, leido=False).count()

    mensajes_soporte = Mensaje.objects.filter(
        Q(remitente_id__in=admin_ids) | Q(receptor_id__in=admin_ids)
    ).values_list('remitente_id', 'receptor_id')
    u_ids = set()
    for r, s in mensajes_soporte:
        if r not in admin_ids:
            u_ids.add(r)
        if s not in admin_ids:
            u_ids.add(s)

    ultimo_mensaje_sq = Mensaje.objects.filter(
        Q(remitente=OuterRef('pk'), receptor_id__in=admin_ids)
        | Q(remitente_id__in=admin_ids, receptor=OuterRef('pk'))
    ).order_by('-fecha_envio').values('id')[:1]

    contactos = Usuario.objects.filter(id__in=u_ids).select_related(
        'perfil_empresa', 'perfil_desarrollador'
    ).annotate(
        ultimo_mensaje_id=Subquery(ultimo_mensaje_sq)
    )

    conversaciones = []
    mensajes_ids = [c.ultimo_mensaje_id for c in contactos if c.ultimo_mensaje_id]
    ultimos_mensajes = {
        m.id: m for m in Mensaje.objects.filter(id__in=mensajes_ids).select_related('remitente')
    }

    for contacto in contactos:
        ultimo_m = ultimos_mensajes.get(contacto.ultimo_mensaje_id)
        if ultimo_m:
            tiene_pendientes = (ultimo_m.remitente_id == contacto.id and not ultimo_m.leido)
            foto_url = ''
            if contacto.rol == 'empresa':
                perfil = getattr(contacto, 'perfil_empresa', None)
                if perfil and perfil.logo:
                    foto_url = perfil.logo.url
            elif contacto.rol == 'desarrollador':
                perfil = getattr(contacto, 'perfil_desarrollador', None)
                if perfil and perfil.foto_perfil:
                    foto_url = perfil.foto_perfil.url
            conversaciones.append({
                'usuario': contacto,
                'ultimo_mensaje': ultimo_m,
                'pendiente': tiene_pendientes,
                'foto_url': foto_url,
            })
    conversaciones.sort(key=lambda x: x['ultimo_mensaje'].fecha_envio, reverse=True)

    ctx.update({
        'proyectos_catalogo': proyectos_catalogo,
        'conversaciones': conversaciones,
        'mensajes_no_leidos_admin': mensajes_no_leidos_admin,
    })
    return ctx
