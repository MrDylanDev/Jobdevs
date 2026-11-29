"""Analytics, financial escrow, and chart series builders for the company dashboard."""

import json
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate, TruncMonth
from django.utils import timezone

from avances.models import Avance
from contrataciones.models import Contratacion, ContratoDigital
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto

MESES_NOMBRES = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']
COLORES_STACK = ['#00c853', '#38bdf8', '#a855f7', '#f59e0b', '#ec4899', '#10b981']


def build_inicio_activity_series(empresa_user, hoy=None):
    """Build daily 30-day operational activity series for the company overview chart."""
    if hoy is None:
        hoy = timezone.localdate()
    inicio_30d = hoy - timedelta(days=29)

    avances_por_dia = dict(
        Avance.objects.filter(
            proyecto__empresa=empresa_user,
            fecha_hora__date__gte=inicio_30d,
        )
        .annotate(dia=TruncDate('fecha_hora'))
        .values('dia')
        .annotate(c=Count('id'))
        .values_list('dia', 'c')
    )
    postulaciones_por_dia = dict(
        Postulacion.objects.filter(
            proyecto__empresa=empresa_user,
            fecha__date__gte=inicio_30d,
        )
        .annotate(dia=TruncDate('fecha'))
        .values('dia')
        .annotate(c=Count('id'))
        .values_list('dia', 'c')
    )
    hitos_por_dia = dict(
        Entregable.objects.filter(
            proyecto__empresa=empresa_user,
            estado='completado',
            fecha_creacion__date__gte=inicio_30d,
        )
        .annotate(dia=TruncDate('fecha_creacion'))
        .values('dia')
        .annotate(c=Count('id'))
        .values_list('dia', 'c')
    )

    dias_30 = [inicio_30d + timedelta(days=i) for i in range(30)]

    def _serie(conteo_map, label):
        puntos_30d = [
            {
                'fecha': d.isoformat(),
                'etiqueta': d.strftime('%d %b'),
                'valor': int(conteo_map.get(d, 0)),
            }
            for d in dias_30
        ]
        puntos_14d = puntos_30d[-14:]
        return {
            'label': label,
            'puntos_14d': puntos_14d,
            'puntos_30d': puntos_30d,
            'total_14d': sum(p['valor'] for p in puntos_14d),
            'total_30d': sum(p['valor'] for p in puntos_30d),
        }

    return {
        'avances': _serie(avances_por_dia, 'Entregables enviados'),
        'postulaciones': _serie(postulaciones_por_dia, 'Postulaciones recibidas'),
        'hitos': _serie(hitos_por_dia, 'Hitos completados'),
        'updated_at': timezone.now().isoformat(),
    }


