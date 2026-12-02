"""Operaciones de negocio del ciclo de vida de los proyectos (SCRUM-156, Fase 2).

Patrón de la capa de servicios:
- una transacción (`transaction.atomic`) por operación;
- el proyecto se bloquea con `select_for_update` antes de decidir;
- los fallos se comunican con `PermissionDenied` / `ValidationError`;
- la autorización se consulta en `proyectos/policies.py`.

Las vistas conservan solo: permisos de rol/propiedad (404), parseo del input,
llamada al servicio y traducción de la excepción en un mensaje + redirect.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Avg, Count, Q, QuerySet, Sum
from django.utils import timezone

from contrataciones.models import Contratacion
from logs.services import registrar_auditoria
from usuarios.models import PerfilDesarrollador, PerfilEmpresa, Usuario

from .models import (
    CategoriaSolucion,
    ConfiguracionReputacion,
    Equipo,
    Proyecto,
    RegularizacionCierreProyecto,
    Valoracion,
)
from .policies import (
    ESTADOS_FINALIZABLES,
    ESTADOS_OPERATIVOS_HITOS_EQUIPOS,
    puede_finalizar_proyecto,
)

# RF 5.2.1 / 5.2.2: mínimo exigido al comentario cualitativo de una valoración.
MIN_COMENTARIO = 20
PLAZO_VALORACION_DIAS = 30
MENSAJE_REGULARIZACION_PENDIENTE = (
    'El proyecto requiere regularización administrativa de su fecha real de cierre '
    'antes de aceptar nuevas valoraciones.'
)
MIN_MOTIVO_REGULARIZACION = 20


def calcular_reputacion_bayesiana(
    promedio_simple,
    cantidad,
    promedio_global,
    minimo_confianza,
):
    """Ponderación exacta y redondeo HALF_UP únicamente al presentar el resultado.

    Fraction acepta también los cocientes exactos de sumas/conteos del ORM;
    evita perder empates (por ejemplo R=4/3, C=7/5 produce 1.375).
    """
    promedio_global = Fraction(str(promedio_global))
    if cantidad == 0:
        reputacion = promedio_global
    else:
        promedio_simple = Fraction(str(promedio_simple))
        cantidad = Fraction(cantidad)
        minimo_confianza = Fraction(minimo_confianza)
        reputacion = (
            cantidad * promedio_simple + minimo_confianza * promedio_global
        ) / (cantidad + minimo_confianza)
    return (Decimal(reputacion.numerator) / Decimal(reputacion.denominator)).quantize(
        Decimal('0.01'), rounding=ROUND_HALF_UP
    )


def obtener_minimo_confianza_reputacion():
    # Leer el catálogo no debe insertar la configuración ni abrir savepoints.
    # La escritura administrativa crea la fila cuando haga falta; hasta entonces
    # se usa el mismo default del modelo, sin una cache que pueda quedar obsoleta.
    minimo = ConfiguracionReputacion.objects.filter(pk=1).values_list(
        'minimo_confianza', flat=True,
    ).first()
    return minimo if minimo is not None else ConfiguracionReputacion().minimo_confianza


def actualizar_minimo_confianza_reputacion(
    nuevo_minimo: int,
    ejecutado_por: Usuario,
) -> ConfiguracionReputacion:
    if ejecutado_por.rol != 'administrador':
        raise PermissionDenied('Solo un administrador puede cambiar este valor.')
    with transaction.atomic():
        configuracion, _ = ConfiguracionReputacion.objects.select_for_update().get_or_create(
            pk=1
        )
        anterior = configuracion.minimo_confianza
        configuracion.minimo_confianza = nuevo_minimo
        configuracion.full_clean()
        configuracion.save(update_fields=['minimo_confianza', 'actualizado_en'])
        if anterior != nuevo_minimo:
            registrar_auditoria(
                usuario=ejecutado_por,
                accion='Actualizó el mínimo de confianza de reputación',
                tabla_afectada='configuracion_reputacion',
                registro_id=1,
                valor_anterior=f'minimo_confianza={anterior}',
                valor_nuevo=f'minimo_confianza={nuevo_minimo}',
            )
        return configuracion


def obtener_metricas_reputacion_desarrollador(usuario_id):
    return _obtener_metricas_reputacion(usuario_id, 'desarrollador', 'empresa')


def obtener_metricas_reputacion_empresa(usuario_id):
    return _obtener_metricas_reputacion(usuario_id, 'empresa', 'desarrollador')


def obtener_metricas_reputacion_empresas(usuario_ids):
    return _obtener_metricas_reputacion_bulk(usuario_ids, 'empresa', 'desarrollador')


def obtener_metricas_reputacion_desarrolladores(usuario_ids):
    return _obtener_metricas_reputacion_bulk(usuario_ids, 'desarrollador', 'empresa')


def _obtener_metricas_reputacion(usuario_id, destinatario, rol_evaluador):
    return _obtener_metricas_reputacion_bulk(
        [usuario_id], destinatario, rol_evaluador,
    )[usuario_id]


def _obtener_metricas_reputacion_bulk(usuario_ids, destinatario, rol_evaluador):
    """Tres lecturas por lote: destinatarios, cohorte completa y configuración.

    Solo se comparte trabajo dentro de esta llamada, sin cache persistente: una
    valoración o cambio de m debe ser visible en la siguiente petición.
    """
    usuario_ids = set(usuario_ids)
    if not usuario_ids:
        return {}
    from logs.db_objects import agregados_valoraciones

    agregados = agregados_valoraciones(usuario_ids, rol_evaluador, using=Valoracion.objects.db)
    if agregados is not None:
        recibidas, globales = agregados
    else:
        campo = f'{destinatario}_id'
        cohorte = Valoracion.objects.filter(rol_evaluador=rol_evaluador)
        recibidas = {
            fila[campo]: fila
            for fila in cohorte.filter(**{f'{campo}__in': usuario_ids})
            .order_by().values(campo).annotate(suma=Sum('puntuacion'), cantidad=Count('id'))
        }
        # C no se limita a los destinatarios de la página.
        globales = cohorte.aggregate(suma=Sum('puntuacion'), cantidad=Count('id'))
    promedio_global = (
        Fraction(globales['suma'], globales['cantidad'])
        if globales['cantidad'] else Fraction(3)
    )
    minimo_confianza = obtener_minimo_confianza_reputacion()
    return {
        usuario_id: _construir_metricas_reputacion(
            recibidas.get(usuario_id, {'suma': 0, 'cantidad': 0}),
            promedio_global, minimo_confianza,
        )
        for usuario_id in usuario_ids
    }


def _construir_metricas_reputacion(recibidas, promedio_global, minimo_confianza):
    # Sumas enteras y cocientes exactos: Avg del ORM devuelve float y puede
    # convertir un empate 1.375 en 1.374999... antes del redondeo final.
    cantidad = recibidas['cantidad']
    promedio_simple = Fraction(recibidas['suma'] or 0, cantidad or 1)
    return {
        'reputacion': calcular_reputacion_bayesiana(
            promedio_simple,
            cantidad,
            promedio_global,
            minimo_confianza,
        ),
        'promedio_simple': Decimal(promedio_simple.numerator) / Decimal(promedio_simple.denominator),
        'cantidad': cantidad,
        'referencia_inicial': cantidad == 0,
        'minimo_confianza': minimo_confianza,
        'promedio_global': Decimal(promedio_global.numerator) / Decimal(promedio_global.denominator),
        'promedio_simple_exacto': str(promedio_simple),
        'promedio_global_exacto': str(promedio_global),
    }


def serializar_metricas_reputacion(metricas):
    """Serializa el desglose bayesiano transparente para respuestas JSON."""
    return {
        'reputacion': str(metricas['reputacion']),
        'promedio_simple': f"{metricas['promedio_simple']:.2f}",
        'cantidad': metricas['cantidad'],
        'referencia_inicial': metricas['referencia_inicial'],
        'minimo_confianza': metricas['minimo_confianza'],
        'promedio_global': f"{metricas['promedio_global']:.2f}",
        'promedio_simple_exacto': metricas['promedio_simple_exacto'],
        'promedio_global_exacto': metricas['promedio_global_exacto'],
    }


def recalcular_reputacion_desarrollador(usuario_id: int) -> Decimal:
    """RF 5.3.1: persiste el promedio de valoraciones recibidas por el dev.

    Los campos denormalizados son la fuente que leen el listado de postulantes
    y el ranking del administrador; sin este escritor quedaban siempre en 0.00.
    """
    promedio = (
        Valoracion.objects.filter(
            desarrollador_id=usuario_id, rol_evaluador='empresa'
        ).aggregate(valor=Avg('puntuacion'))['valor']
        or 0
    )
    PerfilDesarrollador.objects.filter(usuario_id=usuario_id).update(
        calificacion_promedio=round(promedio, 2)
    )


def recalcular_reputacion_empresa(usuario_id: int) -> Decimal:
    """RF 5.3.1: persiste el promedio de valoraciones recibidas por la empresa."""
    promedio = (
        Valoracion.objects.filter(
            empresa_id=usuario_id, rol_evaluador='desarrollador'
        ).aggregate(valor=Avg('puntuacion'))['valor']
        or 0
    )
    PerfilEmpresa.objects.filter(usuario_id=usuario_id).update(
        calificacion_promedio=round(promedio, 2)
    )


def recalcular_proyectos_completados(usuario_id: int) -> int:
    """RF 7.2.1: proyectos distintos con contratación finalizada para el dev.

    Se recalcula desde las contrataciones en lugar de incrementar un contador:
    así no se desincroniza con cancelaciones ni con la reactivación admin.
    """
    total = (
        Contratacion.objects.filter(
            desarrollador_id=usuario_id, estado='finalizada'
        ).values('proyecto_id').distinct().count()
    )
    PerfilDesarrollador.objects.filter(usuario_id=usuario_id).update(
        num_proyectos_completados=total
    )


def desarrolladores_pendientes(proyecto: Proyecto) -> QuerySet[Contratacion]:
    """Participantes activos o finalizados aún no valorados por la empresa."""
    participantes = Contratacion.objects.filter(
        proyecto=proyecto,
        estado__in=('activa', 'finalizada'),
    ).values_list('desarrollador_id', flat=True)
    return Usuario.objects.filter(id__in=participantes).exclude(
        id__in=Valoracion.objects.filter(
            proyecto=proyecto, rol_evaluador='empresa'
        ).values_list('desarrollador_id', flat=True)
    )


def contar_calificaciones_pendientes_empresa(usuario_id):
    """RF 5.2.1: desarrolladores de proyectos finalizados pendientes por calificar por la empresa."""
    pares_finalizados = set(
        Contratacion.objects.filter(
            empresa_id=usuario_id,
            estado='finalizada',
            proyecto__estado='finalizado',
        ).values_list('proyecto_id', 'desarrollador_id')
    )
    if not pares_finalizados:
        return 0
    pares_valorados = set(
        Valoracion.objects.filter(
            empresa_id=usuario_id,
            rol_evaluador='empresa',
            proyecto_id__in={pid for pid, _ in pares_finalizados},
        ).values_list('proyecto_id', 'desarrollador_id')
    )
    return len(pares_finalizados - pares_valorados)


def contar_calificaciones_pendientes_desarrollador(usuario_id):
    """RF 5.2.1: proyectos finalizados cuya empresa sigue pendiente por calificar por el dev."""
    proyectos_finalizados = set(
        Contratacion.objects.filter(
            desarrollador_id=usuario_id,
            estado='finalizada',
            proyecto__estado='finalizado',
        ).values_list('proyecto_id', flat=True)
    )
    if not proyectos_finalizados:
        return 0
    proyectos_valorados = set(
        Valoracion.objects.filter(
            desarrollador_id=usuario_id,
            rol_evaluador='desarrollador',
            proyecto_id__in=proyectos_finalizados,
        ).values_list('proyecto_id', flat=True)
    )
    return len(proyectos_finalizados - proyectos_valorados)


def obtener_fecha_cierre_fiable(proyecto: Proyecto) -> datetime | None:
    """Devuelve el cierre fiable más reciente, automático o regularizado."""
    fecha_historial = (
        proyecto.historial_estados.filter(estado_nuevo='finalizado')
        .order_by('-fecha')
        .values_list('fecha', flat=True)
        .first()
    )
    fecha_regularizada = (
        RegularizacionCierreProyecto.objects.filter(proyecto=proyecto)
        .values_list('fecha_cierre', flat=True)
        .first()
    )
    fechas = [fecha for fecha in (fecha_historial, fecha_regularizada) if fecha is not None]
    return max(fechas, default=None)


def validar_plazo_valoracion(proyecto: Proyecto) -> None:
    """RF 5.3.3: permite valorar hasta 30 días después del cierre fiable."""
    if proyecto.estado != 'finalizado':
        raise ValidationError('Las valoraciones solo se habilitan al finalizar el proyecto.')

    fecha_finalizacion = obtener_fecha_cierre_fiable(proyecto)
    if fecha_finalizacion is None:
        raise ValidationError(MENSAJE_REGULARIZACION_PENDIENTE)
    if timezone.now() > fecha_finalizacion + timedelta(days=PLAZO_VALORACION_DIAS):
        raise ValidationError(
            'El plazo de 30 días para registrar valoraciones ya finalizó.'
        )


def regularizar_cierre_historico(
    proyecto_id,
    fecha_cierre,
    motivo,
    registrado_por,
    referencia_evidencia='',
):
    """Registra de forma explícita el cierre real de un proyecto legado."""
    if getattr(registrado_por, 'rol', None) != 'administrador':
        raise PermissionDenied('Solo un administrador puede regularizar cierres históricos.')

    motivo = (motivo or '').strip()
    if len(motivo) < MIN_MOTIVO_REGULARIZACION:
        raise ValidationError(
            f'El motivo debe tener al menos {MIN_MOTIVO_REGULARIZACION} caracteres.'
        )
    if not fecha_cierre or not isinstance(fecha_cierre, timezone.datetime):
        raise ValidationError('Debes indicar una fecha y hora de cierre válida.')
    if timezone.is_naive(fecha_cierre):
        raise ValidationError('La fecha y hora de cierre debe incluir zona horaria.')

    with transaction.atomic():
        proyecto = Proyecto.objects.select_for_update().get(pk=proyecto_id)
        if proyecto.estado != 'finalizado':
            raise ValidationError('Solo se pueden regularizar proyectos finalizados.')
        if proyecto.historial_estados.filter(estado_nuevo='finalizado').exists():
            raise ValidationError('El proyecto ya tiene un cierre fiable registrado.')
        if RegularizacionCierreProyecto.objects.filter(proyecto=proyecto).exists():
            raise ValidationError('El proyecto ya tiene una regularización de cierre registrada.')

        ahora = timezone.now()
        if fecha_cierre > ahora:
            raise ValidationError('La fecha de cierre no puede estar en el futuro.')
        if fecha_cierre < proyecto.fecha_publicacion:
            raise ValidationError(
                'La fecha de cierre no puede ser anterior a la publicación del proyecto.'
            )

        regularizacion = RegularizacionCierreProyecto.objects.create(
            proyecto=proyecto,
            fecha_cierre=fecha_cierre,
            motivo=motivo,
            referencia_evidencia=(referencia_evidencia or '').strip(),
            registrado_por=registrado_por,
        )
        registrar_auditoria(
            usuario=registrado_por,
            accion=f"Regularizó la fecha real de cierre del proyecto '{proyecto.titulo}'",
            tabla_afectada='regularizaciones_cierre_proyecto',
            registro_id=regularizacion.pk,
            valor_nuevo=(
                f'fecha_cierre={fecha_cierre.isoformat()}; motivo={motivo}; '
                f'evidencia={regularizacion.referencia_evidencia}'
            ),
        )

    return regularizacion


def validar_finalizacion(proyecto: Proyecto) -> None:
    """Reglas previas a finalizar: estado y hitos completados.

    Lanza `ValidationError` con el mensaje apto para el usuario final.
    """
    if proyecto.estado not in ESTADOS_FINALIZABLES:
        raise ValidationError(
            f"No se puede finalizar un proyecto con estado '{proyecto.get_estado_display()}'."
        )

    hitos_totales = proyecto.entregables.count()
    hitos_completados = proyecto.entregables.filter(estado='completado').count()

    if hitos_totales == 0:
        raise ValidationError('No puedes finalizar un proyecto que no tiene hitos definidos.')
    if hitos_completados < hitos_totales:
        pendientes = hitos_totales - hitos_completados
        raise ValidationError(
            f'No puedes finalizar el proyecto. Aún quedan {pendientes} hitos sin completar o validar.'
        )


def _finalizar_bloque(proyecto, ejecutado_por):
    """Ejecuta la finalización dentro de la transacción.

    El proyecto debe llegar con la fila bloqueada. Cierra las contrataciones
    activas, notifica al equipo y registra el cambio de estado en el historial.
    """
    contratos = Contratacion.objects.filter(proyecto=proyecto, estado='activa')

    desarrolladores = list(contratos.values_list('desarrollador_id', flat=True))
    if desarrolladores:
        from notificaciones.services import notificar_usuarios

        notificar_usuarios(
            usuario_ids=desarrolladores,
            proyecto=proyecto,
            tipo='aprobacion',
            mensaje=f"El proyecto '{proyecto.titulo}' ha finalizado. ¡Gracias por tu trabajo!",
        )

    contratos.update(estado='finalizada')

    for desarrollador_id in desarrolladores:
        recalcular_proyectos_completados(desarrollador_id)

    estado_anterior = proyecto.estado
    proyecto.estado = 'finalizado'
    proyecto.save()
    proyecto.registrar_cambio_estado(
        'finalizado', ejecutado_por, estado_anterior=estado_anterior
    )


def finalizar_proyecto(proyecto_id: int, ejecutado_por: Usuario) -> Proyecto:
    """Finaliza un proyecto: valida estado/hitos, cierra contratos y notifica.

    Devuelve el `Proyecto` finalizado. Lanza `PermissionDenied` si el proyecto
    no pertenece al usuario y `ValidationError` si alguna regla lo impide.
    """
    with transaction.atomic():
        proyecto = Proyecto.objects.select_for_update().get(id=proyecto_id)

        if proyecto.empresa_id != getattr(ejecutado_por, 'id', None):
            raise PermissionDenied('Este proyecto no pertenece a tu empresa.')
        if proyecto.estado == 'finalizado':
            raise ValidationError(
                f"El proyecto '{proyecto.titulo}' ya ha sido finalizado anteriormente."
            )
        if not puede_finalizar_proyecto(ejecutado_por, proyecto):
            raise ValidationError(
                f"No se puede finalizar un proyecto con estado '{proyecto.get_estado_display()}'."
            )

        validar_finalizacion(proyecto)
        _finalizar_bloque(proyecto, ejecutado_por)

    return proyecto


def valorar_y_finalizar_si_ultima(
    proyecto_id, desarrollador_id, puntuacion, comentario, ejecutado_por
):
    """Registra la valoración de la empresa y cierra el proyecto si era la última.

    Devuelve una tupla ``(finalizado, restantes)``:
    - ``(True, 0)`` si con esta valoración no quedan colaboradores pendientes;
    - ``(False, n)`` si aún faltan ``n`` colaboradores por calificar.

    Lanza `ValidationError` si la puntuación es inválida, si ya se valoró a
    ese desarrollador o si el proyecto no cumple las reglas de finalización.
    """
    try:
        puntuacion = int(puntuacion)
    except (TypeError, ValueError) as err:
        raise ValidationError('Debes seleccionar una puntuación.') from err
    if not 1 <= puntuacion <= 5:
        raise ValidationError('La puntuación debe estar entre 1 y 5.')

    # RF 5.2.1: el comentario cualitativo es obligatorio.
    comentario = (comentario or '').strip()
    if len(comentario) < MIN_COMENTARIO:
        raise ValidationError(
            f'El comentario es obligatorio y debe tener al menos {MIN_COMENTARIO} caracteres.'
        )

    with transaction.atomic():
        proyecto = Proyecto.objects.select_for_update().get(id=proyecto_id)

        if proyecto.empresa_id != getattr(ejecutado_por, 'id', None):
            raise PermissionDenied('Este proyecto no pertenece a tu empresa.')
        proyecto_ya_finalizado = proyecto.estado == 'finalizado'
        if proyecto_ya_finalizado:
            validar_plazo_valoracion(proyecto)
        elif proyecto.estado not in ESTADOS_FINALIZABLES:
            raise ValidationError(
                f"No se puede valorar en un proyecto con estado '{proyecto.get_estado_display()}'."
            )
        if Valoracion.objects.filter(
            proyecto=proyecto, desarrollador_id=desarrollador_id, rol_evaluador='empresa'
        ).exists():
            raise ValidationError('Ya has calificado a este desarrollador para este proyecto.')

        Valoracion.objects.create(
            proyecto=proyecto,
            empresa=ejecutado_por,
            desarrollador_id=desarrollador_id,
            puntuacion=puntuacion,
            comentario=comentario,
            rol_evaluador='empresa',
        )

        # RF 5.3.1: mantener el campo denormalizado en sincronía al calificar.
        recalcular_reputacion_desarrollador(desarrollador_id)

        restantes = desarrolladores_pendientes(proyecto).count()
        if restantes == 0 and not proyecto_ya_finalizado:
            validar_finalizacion(proyecto)
            _finalizar_bloque(proyecto, ejecutado_por)
            return True, 0

    return False, restantes


def registrar_valoracion_empresa(
    proyecto: Proyecto,
    desarrollador: Usuario,
    puntuacion: int,
    comentario: str,
) -> Valoracion:
    """Atomically record a developer's rating of the company and refresh company reputation."""
    from django.db import IntegrityError

    with transaction.atomic():
        if Valoracion.objects.filter(
            proyecto=proyecto,
            empresa=proyecto.empresa,
            desarrollador=desarrollador,
            rol_evaluador='desarrollador',
        ).exists():
            raise IntegrityError("Ya has calificado a esta empresa para este proyecto.")

        valoracion = Valoracion.objects.create(
            proyecto=proyecto,
            empresa=proyecto.empresa,
            desarrollador=desarrollador,
            puntuacion=puntuacion,
            comentario=comentario,
            rol_evaluador='desarrollador',
        )
        recalcular_reputacion_empresa(proyecto.empresa_id)

    return valoracion


