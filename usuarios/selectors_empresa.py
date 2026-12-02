"""Consultas de solo lectura del dashboard de la empresa.

Cada función arma una sección del dashboard a partir del usuario. No mutan datos
ni conocen HTTP; la vista solo las compone.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db.models import Count, Prefetch, Q
from django.urls import reverse
from django.utils import timezone

from avances.models import Avance
from contrataciones.models import Contratacion, ContratoDigital
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto, Valoracion

from .models import PerfilEmpresa

# SCRUM-228 (RF 2.2.1): estados que representan proyectos fuera del ciclo activo.
ESTADOS_HISTORIAL = ('finalizado', 'rechazado', 'inactivo', 'en_disputa')


def resumen_cuenta(usuario) -> dict[str, Any]:
    """Contadores de proyectos y contratos que alimentan las tarjetas y el onboarding."""
    proyectos = Proyecto.objects.filter(empresa=usuario).aggregate(
        total=Count('id', distinct=True),
        activos=Count('id', filter=Q(estado='en_desarrollo'), distinct=True),
        postulaciones_pendientes=Count(
            'postulaciones',
            filter=Q(postulaciones__estado='pendiente', estado__in=['publicado', 'en_desarrollo']),
        ),
    )
    contratos = Contratacion.objects.filter(empresa=usuario).aggregate(
        total=Count('id'),
        activos=Count('id', filter=Q(estado='activa')),
    )
    return {
        'proyectos_activos': proyectos['activos'],
        'contratados_activos': contratos['activos'],
        'ha_publicado': proyectos['total'] > 0,
        'ha_contratado': contratos['total'] > 0,
        'postulaciones_pendientes': proyectos['postulaciones_pendientes'],
    }


def _url_adjunto(avance) -> str | None:
    return reverse('descargar_archivo_avance', args=[avance.id]) if avance.archivo_adjunto else None


def _avance_para_revision(a) -> dict[str, Any]:
    """Fila de la bandeja de avances pendientes de revisión (todos los proyectos)."""
    return {
        'id': a.id,
        'proyecto_id': a.proyecto_id,
        'proyecto_titulo': a.proyecto.titulo if a.proyecto else '',
        'entregable_id': a.entregable_id,
        'entregable_titulo': a.entregable.titulo if a.entregable else '',
        'desarrollador_nombre': (a.desarrollador.nombre or a.desarrollador.username) if a.desarrollador else '',
        'descripcion': a.descripcion,
        'archivo_url': a.evidencia_url,
        'archivo_adjunto': _url_adjunto(a),
        'fecha_hora': a.fecha_hora,
    }


def _avance_de_proyecto(a) -> dict[str, Any]:
    """Avance pendiente que se muestra dentro de la tarjeta de un proyecto."""
    return {
        'id': a.id,
        'entregable_titulo': a.entregable.titulo if a.entregable else '',
        'desarrollador_nombre': a.desarrollador.nombre if a.desarrollador else '',
        'descripcion': a.descripcion,
        'archivo_url': a.evidencia_url,
        'archivo_adjunto': _url_adjunto(a),
        'fecha_hora': a.fecha_hora,
    }


def proyectos_en_desarrollo(usuario) -> dict[str, Any]:
    """Proyectos en curso con hitos, cupos y el avance pendiente de revisión de cada uno."""
    qs = Proyecto.objects.filter(
        empresa=usuario, estado__in=['en_desarrollo', 'en_revision']
    ).select_related('categoria').annotate(
        hitos_completados=Count('entregables', filter=Q(entregables__estado='completado')),
        hitos_totales=Count('entregables'),
    ).prefetch_related(
        Prefetch(
            'contrataciones',
            queryset=Contratacion.objects.filter(estado='activa').select_related('desarrollador'),
            to_attr='contratos_activos',
        ),
        Prefetch(
            'entregables',
            queryset=Entregable.objects.order_by('fecha_creacion'),
            to_attr='lista_hitos',
        ),
    )
    # RNF-10: conteos de negociación en una sola query en lugar de una por proyecto.
    proyectos = list(qs)
    ids = [p.id for p in proyectos]
    negociacion_counts = dict(
        Postulacion.objects.filter(proyecto_id__in=ids, estado='en_negociacion')
        .values('proyecto_id').annotate(c=Count('id')).values_list('proyecto_id', 'c')
    )
    avances = list(
        Avance.objects.filter(proyecto_id__in=ids, estado='pendiente')
        .select_related('desarrollador', 'entregable', 'proyecto').order_by('-fecha_hora')
    )
    avances_revision = [_avance_para_revision(a) for a in avances]
    avance_por_proyecto: dict[int, Any] = {}
    for a in avances:
        avance_por_proyecto.setdefault(a.proyecto_id, a)

    hoy = timezone.localdate()
    filas = []
    for p in proyectos:
        dev_ids = [c.desarrollador_id for c in p.contratos_activos]
        cupos_comprometidos = len(dev_ids) + negociacion_counts.get(p.id, 0)
        ap = avance_por_proyecto.get(p.id)
        filas.append({
            'proyecto_id': p.id,
            'titulo': p.titulo,
            'desarrolladores': ', '.join([c.desarrollador.nombre for c in p.contratos_activos]),
            'hitos_completados': p.hitos_completados,
            'hitos_totales': p.hitos_totales,
            'lista_hitos': [
                {'id': h.id, 'titulo': h.titulo, 'estado': h.estado, 'descripcion': h.descripcion}
                for h in getattr(p, 'lista_hitos', [])
            ],
            'avance_pendiente': _avance_de_proyecto(ap) if ap else None,
            'ultimo_avance': None,
            'fecha_fin': p.fecha_cumplimiento,
            'cumplimiento_vencido': bool(p.fecha_cumplimiento and p.fecha_cumplimiento < hoy),
            'estado': p.estado,
            'ids': ','.join(map(str, dev_ids)),
            'primer_dev_id': dev_ids[0] if dev_ids else None,
            'num_desarrolladores': len(dev_ids),
            'permite_edicion_basica': p.estado in ('en_desarrollo', 'en_revision'),
            'vacantes_totales': p.vacantes,
            'vacantes_disponibles': (
                max(0, p.vacantes - cupos_comprometidos) if p.estado == 'en_desarrollo' else 0
            ),
        })
    return {
        'filas': filas,
        'avances_revision': avances_revision,
        'total_avances': len(avances_revision),
    }


def roadmap_proyectos(en_desarrollo: list[dict], hoy) -> tuple[list[dict], dict | None]:
    """Próxima entrega técnica y roadmap por proyecto (Command Center)."""
    roadmap = []
    for idx, p in enumerate(en_desarrollo):
        hito_activo = next(
            (h for h in p.get('lista_hitos', []) if h['estado'] in ('en_revision', 'pendiente')), None,
        )
        dias_restantes = (p['fecha_fin'] - hoy).days if p.get('fecha_fin') else None
        roadmap.append({
            'proyecto_id': p['proyecto_id'],
            'titulo': p['titulo'],
            'hitos_completados': p['hitos_completados'],
            'hitos_totales': p['hitos_totales'],
            'porcentaje': (
                round(p['hitos_completados'] / p['hitos_totales'] * 100) if p['hitos_totales'] > 0 else 0
            ),
            'dias_restantes': dias_restantes,
            'vencido': dias_restantes is not None and dias_restantes < 0,
            'hito_activo_titulo': hito_activo['titulo'] if hito_activo else 'Entregable técnico final',
            'fecha': p.get('fecha_fin'),
            'hitos': p.get('lista_hitos', []),
            'es_primero': idx == 0,
        })
    return roadmap, (roadmap[0] if roadmap else None)


def perfil_o_transitorio(usuario) -> PerfilEmpresa:
    """El GET del dashboard no debe crear datos: las cuentas heredadas usan una instancia transitoria."""
    return PerfilEmpresa.objects.filter(usuario=usuario).first() or PerfilEmpresa(usuario=usuario)


def ofertas_publicadas(usuario, hoy) -> list[Proyecto]:
    """Convocatorias publicadas con sus conteos; marca cierre próximo y posibilidad de reapertura."""
    ofertas = list(
        Proyecto.objects.filter(empresa=usuario, estado='publicado')
        .select_related('categoria')
        .annotate(
            num_candidatos=Count(
                'postulaciones', filter=Q(postulaciones__estado__in=['pendiente', 'en_negociacion']),
                distinct=True,
            ),
            num_pendientes=Count(
                'postulaciones', filter=Q(postulaciones__estado='pendiente'), distinct=True,
            ),
            num_contratos=Count('contrataciones', distinct=True),
            num_contratos_cancelados=Count(
                'contrataciones', filter=Q(contrataciones__estado='cancelada'), distinct=True,
            ),
            num_contratos_activos=Count(
                'contrataciones', filter=Q(contrataciones__estado='activa'), distinct=True,
            ),
            num_negociaciones=Count(
                'postulaciones', filter=Q(postulaciones__estado='en_negociacion'), distinct=True,
            ),
        )
        .order_by('-fecha_publicacion')
    )
    # RF 2.2.1: marca las convocatorias que cierran en las próximas 48 horas.
    limite_48h = hoy + timedelta(days=2)
    for proyecto in ofertas:
        proyecto.cierra_pronto = bool(
            proyecto.fecha_limite and hoy <= proyecto.fecha_limite <= limite_48h
        )
        proyecto.puede_reabrir = bool(
            proyecto.fecha_limite and proyecto.fecha_limite < hoy
            and proyecto.num_contratos_cancelados
            and proyecto.vacantes > proyecto.num_contratos_activos + proyecto.num_negociaciones
        )
    return ofertas


def pasos_onboarding(perfil, ha_publicado: bool, ha_contratado: bool) -> dict[str, Any]:
    """Onboarding: 4 pasos iniciales para que la empresa active su cuenta."""
    pasos = [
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
    completados = sum(1 for paso in pasos if paso['completado'])
    return {
        'pasos': pasos,
        'completados': completados,
        'porcentaje': round((completados / len(pasos)) * 100),
    }


def postulaciones_pendientes(usuario):
    return Postulacion.objects.filter(
        proyecto__empresa=usuario, estado='pendiente',
        proyecto__estado__in=['publicado', 'en_desarrollo'],
    )


def valoraciones_recibidas(usuario) -> dict[str, Any]:
    """Valoraciones que los desarrolladores hicieron a la empresa, con su distribución."""
    lista = list(
        Valoracion.objects.filter(empresa=usuario, rol_evaluador='desarrollador')
        .select_related('desarrollador', 'desarrollador__perfil_desarrollador', 'proyecto')
        .order_by('-fecha')
    )
    total = len(lista)
    promedio = sum(v.puntuacion for v in lista) / total if total > 0 else 0.0
    conteo = {5: 0, 4: 0, 3: 0, 2: 0, 1: 0}
    for val in lista:
        if val.puntuacion in conteo:
            conteo[val.puntuacion] += 1
    return {
        'lista': lista,
        'total': total,
        'promedio': promedio,
        'conteo': conteo,
        'porcentaje': {
            k: round((conteo[k] / total) * 100) if total > 0 else 0 for k in conteo
        },
    }


def colaboradores_activos(usuario):
    return Contratacion.objects.filter(
        empresa=usuario, estado='activa', proyecto__estado='en_desarrollo',
    ).select_related('desarrollador__perfil_desarrollador', 'proyecto')


def contratos_digitales(usuario):
    """Contratos digitales gestionados in-situ (Módulo 8 / SCRUM-204)."""
    return ContratoDigital.objects.filter(
        postulacion__proyecto__empresa=usuario
    ).select_related(
        'postulacion__proyecto', 'postulacion__desarrollador',
        'postulacion__desarrollador__perfil_desarrollador', 'contratacion',
    ).order_by('-fecha_actualizacion')


def historial_proyectos(usuario, estado_solicitado: str) -> dict[str, Any]:
    """SCRUM-228 (RF 2.2.1): historial completo con filtro opcional por estado."""
    finalizados = Proyecto.objects.filter(
        empresa=usuario, estado='finalizado'
    ).select_related('categoria').annotate(
        num_desarrolladores=Count('contrataciones')
    ).prefetch_related('contrataciones__desarrollador').order_by('-fecha_publicacion')

    estado_actual = estado_solicitado
    inactivos_qs = Proyecto.objects.filter(empresa=usuario, estado__in=ESTADOS_HISTORIAL)
    if estado_actual in ESTADOS_HISTORIAL:
        inactivos_qs = inactivos_qs.filter(estado=estado_actual)
    else:
        estado_actual = ''

    inactivos = list(inactivos_qs.select_related('categoria').annotate(
        num_desarrolladores=Count('contrataciones', distinct=True),
        hitos_completados=Count('entregables', filter=Q(entregables__estado='completado'), distinct=True),
        hitos_totales=Count('entregables', distinct=True),
    ).prefetch_related(
        'contrataciones__desarrollador',
        'contrataciones__desarrollador__perfil_desarrollador',
    ).order_by('-fecha_publicacion'))

    finalizados_ids = [p.id for p in inactivos if p.estado == 'finalizado']
    valorados_por_proyecto: dict[int, set] = {}
    if finalizados_ids:
        for pid, did in Valoracion.objects.filter(
            proyecto_id__in=finalizados_ids, rol_evaluador='empresa'
        ).values_list('proyecto_id', 'desarrollador_id'):
            valorados_por_proyecto.setdefault(pid, set()).add(did)
    for p in inactivos:
        if p.estado == 'finalizado':
            ya_valorados = valorados_por_proyecto.get(p.id, set())
            p.tiene_pendientes_calificar = any(
                c.estado in ('activa', 'finalizada') and c.desarrollador_id not in ya_valorados
                for c in p.contrataciones.all()
            )
        else:
            p.tiene_pendientes_calificar = False

    conteos = dict(
        Proyecto.objects.filter(empresa=usuario, estado__in=ESTADOS_HISTORIAL)
        .values('estado').annotate(c=Count('id')).values_list('estado', 'c')
    )
    return {
        'finalizados': finalizados,
        'inactivos': inactivos,
        'estado_actual': estado_actual,
        'por_estado': {estado: conteos.get(estado, 0) for estado in ESTADOS_HISTORIAL},
    }
