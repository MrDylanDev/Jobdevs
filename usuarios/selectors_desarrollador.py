"""Consultas de solo lectura del dashboard del desarrollador.

Cada función arma una sección del dashboard a partir del usuario. No mutan datos
ni conocen HTTP; la vista solo las compone. Los querysets se devuelven perezosos
cuando la plantilla los vuelve a iterar o contar.
"""

from __future__ import annotations

from typing import Any

from django.core.paginator import Paginator
from django.db.models import (
    Avg,
    Count,
    F,
    FloatField,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce
from django.utils import timezone

from contrataciones.models import Contratacion, ContratoDigital, SolicitudCancelacion
from favoritos.models import Favorito
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto, Valoracion

_ESTADOS_PROYECTO_CERRADO = ['finalizado', 'inactivo', 'rechazado']


def metricas_basicas(usuario) -> dict[str, Any]:
    """Promedio de valoración y contadores de contratos y favoritos."""
    promedio = Valoracion.objects.filter(
        desarrollador=usuario, rol_evaluador='empresa'
    ).aggregate(Avg('puntuacion'))['puntuacion__avg'] or 0
    return {
        'promedio': promedio,
        'completados': Contratacion.objects.filter(desarrollador=usuario, estado='finalizada').count(),
        'activos': Contratacion.objects.filter(desarrollador=usuario, estado='activa').count(),
        'favoritos': Favorito.objects.filter(desarrollador=usuario).count(),
    }


def postulaciones_desarrollador(usuario) -> dict[str, Any]:
    """SCRUM-227 (RF 1.2.3): separación entre postulaciones vigentes e historial."""
    todas = Postulacion.objects.filter(desarrollador=usuario).select_related(
        'proyecto', 'proyecto__empresa', 'proyecto__empresa__perfil_empresa', 'contrato_digital',
    )
    return {
        'todas': todas,
        'vigentes': todas.filter(estado__in=['pendiente', 'en_negociacion'])
        .exclude(proyecto__estado__in=_ESTADOS_PROYECTO_CERRADO).order_by('-fecha'),
        'en_evaluacion': todas.filter(estado='pendiente')
        .exclude(proyecto__estado__in=_ESTADOS_PROYECTO_CERRADO).order_by('-fecha'),
        'historial': todas.filter(estado='rechazada').order_by('-fecha'),
    }


def contratos_desarrollador(usuario) -> dict[str, Any]:
    """Contratos vigentes e historial, más las consultas base reutilizadas por otras secciones."""
    return {
        'activos_q': Contratacion.objects.filter(
            desarrollador=usuario, estado='activa'
        ).select_related('proyecto', 'empresa', 'empresa__perfil_empresa'),
        'vigentes': Contratacion.objects.filter(
            desarrollador=usuario, estado__in=['activa', 'en_disputa']
        ).select_related('proyecto', 'empresa', 'empresa__perfil_empresa').order_by('-fecha_inicio'),
        'historial': Contratacion.objects.filter(
            Q(desarrollador=usuario) & (
                Q(estado__in=['finalizada', 'cancelada'])
                | Q(proyecto__estado__in=_ESTADOS_PROYECTO_CERRADO)
            )
        ).select_related(
            'proyecto', 'empresa', 'empresa__perfil_empresa', 'contrato_digital',
        ).order_by('-fecha_inicio').distinct(),
        'finalizados_q': Contratacion.objects.filter(
            Q(desarrollador=usuario) & (Q(estado='finalizada') | Q(proyecto__estado='finalizado'))
        ).select_related('proyecto', 'empresa', 'empresa__perfil_empresa').annotate(
            num_desarrolladores=Count('proyecto__contrataciones')
        ).distinct(),
    }


def cancelaciones_desarrollador(usuario) -> dict[str, Any]:
    solicitudes = SolicitudCancelacion.objects.filter(
        contratacion__desarrollador=usuario,
    ).select_related(
        'contratacion__proyecto', 'contratacion__empresa', 'solicitante', 'resuelto_por',
    ).order_by('-fecha_creacion')
    cancelables = Contratacion.objects.filter(
        desarrollador=usuario, estado='activa',
    ).exclude(
        proyecto__estado='en_disputa',
    ).exclude(
        solicitudes_cancelacion__estado__in=['pendiente_acuerdo', 'pendiente_revision'],
    ).select_related('proyecto', 'empresa').order_by('-fecha_inicio', '-id')
    pendientes = [
        s for s in solicitudes if s.estado in ('pendiente_acuerdo', 'pendiente_revision')
    ]
    return {'solicitudes': solicitudes, 'cancelables': cancelables, 'pendientes': pendientes}


def ids_proyectos_con_accion(postulaciones, activos_q, finalizados_q) -> set[int]:
    """Proyectos donde el desarrollador ya postuló o trabaja; se excluyen de Explorar y Favoritos."""
    ids = set(postulaciones.values_list('proyecto_id', flat=True))
    ids.update(activos_q.values_list('proyecto_id', flat=True))
    ids.update(finalizados_q.values_list('proyecto_id', flat=True))
    return ids


def favoritos_disponibles(usuario, ids_con_accion):
    return Favorito.objects.filter(
        desarrollador=usuario, proyecto__estado='publicado',
    ).exclude(proyecto_id__in=ids_con_accion).select_related(
        'proyecto', 'proyecto__categoria', 'proyecto__empresa', 'proyecto__empresa__perfil_empresa',
    ).order_by('-fecha')


def finalizados_con_valoracion(usuario, finalizados_q):
    """Contratos finalizados con la valoración de la empresa y si el dev ya calificó."""
    valoraciones = Valoracion.objects.filter(desarrollador=usuario, rol_evaluador='empresa')
    finalizados = finalizados_q.prefetch_related(
        Prefetch('proyecto__valoraciones', queryset=valoraciones, to_attr='valoracion_empresa')
    )
    calificados_por_dev = set(
        Valoracion.objects.filter(
            desarrollador=usuario, rol_evaluador='desarrollador'
        ).values_list('proyecto_id', flat=True)
    )
    for contrato in finalizados:
        contrato.valoracion = (
            contrato.proyecto.valoracion_empresa[0] if contrato.proyecto.valoracion_empresa else None
        )
        contrato.ya_califico_empresa = contrato.proyecto_id in calificados_por_dev
    pendientes = [c for c in finalizados if not c.ya_califico_empresa]
    return finalizados, pendientes


def proyectos_activos_equipo(usuario) -> list[dict[str, Any]]:
    """Proyectos en desarrollo del desarrollador (vía equipo) con su avance de hitos."""
    proyectos_qs = Proyecto.objects.filter(
        equipos__miembros=usuario, estado='en_desarrollo'
    ).select_related('empresa', 'empresa__perfil_empresa').annotate(
        hitos_completados=Count('entregables', filter=Q(entregables__estado='completado'), distinct=True),
        hitos_totales=Count('entregables', distinct=True),
    ).prefetch_related(
        Prefetch(
            'contrataciones',
            queryset=Contratacion.objects.filter(estado='activa').select_related('desarrollador'),
            to_attr='contratos_activos',
        ),
    ).distinct()

    proyectos_ids = list(proyectos_qs.values_list('id', flat=True))
    if not proyectos_ids:
        return []

    hitos_todos = Entregable.objects.filter(
        Q(proyecto_id__in=proyectos_ids) & (
            Q(desarrollador=usuario)
            | Q(desarrollador__isnull=True, equipo__miembros=usuario)
            | Q(desarrollador__isnull=True, equipo__isnull=True)
        )
    ).distinct().values('proyecto_id', 'titulo', 'estado', 'descripcion')

    hitos_por_proyecto: dict[int, list] = {}
    for h in hitos_todos:
        hitos_por_proyecto.setdefault(h['proyecto_id'], []).append(h)

    resultado = []
    for p in proyectos_qs:
        perfil_empresa = getattr(p.empresa, 'perfil_empresa', None)
        dev_ids = [c.desarrollador_id for c in p.contratos_activos]
        hitos_del_proy = hitos_por_proyecto.get(p.id, [])
        resultado.append({
            'proyecto_id': p.id,
            'titulo': p.titulo,
            'empresa_nombre': p.empresa.nombre,
            'empresa_verificada': perfil_empresa.es_verificada if perfil_empresa else False,
            'empresa_badge': perfil_empresa.badge_info if perfil_empresa else None,
            'empresa_estado_verificacion': (
                perfil_empresa.estado_verificacion if perfil_empresa else 'sin_verificar'
            ),
            'empresa_logo': (
                perfil_empresa.logo.url
                if (perfil_empresa and getattr(perfil_empresa, 'logo', None)) else None
            ),
            'hitos_completados': p.hitos_completados,
            'hitos_totales': p.hitos_totales,
            'hitos_pendientes': sum(1 for h in hitos_del_proy if h.get('estado') == 'pendiente'),
            'porcentaje_avance': (
                int(p.hitos_completados / p.hitos_totales * 100) if p.hitos_totales > 0 else 0
            ),
            'proximo_hito': next((h for h in hitos_del_proy if h.get('estado') == 'pendiente'), None),
            'ultimo_avance': None,
            'fecha_fin': p.fecha_limite,
            'estado': p.estado,
            'empresa_id': p.empresa_id,
            'num_desarrolladores': len(dev_ids),
            'hitos': hitos_del_proy,
        })
    return resultado


def conversaciones_chat(proyectos_activos: list[dict], postulaciones) -> list[dict]:
    """Solo conversaciones activas: proyectos en desarrollo y negociaciones abiertas."""
    conversaciones = [p for p in proyectos_activos if p.get('estado') == 'en_desarrollo']
    ya_incluidos = {p['proyecto_id'] for p in conversaciones}

    negociaciones = postulaciones.filter(
        estado='en_negociacion', proyecto__estado__in=['publicado', 'en_desarrollo'],
    ).select_related('proyecto__empresa__perfil_empresa')
    for post in negociaciones:
        if post.proyecto_id in ya_incluidos:
            continue
        perfil_emp = getattr(post.proyecto.empresa, 'perfil_empresa', None)
        conversaciones.append({
            'proyecto_id': post.proyecto.id,
            'titulo': post.proyecto.titulo,
            'empresa_nombre': post.proyecto.empresa.nombre or post.proyecto.empresa.username,
            'empresa_id': post.proyecto.empresa_id,
            'empresa_logo': (
                perfil_emp.logo.url if (perfil_emp and getattr(perfil_emp, 'logo', None)) else None
            ),
            'estado_postulacion': post.estado,
            'es_negociacion': True,
        })
        ya_incluidos.add(post.proyecto_id)
    return conversaciones


def contratos_digitales(usuario, numero_pagina) -> dict[str, Any]:
    """Contratos digitales vigentes (8 por página) con sus contadores y el presupuesto total."""
    todos = ContratoDigital.objects.filter(postulacion__desarrollador=usuario).select_related(
        'postulacion__proyecto__empresa__perfil_empresa', 'postulacion__proyecto', 'contratacion',
    ).order_by('-fecha_actualizacion')
    vigentes = todos.exclude(
        Q(postulacion__proyecto__estado__in=_ESTADOS_PROYECTO_CERRADO)
        | Q(contratacion__estado__in=['finalizada', 'cancelada'])
    )
    pendientes_firma = vigentes.filter(
        firmado_desarrollador=False,
        estado__in=['borrador', 'pendiente_firma'],
        postulacion__estado='en_negociacion',
    ).count()
    formalizados = vigentes.filter(firmado_desarrollador=True).count()
    total = vigentes.count()
    pagina = Paginator(vigentes, 8).get_page(numero_pagina)
    return {
        'pagina': pagina,
        'items': pagina.object_list,
        'total': total,
        'pendientes_firma': pendientes_firma,
        'formalizados': formalizados,
        'presupuesto_total': vigentes.aggregate(Sum('monto'))['monto__sum'] or 0,
    }


def proyectos_explorar(usuario, ids_con_accion, numero_pagina):
    """RF 3.1.1: proyectos con cupo disponible, con reputación de empresa; 15 por página."""
    from proyectos.services import obtener_metricas_reputacion_empresas

    contratos_activos_sq = (
        Contratacion.objects.filter(proyecto_id=OuterRef('pk'), estado__in=('activa', 'en_disputa'))
        .values('proyecto_id').annotate(total=Count('*')).values('total')
    )
    negociaciones_sq = (
        Postulacion.objects.filter(proyecto_id=OuterRef('pk'), estado='en_negociacion')
        .values('proyecto_id').annotate(total=Count('*')).values('total')
    )
    qs = (
        Proyecto.objects.filter(
            (Q(estado='publicado') | Q(estado='en_desarrollo')),
            (Q(fecha_limite__isnull=True) | Q(fecha_limite__gte=timezone.now().date())),
        )
        .exclude(id__in=ids_con_accion)
        .select_related('empresa', 'empresa__perfil_empresa', 'categoria')
        .annotate(
            num_postulaciones=Count('postulaciones', distinct=True),
            empresa_reputacion=Coalesce(
                Avg(
                    'empresa__valoraciones_como_empresa__puntuacion',
                    filter=Q(empresa__valoraciones_como_empresa__rol_evaluador='desarrollador'),
                ),
                Value(0.0),
                output_field=FloatField(),
            ),
            contratos_activos=Coalesce(
                Subquery(contratos_activos_sq, output_field=IntegerField()), Value(0)
            ),
            negociaciones_abiertas=Coalesce(
                Subquery(negociaciones_sq, output_field=IntegerField()), Value(0)
            ),
        )
        .annotate(
            disponibles_anotadas=F('vacantes') - F('contratos_activos') - F('negociaciones_abiertas'),
        )
        .filter(disponibles_anotadas__gt=0)
        .order_by('-fecha_publicacion')
    )
    paginador = Paginator(qs, 15)
    pagina = paginador.get_page(numero_pagina)
    proyectos = list(pagina.object_list)
    metricas = obtener_metricas_reputacion_empresas([p.empresa_id for p in proyectos])
    for p in proyectos:
        m_emp = metricas.get(p.empresa_id)
        p.empresa_metricas_reputacion = m_emp
        if m_emp is not None:
            p.empresa_reputacion = float(m_emp['reputacion'])
    return proyectos, pagina, paginador.count


def proximo_proyecto(proyectos_activos: list[dict]):
    """(proyecto, fecha) de la próxima entrega; sin fechas, el primero de la lista."""
    if not proyectos_activos:
        return None, None
    con_fecha = [p for p in proyectos_activos if p.get('fecha_fin')]
    if con_fecha:
        con_fecha.sort(key=lambda x: str(x['fecha_fin']))
        return con_fecha[0], con_fecha[0]['fecha_fin']
    return proyectos_activos[0], None