def reabrir_postulaciones_proyecto(
    *,
    proyecto_id: int,
    empresa: Usuario,
    fecha_limite_raw: str,
) -> Proyecto:
    """Atomically validate and extend application deadline after a cancellation."""
    from datetime import datetime

    from django.shortcuts import get_object_or_404
    from django.utils import timezone

    from logs.services import registrar_auditoria

    with transaction.atomic():
        proyecto = get_object_or_404(
            Proyecto.objects.select_for_update(),
            id=proyecto_id,
            empresa=empresa,
        )
        hoy = timezone.localdate()
        if not (
            proyecto.estado == 'publicado'
            and proyecto.fecha_limite is not None
            and proyecto.fecha_limite < hoy
            and Contratacion.objects.filter(
                proyecto=proyecto, estado='cancelada'
            ).exists()
            and proyecto.vacantes_disponibles > 0
        ):
            raise ValidationError("Este proyecto no admite reabrir postulaciones.")

        try:
            nueva_fecha = datetime.strptime(fecha_limite_raw, '%Y-%m-%d').date()
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                "Indica una fecha válida de cierre de postulaciones."
            ) from exc

        if nueva_fecha <= hoy:
            raise ValidationError("El nuevo cierre debe ser posterior a hoy.")

        anterior = proyecto.fecha_limite
        proyecto.fecha_limite = nueva_fecha
        proyecto.save(update_fields=['fecha_limite'])
        registrar_auditoria(
            usuario=empresa,
            tabla_afectada='proyectos',
            registro_id=proyecto.pk,
            accion=f"Amplió cierre de postulaciones de {proyecto.titulo}"[:300],
            valor_anterior=anterior.isoformat(),
            valor_nuevo=nueva_fecha.isoformat(),
        )
    return proyecto