def build_escrow_metrics(mis_contratos_digitales):
    """Compute committed budget, released funds, escrow balance, and secondary currencies."""
    contratos_formalizados = [
        c for c in mis_contratos_digitales
        if (c.firmado_empresa and c.firmado_desarrollador)
        or c.estado == 'firmado'
        or (c.contratacion_id is not None and c.contratacion.estado == 'activa')
    ]
    proyecto_ids_escrow = list({c.postulacion.proyecto_id for c in contratos_formalizados})
    hitos_por_proyecto = {}
    if proyecto_ids_escrow:
        hitos_rows = (
            Entregable.objects.filter(proyecto_id__in=proyecto_ids_escrow)
            .values('proyecto_id')
            .annotate(
                completados=Count('id', filter=Q(estado='completado')),
                totales=Count('id'),
            )
        )
        hitos_por_proyecto = {
            row['proyecto_id']: (row['completados'] or 0, row['totales'] or 0)
            for row in hitos_rows
        }

    totales_por_moneda = {}
    for c in contratos_formalizados:
        moneda_c = (getattr(c, 'moneda', None) or 'COP').upper()
        monto_c = Decimal(str(c.monto)) if c.monto is not None else Decimal(0)
        bucket = totales_por_moneda.setdefault(
            moneda_c, {'comprometido': Decimal(0), 'devengado': Decimal(0)}
        )
        bucket['comprometido'] += monto_c
        proyecto_c = c.postulacion.proyecto
        if proyecto_c.estado == 'finalizado':
            bucket['devengado'] += monto_c
        else:
            hitos_comp, hitos_tot = hitos_por_proyecto.get(proyecto_c.id, (0, 0))
            if hitos_tot > 0:
                bucket['devengado'] += Decimal(
                    round(monto_c * (Decimal(hitos_comp) / Decimal(hitos_tot)))
                )

    if 'COP' in totales_por_moneda:
        moneda_principal = 'COP'
    elif totales_por_moneda:
        moneda_principal = next(iter(totales_por_moneda))
    else:
        moneda_principal = 'COP'

    principal = totales_por_moneda.get(
        moneda_principal, {'comprometido': Decimal(0), 'devengado': Decimal(0)}
    )
    presupuesto_total_comprometido = principal['comprometido']
    fondos_liberados = principal['devengado']
    fondos_en_custodia = max(Decimal(0), presupuesto_total_comprometido - fondos_liberados)
    porcentaje_fondos_liberados = (
        round((fondos_liberados / presupuesto_total_comprometido) * 100)
        if presupuesto_total_comprometido > 0
        else 0
    )
    resumen_monedas_secundarias = [
        {
            'moneda': mon,
            'comprometido': datos['comprometido'],
            'devengado': datos['devengado'],
            'por_devengar': max(Decimal(0), datos['comprometido'] - datos['devengado']),
        }
        for mon, datos in totales_por_moneda.items()
        if mon != moneda_principal and datos['comprometido'] > 0
    ]

    return {
        'presupuesto_total_comprometido': presupuesto_total_comprometido,
        'fondos_liberados': fondos_liberados,
        'fondos_en_custodia': fondos_en_custodia,
        'porcentaje_fondos_liberados': porcentaje_fondos_liberados,
        'moneda_principal': moneda_principal,
        'resumen_monedas_secundarias': resumen_monedas_secundarias,
    }


