"""Analytics series builders for the developer dashboard."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.db.models import Avg, Count
from django.db.models.functions import TruncMonth
from django.utils import timezone

from avances.models import Avance
from proyectos.models import Valoracion

MESES_NOMBRES = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']


def build_dev_activity_series(desarrollador: Any, mis_postulaciones: Any) -> tuple[list[dict[str, Any]], int, int]:
    """Build 6-month activity series (milestones, applications, average rating) for a developer."""
    hoy_grafica = timezone.now().date()
    ventana_meses = [
        (
            hoy_grafica.year - (1 if (hoy_grafica.month - i - 1) < 0 else 0),
            (hoy_grafica.month - i - 1) % 12 + 1,
        )
        for i in range(5, -1, -1)
    ]
    inicio_ventana = timezone.make_aware(
        datetime(ventana_meses[0][0], ventana_meses[0][1], 1)
    )
    avances_por_mes = {
        (row['mes'].year, row['mes'].month): row['total']
        for row in Avance.objects.filter(
            desarrollador=desarrollador,
            fecha_hora__gte=inicio_ventana,
        )
        .annotate(mes=TruncMonth('fecha_hora'))
        .values('mes')
        .annotate(total=Count('id'))
        if row['mes'] is not None
    }
    posts_por_mes = {
        (row['mes'].year, row['mes'].month): row['total']
        for row in mis_postulaciones.filter(fecha__gte=inicio_ventana)
        .annotate(mes=TruncMonth('fecha'))
        .values('mes')
        .annotate(total=Count('id'))
        if row['mes'] is not None
    }
    valoraciones_por_mes = {
        (row['mes'].year, row['mes'].month): row['promedio']
        for row in Valoracion.objects.filter(
            desarrollador=desarrollador,
            rol_evaluador='empresa',
            fecha__gte=inicio_ventana,
        )
        .annotate(mes=TruncMonth('fecha'))
        .values('mes')
        .annotate(promedio=Avg('puntuacion'))
        if row['mes'] is not None
    }

    serie_puntos: list[dict[str, Any]] = []
    total_hitos_6m = 0
    total_posts_6m = 0

    for y, m in ventana_meses:
        c_avances = avances_por_mes.get((y, m), 0)
        c_posts = posts_por_mes.get((y, m), 0)
        v_mes = valoraciones_por_mes.get((y, m))
        calif_num = round(float(v_mes), 1) if v_mes else 0.0

        serie_puntos.append({
            'etiqueta': MESES_NOMBRES[m - 1],
            'hitos': c_avances,
            'postulaciones': c_posts,
            'calificacion': calif_num,
            'fecha': f"{MESES_NOMBRES[m - 1]} {y}",
        })
        total_hitos_6m += c_avances
        total_posts_6m += c_posts

    return serie_puntos, total_hitos_6m, total_posts_6m