def desactivar_proyecto_oferta(
    *,
    proyecto_id: int,
    empresa: Usuario,
) -> tuple[bool, str]:
    """Atomically withdraw a published offer without contracts, rejecting and notifying applicants."""
    from django.shortcuts import get_object_or_404

    from notificaciones.services import notificar_usuarios
    from postulaciones.models import Postulacion

    with transaction.atomic():
        proyecto = get_object_or_404(
            Proyecto.objects.select_for_update(),
            id=proyecto_id,
            empresa=empresa,
        )

        if (
            proyecto.estado == 'publicado'
            and not Contratacion.objects.filter(proyecto=proyecto).exists()
        ):
            estado_anterior = proyecto.estado
            proyecto.estado = 'inactivo'
            proyecto.save()
            proyecto.registrar_cambio_estado(
                'inactivo', empresa, estado_anterior=estado_anterior
            )

            postulaciones = Postulacion.objects.filter(
                proyecto=proyecto, estado__in=['pendiente', 'en_negociacion']
            ).select_related('desarrollador')

            if postulaciones.exists():
                desarrolladores_notificar = [pos.desarrollador for pos in postulaciones]
                postulaciones.update(estado='rechazada')
                notificar_usuarios(
                    usuarios=desarrolladores_notificar,
                    tipo='alerta',
                    mensaje=(
                        f"El proyecto '{proyecto.titulo}' ha sido retirado por la empresa. "
                        "Tu postulación ya no está vigente."
                    ),
                )

            return (
                True,
                f"El proyecto '{proyecto.titulo}' ha sido retirado y los desarrolladores han sido notificados.",
            )

        return (
            False,
            "Solo puedes retirar una oferta publicada sin contratos. "
            "Los proyectos en ejecución requieren el flujo de terminación o resolución contractual.",
        )