def build_ledger_analytics(empresa_user, mis_contratos_digitales, hoy):
    """Build 6m/12m historical ledger datasets, re-hiring rate, and milestone compliance KPIs."""
    montos_mensuales = list(
        ContratoDigital.objects.filter(postulacion__proyecto__empresa=empresa_user)
        .annotate(mes_ledger=TruncMonth('fecha_creacion'))
        .values('mes_ledger')
        .annotate(total=Sum('monto'))
    )
    capital_ejecutado = sum((fila['total'] for fila in montos_mensuales), 0)
    montos_por_mes = {
        (fila['mes_ledger'].year, fila['mes_ledger'].month): fila['total']
        for fila in montos_mensuales
    }

    contratos_por_dev = (
        Contratacion.objects.filter(empresa=empresa_user)
        .values('desarrollador_id')
        .annotate(total=Count('id'))
    )
    total_devs_historicos = len(contratos_por_dev)
    devs_recontratados = sum(1 for d in contratos_por_dev if d['total'] > 1)
    tasa_recontratacion = (
        round((devs_recontratados / total_devs_historicos * 100), 1)
        if total_devs_historicos > 0
        else 0
    )

    hitos_stats = Entregable.objects.filter(
        proyecto__empresa=empresa_user
    ).aggregate(
        completados=Count('id', filter=Q(estado='completado')),
        totales=Count('id'),
    )
    hitos_completados_total = hitos_stats['completados'] or 0
    hitos_totales_total = hitos_stats['totales'] or 0
    tasa_cumplimiento_hitos = (
        round((hitos_completados_total / hitos_totales_total * 100), 1)
        if hitos_totales_total > 0
        else 100.0
    )

    ultimos_12_meses = []
    for i in range(11, -1, -1):
        anio = hoy.year
        mes = hoy.month - i
        while mes <= 0:
            mes += 12
            anio -= 1
        ultimos_12_meses.append((anio, mes, MESES_NOMBRES[mes - 1]))

    meses_ledger = [
        {'mes': nombre_mes, 'monto': float(montos_por_mes.get((anio, mes), 0))}
        for anio, mes, nombre_mes in ultimos_12_meses[-6:]
    ]

    monto_por_proyecto = {}
    for contrato in mis_contratos_digitales:
        pid = contrato.postulacion.proyecto_id
        monto_por_proyecto[pid] = monto_por_proyecto.get(pid, 0.0) + float(contrato.monto or 0)

    totales_hitos_por_proyecto = dict(
        Entregable.objects.filter(proyecto__empresa=empresa_user)
        .values('proyecto_id')
        .annotate(totales=Count('id'))
        .values_list('proyecto_id', 'totales')
    )

    hitos_completados_mensuales = list(
        Entregable.objects.filter(proyecto__empresa=empresa_user, estado='completado')
        .annotate(mes_hito=TruncMonth('fecha_creacion'))
        .values('mes_hito', 'proyecto_id')
        .annotate(cantidad=Count('id'))
    )

    hitos_qty_por_mes = {}
    liquidado_por_mes = {}
    for fila in hitos_completados_mensuales:
        mes_dt = fila['mes_hito']
        if not mes_dt:
            continue
        clave = (mes_dt.year, mes_dt.month)
        cant = int(fila['cantidad'] or 0)
        hitos_qty_por_mes[clave] = hitos_qty_por_mes.get(clave, 0) + cant

        pid = fila['proyecto_id']
        tot_hitos = totales_hitos_por_proyecto.get(pid, 0)
        monto_proy = monto_por_proyecto.get(pid, 0.0)
        if tot_hitos > 0 and monto_proy > 0:
            liquidado_por_mes[clave] = (
                liquidado_por_mes.get(clave, 0.0) + (monto_proy / tot_hitos) * cant
            )

    puntos_contratado_12m = [
        {'mes': nombre, 'valor': round(float(montos_por_mes.get((anio, mes), 0)), 2)}
        for anio, mes, nombre in ultimos_12_meses
    ]
    puntos_liquidado_12m = [
        {'mes': nombre, 'valor': round(float(liquidado_por_mes.get((anio, mes), 0.0)), 2)}
        for anio, mes, nombre in ultimos_12_meses
    ]
    puntos_hitos_12m = [
        {'mes': nombre, 'valor': int(hitos_qty_por_mes.get((anio, mes), 0))}
        for anio, mes, nombre in ultimos_12_meses
    ]

    chart_datasets = {
        'contratado': {
            'label': 'Presupuesto Contratado (COP)',
            'puntos_6m': puntos_contratado_12m[-6:],
            'puntos_12m': puntos_contratado_12m,
            'total_6m': round(sum(p['valor'] for p in puntos_contratado_12m[-6:]), 2),
            'total_12m': round(sum(p['valor'] for p in puntos_contratado_12m), 2),
        },
        'liquidado': {
            'label': 'Liquidaciones por Hitos Aprobados (COP)',
            'puntos_6m': puntos_liquidado_12m[-6:],
            'puntos_12m': puntos_liquidado_12m,
            'total_6m': round(sum(p['valor'] for p in puntos_liquidado_12m[-6:]), 2),
            'total_12m': round(sum(p['valor'] for p in puntos_liquidado_12m), 2),
        },
        'hitos_qty': {
            'label': 'Volumen de Hitos Aprobados (Cant.)',
            'puntos_6m': puntos_hitos_12m[-6:],
            'puntos_12m': puntos_hitos_12m,
            'total_6m': sum(p['valor'] for p in puntos_hitos_12m[-6:]),
            'total_12m': sum(p['valor'] for p in puntos_hitos_12m),
        },
    }

    return {
        'capital_ejecutado': capital_ejecutado,
        'total_devs_historicos': total_devs_historicos,
        'tasa_recontratacion': tasa_recontratacion,
        'hitos_completados_total': hitos_completados_total,
        'hitos_totales_total': hitos_totales_total,
        'tasa_cumplimiento_hitos': tasa_cumplimiento_hitos,
        'gauge_dash_hitos': int(float(tasa_cumplimiento_hitos) * 2.3876),
        'meses_ledger': meses_ledger,
        'chart_datasets_json': json.dumps(chart_datasets),
    }


