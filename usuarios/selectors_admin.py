"""Consultas de solo lectura del dashboard del administrador.

No mutan datos ni conocen HTTP. La caché de los agregados globales vive en la
vista; aquí solo se calcula, y la forma de la tupla que devuelve
`calcular_estadisticas_globales` es la que `admin_api` invalida bajo
`admin:global_stats`.
"""

from __future__ import annotations

from typing import Any

from django.db.models import Avg, Count, F, FloatField, Q, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.utils import timezone
from django.utils.dateparse import parse_date

from logs.models import LogAuditoria
from postulaciones.models import Postulacion
from proyectos.models import Proyecto, Valoracion
from proyectos.services import (
    obtener_metricas_reputacion_desarrolladores,
    obtener_metricas_reputacion_empresas,
)

from .models import Usuario

_MESES_ES = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']


def calcular_estadisticas_globales() -> tuple[dict, dict, int, Any, int]:
    """RNF-10: agregados globales (los más costosos con +10.000 registros); la vista los cachea."""
    user_stats = Usuario.objects.aggregate(
        total_usuarios=Count('id'),
        total_empresas=Count('id', filter=Q(rol='empresa')),
        total_devs=Count('id', filter=Q(rol='desarrollador')),
        empresas_activas=Count('id', filter=Q(rol='empresa', estado='activo', is_active=True)),
        desarrolladores_activos=Count('id', filter=Q(rol='desarrollador', estado='activo', is_active=True)),
        usuarios_activos=Count('id', filter=Q(estado='activo', is_active=True)),
    )
    # SCRUM-226 (RF 1.3.1): métricas de cuentas inactivas y suspendidas.
    user_stats['inactivos'] = Usuario.objects.filter(estado='inactivo').count()
    user_stats['suspendidos'] = Usuario.objects.filter(estado='suspendido').count()
    proy_stats = Proyecto.objects.aggregate(
        total_proyectos=Count('id'),
        p_pub=Count('id', filter=Q(estado='publicado')),
        p_des=Count('id', filter=Q(estado='en_desarrollo')),
        p_fin=Count('id', filter=Q(estado='finalizado')),
    )
    post_pen = Postulacion.objects.filter(estado='pendiente').count()
    promedio_global = Valoracion.objects.aggregate(avg=Avg('puntuacion'))['avg'] or 0
    p_ret = Proyecto.objects.filter(
        estado__in=('en_desarrollo', 'en_revision'),
        fecha_cumplimiento__lt=timezone.localdate(),
    ).count()
    return user_stats, proy_stats, post_pen, promedio_global, p_ret


def usuarios_filtrados(*, texto: str, rol: str, estado: str, fecha_desde: str, fecha_hasta: str):
    """Usuarios por texto, rol, estado y rango de registro (SCRUM-226, RF 1.3.3), más recientes primero."""
    qs = Usuario.objects.all()
    if texto:
        qs = qs.filter(
            Q(username__icontains=texto) |
            Q(nombre__icontains=texto) |
            Q(email__icontains=texto) |
            Q(identificacion__icontains=texto)
        )
    if rol:
        qs = qs.filter(rol=rol)
    if estado:
        qs = qs.filter(estado=estado)
    desde = parse_date(fecha_desde) if fecha_desde else None
    hasta = parse_date(fecha_hasta) if fecha_hasta else None
    if desde:
        qs = qs.filter(date_joined__date__gte=desde)
    if hasta:
        qs = qs.filter(date_joined__date__lte=hasta)
    return qs.order_by('-date_joined')


def logs_recientes(limite: int = 20) -> list[tuple]:
    return list(
        LogAuditoria.objects.select_related('usuario').order_by('-fecha_hora').values_list(
            'id', 'usuario__username', 'accion', 'tabla_afectada', 'fecha_hora'
        )[:limite]
    )