def crear_equipo_proyecto(
    *,
    proyecto: Proyecto,
    nombre: str,
    miembros_ids: list[str],
) -> Any:
    """Atomically create a project team, attach active members, and notify them."""
    from notificaciones.services import notificar_usuarios

    from .models import Equipo

    with transaction.atomic():
        equipo = Equipo.objects.create(nombre=nombre, proyecto=proyecto)
        equipo.miembros.set(miembros_ids)
        notificar_usuarios(
            usuario_ids=miembros_ids,
            tipo='mensaje',
            mensaje=f"Has sido asignado al equipo '{equipo.nombre}' en el proyecto: {proyecto.titulo}",
        )
    return equipo


def crear_hito_proyecto(
    *,
    proyecto: Proyecto,
    titulo: str,
    descripcion: str,
    equipo: Any = None,
    desarrollador: Any = None,
    cambiado_por: Any = None,
) -> Any:
    """Atomically create a deliverable milestone and notify assigned developer, team, or all active devs."""
    from notificaciones.services import notificar_usuario, notificar_usuarios

    from .models import Entregable

    with transaction.atomic():
        hito = Entregable(
            proyecto=proyecto,
            titulo=titulo,
            descripcion=descripcion,
            equipo=equipo,
            desarrollador=desarrollador,
        )
        # N29: el actor queda en el historial si el hito devuelve el proyecto a en_desarrollo.
        hito.save(cambiado_por=cambiado_por)

        if desarrollador:
            notificar_usuario(
                usuario=desarrollador,
                tipo='avance',
                mensaje=f"Nueva tarea asignada de forma individual en '{proyecto.titulo}': {titulo}",
            )
        elif equipo:
            notificar_usuarios(
                usuarios=equipo.miembros.all(),
                tipo='avance',
                mensaje=f"Nueva tarea asignada a tu equipo '{equipo.nombre}': {titulo}",
            )
        else:
            desarrolladores = Contratacion.objects.desarrolladores_activos(proyecto)
            notificar_usuarios(
                usuarios=desarrolladores,
                tipo='avance',
                mensaje=f"Nueva tarea general en '{proyecto.titulo}': {titulo}",
            )

    return hito