def build_stack_breakdown(empresa_user, mis_contratos_digitales):
    """Build SVG donut breakdown by solution area (contract spend, project count, or demo fallback)."""
    gasto_por_tipo_map = {}
    for contrato in mis_contratos_digitales:
        tipo = contrato.postulacion.proyecto.tipo_solucion
        if tipo not in gasto_por_tipo_map:
            gasto_por_tipo_map[tipo] = {
                'postulacion__proyecto__tipo_solucion': tipo,
                'total': Decimal(0),
                'cantidad': 0,
            }
        gasto_por_tipo_map[tipo]['total'] += contrato.monto or Decimal(0)
        gasto_por_tipo_map[tipo]['cantidad'] += 1
    gasto_por_tipo = list(gasto_por_tipo_map.values())
    total_monto_gasto = sum((g['total'] for g in gasto_por_tipo), Decimal(0))

    breakdown_stack = []
    tipo_choices = dict(Proyecto.TIPO_SOLUCION)
    tiene_datos_reales_stack = False

    if gasto_por_tipo and total_monto_gasto > 0:
        tiene_datos_reales_stack = True
        cum_dash = 0.0
        for i, item in enumerate(gasto_por_tipo):
            pct = round((float(item['total']) / float(total_monto_gasto)) * 100)
            tipo_label = tipo_choices.get(item['postulacion__proyecto__tipo_solucion'], 'General')
            dash_len = round(pct * 2.3876, 1)
            breakdown_stack.append({
                'label': tipo_label,
                'total': float(item['total']),
                'es_cantidad_proyectos': False,
                'porcentaje': pct,
                'color': COLORES_STACK[i % len(COLORES_STACK)],
                'dash_length': dash_len,
                'dash_offset': round(-cum_dash, 1),
            })
            cum_dash += dash_len
    else:
        proy_por_tipo = list(
            Proyecto.objects.filter(empresa=empresa_user)
            .values('tipo_solucion')
            .annotate(cantidad=Count('id'))
        )
        total_proy_tipo = sum(p['cantidad'] for p in proy_por_tipo)
        if proy_por_tipo and total_proy_tipo > 0:
            tiene_datos_reales_stack = True
            cum_dash = 0.0
            for i, item in enumerate(proy_por_tipo):
                pct = round((float(item['cantidad']) / float(total_proy_tipo)) * 100)
                tipo_label = tipo_choices.get(item['tipo_solucion'], 'General')
                dash_len = round(pct * 2.3876, 1)
                breakdown_stack.append({
                    'label': tipo_label,
                    'total': item['cantidad'],
                    'es_cantidad_proyectos': True,
                    'porcentaje': pct,
                    'color': COLORES_STACK[i % len(COLORES_STACK)],
                    'dash_length': dash_len,
                    'dash_offset': round(-cum_dash, 1),
                })
                cum_dash += dash_len
        else:
            demo_items = [
                {'label': 'Sitio Web', 'porcentaje': 45, 'dash_length': 107.4},
                {'label': 'Aplicación Móvil', 'porcentaje': 30, 'dash_length': 71.6},
                {'label': 'Automatización', 'porcentaje': 25, 'dash_length': 59.7},
            ]
            cum_dash = 0.0
            for i, d in enumerate(demo_items):
                breakdown_stack.append({
                    'label': d['label'],
                    'porcentaje': d['porcentaje'],
                    'total': 0,
                    'es_cantidad_proyectos': False,
                    'color': COLORES_STACK[i % len(COLORES_STACK)],
                    'dash_length': d['dash_length'],
                    'dash_offset': round(-cum_dash, 1),
                })
                cum_dash += d['dash_length']

    return breakdown_stack, tiene_datos_reales_stack