def ranking_desarrolladores() -> tuple[list[tuple], list[tuple]]:
    """(mejores, a mejorar): hasta 5 cada uno, con las métricas de reputación bayesiana al final."""
    qs = Usuario.objects.filter(rol='desarrollador').annotate(
        promedio=Coalesce(
            Avg('valoraciones_como_dev__puntuacion',
                filter=Q(valoraciones_como_dev__rol_evaluador='empresa')),
            Value(0.0), output_field=FloatField()),
        proyectos_comp=Count('contrataciones_dev', filter=Q(contrataciones_dev__estado='finalizada')),
    )
    top = list(qs.filter(promedio__gte=4.0).order_by('-promedio', '-proyectos_comp')[:5]
               .values_list('nombre', 'proyectos_comp', 'promedio', 'id'))
    bajo = list(qs.filter(promedio__gt=0, promedio__lt=4.0).order_by('promedio', 'proyectos_comp')[:5]
                .values_list('nombre', 'proyectos_comp', 'promedio', 'id'))
    metricas = obtener_metricas_reputacion_desarrolladores([r[3] for r in top + bajo])
    return [(*r, metricas.get(r[3])) for r in top], [(*r, metricas.get(r[3])) for r in bajo]


def ranking_empresas() -> tuple[list[tuple], list[tuple]]:
    """(mejores, a mejorar): hasta 5 cada uno, con las métricas de reputación bayesiana al final."""
    qs = Usuario.objects.filter(rol='empresa').annotate(
        promedio=Coalesce(
            Avg('valoraciones_como_empresa__puntuacion',
                filter=Q(valoraciones_como_empresa__rol_evaluador='desarrollador')),
            Value(0.0), output_field=FloatField()),
        total_eval=Count('valoraciones_como_empresa',
                         filter=Q(valoraciones_como_empresa__rol_evaluador='desarrollador')),
        nombre_empresa=Coalesce(F('perfil_empresa__nombre_empresa'), Value('')),
    )
    campos = ('nombre', 'nombre_empresa', 'promedio', 'total_eval', 'id')
    top = list(qs.filter(promedio__gte=4.0).order_by('-promedio', '-total_eval')[:5].values_list(*campos))
    bajo = list(qs.filter(promedio__gt=0, promedio__lt=4.0).order_by('promedio', 'total_eval')[:5]
                .values_list(*campos))
    metricas = obtener_metricas_reputacion_empresas([r[4] for r in top + bajo])
    return [(*r, metricas.get(r[4])) for r in top], [(*r, metricas.get(r[4])) for r in bajo]


def resenas_recientes(limite: int = 10) -> list[tuple]:
    """Últimas valoraciones como (de, para, puntuación, comentario, rol del evaluador)."""
    resenas = []
    for v in Valoracion.objects.select_related('empresa', 'desarrollador').order_by('-fecha')[:limite]:
        if v.rol_evaluador == 'empresa':
            de, para = v.empresa.nombre, v.desarrollador.nombre
        else:
            de, para = v.desarrollador.nombre, v.empresa.nombre
        resenas.append((de, para, v.puntuacion, v.comentario, v.rol_evaluador))
    return resenas


def tendencia_6_meses() -> list[dict[str, Any]]:
    """Altas de usuarios y proyectos publicados por mes, de los últimos 6 meses."""
    hoy = timezone.localdate()
    meses = []
    y, m = hoy.year, hoy.month
    for _ in range(6):
        meses.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    meses.reverse()
    inicio_y, inicio_m = meses[0]
    fecha_inicio = timezone.make_aware(timezone.datetime(inicio_y, inicio_m, 1, 0, 0, 0))
    u_rows = (
        Usuario.objects.filter(date_joined__gte=fecha_inicio)
        .annotate(mes=TruncMonth('date_joined')).values('mes').annotate(total=Count('id'))
    )
    p_rows = (
        Proyecto.objects.filter(fecha_publicacion__gte=fecha_inicio)
        .annotate(mes=TruncMonth('fecha_publicacion')).values('mes').annotate(total=Count('id'))
    )
    u_map = {(r['mes'].year, r['mes'].month): r['total'] for r in u_rows if r['mes']}
    p_map = {(r['mes'].year, r['mes'].month): r['total'] for r in p_rows if r['mes']}
    return [
        {'label': _MESES_ES[mm - 1], 'usuarios': u_map.get((yy, mm), 0), 'proyectos': p_map.get((yy, mm), 0)}
        for yy, mm in meses
    ]