class ErrorProyectoInvalido(Exception):
    """Domain error raised when project edit input is rejected before reaching the model."""


def permite_edicion_tecnica(proyecto: Proyecto) -> bool:
    """Las condiciones técnicas solo se editan en un proyecto publicado sin compromisos."""
    return (
        proyecto.estado == 'publicado'
        and not Contratacion.objects.filter(proyecto=proyecto).exists()
        and not proyecto.postulaciones.filter(estado='en_negociacion').exists()
    )


def categorias_para_edicion(proyecto: Proyecto) -> QuerySet[CategoriaSolucion]:
    """Categorías activas; conserva visible la actual aunque haya sido desactivada."""
    if proyecto.categoria_id:
        return CategoriaSolucion.objects.filter(Q(activo=True) | Q(pk=proyecto.categoria_id))
    return CategoriaSolucion.objects.filter(activo=True)


def actualizar_datos_basicos_proyecto(proyecto: Proyecto, titulo: str | None, prioridad: str | None) -> None:
    """Edita solo título y prioridad (proyecto con compromisos vigentes)."""
    titulo = (titulo or '').strip()
    if not titulo or len(titulo) > 200 or prioridad not in dict(Proyecto.PRIORIDAD):
        raise ErrorProyectoInvalido("Título o prioridad inválidos.")
    proyecto.titulo = titulo
    proyecto.prioridad = prioridad
    proyecto.save(update_fields=['titulo', 'prioridad'])


def _parsear_vacantes(valor: Any) -> int:
    try:
        vacantes = int(valor)
    except (ValueError, TypeError):
        vacantes = 0
    if vacantes < 1:
        raise ErrorProyectoInvalido("Las vacantes deben ser un número mayor o igual a 1.")
    return vacantes


def _resolver_tipo_solucion(
    tipo_solucion: str | None, categorias_solucion: QuerySet[CategoriaSolucion],
) -> tuple[CategoriaSolucion | None, str | None]:
    """Devuelve (categoría, tipo_solucion final); el slug dinámico gana sobre el fijo."""
    categoria = categorias_solucion.filter(slug=tipo_solucion).first()
    if categoria is None and tipo_solucion not in dict(Proyecto.TIPO_SOLUCION):
        raise ErrorProyectoInvalido("Error: el tipo de solución seleccionado no es válido.")
    return categoria, (categoria.slug if categoria else tipo_solucion)


def _normalizar_modalidad_ciudad(datos: Mapping[str, Any]) -> tuple[str, str]:
    modalidad = datos.get('modalidad', 'remoto')
    if modalidad not in dict(Proyecto.MODALIDAD):
        modalidad = 'remoto'
    ciudad = (datos.get('ciudad') or '').strip()
    return modalidad, ('' if modalidad == 'remoto' else ciudad)


def _validar_fecha_no_pasada(valor: str, hoy, msg_pasado: str, msg_formato: str) -> None:
    try:
        fecha = datetime.strptime(valor, '%Y-%m-%d').date()
    except ValueError:
        raise ErrorProyectoInvalido(msg_formato) from None
    if fecha < hoy:
        raise ErrorProyectoInvalido(msg_pasado)


def actualizar_proyecto(
    proyecto: Proyecto,
    datos: Mapping[str, Any],
    categorias_solucion: QuerySet[CategoriaSolucion],
) -> Proyecto:
    """Valida y guarda la edición completa de un proyecto publicado sin compromisos.

    Lanza `ErrorProyectoInvalido` ante entradas rechazadas antes del modelo y deja
    propagar el `ValidationError` de `full_clean()`.
    """
    vacantes = _parsear_vacantes(datos.get('vacantes', 1))

    with transaction.atomic():
        # Mismo lock que iniciar_negociacion_service: sin él, una negociación que se abre
        # entre el conteo y el guardado dejaría más cupos comprometidos que vacantes.
        Proyecto.objects.select_for_update().get(pk=proyecto.pk)
        _validar_vacantes_no_comprometidas(proyecto, vacantes)
        return _guardar_edicion_proyecto(proyecto, datos, categorias_solucion, vacantes)


def _validar_vacantes_no_comprometidas(proyecto: Proyecto, vacantes: int) -> None:
    contratos_activos = Contratacion.objects.filter(proyecto=proyecto, estado='activa').count()
    negociaciones_activas = proyecto.postulaciones.filter(estado='en_negociacion').count()
    comprometidas = contratos_activos + negociaciones_activas
    if vacantes < comprometidas:
        raise ErrorProyectoInvalido(
            f"No puedes reducir las vacantes a {vacantes} porque ya hay {comprometidas} "
            f"vacante(s) comprometida(s) ({contratos_activos} contratos activos y "
            f"{negociaciones_activas} en negociación)."
        )


def _guardar_edicion_proyecto(
    proyecto: Proyecto,
    datos: Mapping[str, Any],
    categorias_solucion: QuerySet[CategoriaSolucion],
    vacantes: int,
) -> Proyecto:

    fecha_limite = datos.get('fecha_limite') or None
    if fecha_limite:
        _validar_fecha_no_pasada(
            fecha_limite, timezone.now().date(),
            "La fecha límite no puede ser anterior a la fecha actual.",
            "Formato de fecha límite inválido.",
        )

    fecha_cumplimiento = (
        datos.get('fecha_cumplimiento') or None
        if 'fecha_cumplimiento' in datos
        else proyecto.fecha_cumplimiento
    )
    if 'fecha_cumplimiento' in datos and fecha_cumplimiento:
        _validar_fecha_no_pasada(
            fecha_cumplimiento, timezone.localdate(),
            "La fecha de cumplimiento no puede estar en el pasado.",
            "Formato de fecha de cumplimiento inválido.",
        )

    proyecto.titulo = datos.get('titulo')
    proyecto.descripcion = datos.get('descripcion')
    categoria, tipo_solucion = _resolver_tipo_solucion(
        datos.get('tipo_solucion'), categorias_solucion,
    )
    proyecto.categoria = categoria
    proyecto.tipo_solucion = tipo_solucion
    proyecto.prioridad = datos.get('prioridad', 'media')
    modalidad, ciudad = _normalizar_modalidad_ciudad(datos)
    proyecto.modalidad = modalidad
    proyecto.ciudad = ciudad
    proyecto.vacantes = vacantes
    proyecto.fecha_limite = fecha_limite
    proyecto.fecha_cumplimiento = fecha_cumplimiento
    # tipo_solucion se excluye porque admite slugs dinámicos de CategoriaSolucion
    # (ya validado contra TIPO_SOLUCION arriba cuando no hay categoría).
    proyecto.full_clean(exclude=['tipo_solucion'])
    proyecto.save()
    return proyecto


def publicar_proyecto(empresa: Usuario, datos: Mapping[str, Any]) -> Proyecto:
    """Valida y publica un proyecto nuevo de la empresa.

    Lanza `ErrorProyectoInvalido` ante entradas rechazadas antes del modelo y deja
    propagar el `ValidationError` de `full_clean()`.
    """
    pendientes = contar_calificaciones_pendientes_empresa(empresa.id)
    if pendientes > 0:
        raise ErrorProyectoInvalido(
            f"Debes calificar a los desarrolladores pendientes ({pendientes}) de tus "
            "proyectos finalizados antes de publicar un nuevo proyecto."
        )

    vacantes = _parsear_vacantes(datos.get('vacantes', 1))
    categoria, tipo_solucion = _resolver_tipo_solucion(
        datos.get('tipo_solucion'), CategoriaSolucion.objects.filter(activo=True),
    )

    fecha_limite = datos.get('fecha_limite') or None
    if fecha_limite:
        _validar_fecha_no_pasada(
            fecha_limite, timezone.now().date(),
            "La fecha límite no puede ser anterior a la fecha actual.",
            "Formato de fecha límite inválido.",
        )

    fecha_cumplimiento = (datos.get('fecha_cumplimiento') or '').strip()
    if not fecha_cumplimiento:
        raise ErrorProyectoInvalido("La fecha de cumplimiento es obligatoria.")
    _validar_fecha_no_pasada(
        fecha_cumplimiento, timezone.localdate(),
        "La fecha de cumplimiento no puede estar en el pasado.",
        "Formato de fecha de cumplimiento inválido.",
    )

    prioridad = datos.get('prioridad', 'media')
    if prioridad not in dict(Proyecto.PRIORIDAD):
        prioridad = 'media'
    modalidad, ciudad = _normalizar_modalidad_ciudad(datos)

    proyecto = Proyecto(
        empresa=empresa,
        titulo=datos.get('titulo'),
        descripcion=datos.get('descripcion'),
        categoria=categoria,
        tipo_solucion=tipo_solucion,
        prioridad=prioridad,
        modalidad=modalidad,
        ciudad=ciudad,
        vacantes=vacantes,
        fecha_limite=fecha_limite,
        fecha_cumplimiento=fecha_cumplimiento,
        estado='publicado',
    )
    # tipo_solucion se excluye porque admite slugs dinámicos de CategoriaSolucion
    # (ya validado contra TIPO_SOLUCION arriba cuando no hay categoría).
    proyecto.full_clean(exclude=['tipo_solucion'])
    proyecto.save()
    proyecto.registrar_cambio_estado('publicado', empresa, estado_anterior=None)
    return proyecto


class ErrorHitoProyecto(Exception):
    """Domain error raised when a milestone cannot be created.

    `codigo` distingue la causa (`estado`, `titulo_obligatorio`, `equipo`,
    `desarrollador`) y `proyecto` es la copia leída bajo lock, para re-renderizar.
    """

    def __init__(self, mensaje: str, *, codigo: str, proyecto: Proyecto) -> None:
        super().__init__(mensaje)
        self.codigo = codigo
        self.proyecto = proyecto


def registrar_hito_proyecto(
    proyecto_id: int,
    empresa: Usuario,
    *,
    titulo: str | None,
    descripcion: str | None,
    equipo_id: str | None,
    desarrollador_id: str | None,
) -> tuple[Proyecto, Any]:
    """Crea un hito revalidando bajo lock el estado del proyecto y las asignaciones (H-04)."""
    with transaction.atomic():
        # H-04: serializar la creación de hitos con la apertura de disputa bloqueando
        # primero el Proyecto.
        proyecto = Proyecto.objects.select_for_update().get(id=proyecto_id, empresa=empresa)
        if proyecto.estado not in ESTADOS_OPERATIVOS_HITOS_EQUIPOS:
            raise ErrorHitoProyecto(
                f"No se pueden agregar hitos a un proyecto {proyecto.get_estado_display().lower()}.",
                codigo='estado', proyecto=proyecto,
            )
        if not titulo:
            raise ErrorHitoProyecto(
                "El nombre del hito es obligatorio.", codigo='titulo_obligatorio', proyecto=proyecto,
            )

        equipo = None
        if equipo_id:
            equipo = Equipo.objects.filter(id=equipo_id, proyecto=proyecto).first()
            if not equipo:
                raise ErrorHitoProyecto(
                    "Error: El equipo seleccionado no pertenece a este proyecto.",
                    codigo='equipo', proyecto=proyecto,
                )

        # SCRUM-309 (HU-E13): el desarrollador asignado debe tener contratación activa.
        desarrollador = None
        if desarrollador_id:
            contratacion = (
                Contratacion.objects.filter(
                    proyecto=proyecto, desarrollador_id=desarrollador_id, estado='activa',
                )
                .select_related('desarrollador')
                .first()
            )
            if not contratacion:
                raise ErrorHitoProyecto(
                    "Error: El desarrollador seleccionado no tiene una contratación activa en este proyecto.",
                    codigo='desarrollador', proyecto=proyecto,
                )
            desarrollador = contratacion.desarrollador

        hito = crear_hito_proyecto(
            proyecto=proyecto, titulo=titulo, descripcion=descripcion,
            equipo=equipo, desarrollador=desarrollador, cambiado_por=empresa,
        )
    return proyecto, hito
