import json
import logging
from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from postulaciones.models import Postulacion

from .. import services
from ..models import CategoriaSolucion, Proyecto
from ..policies import estado_admite_edicion
from ._helpers import _es_htmx, _espera_json

logger = logging.getLogger(__name__)


@login_required
def crear_proyecto(request):
    wants_json = _espera_json(request, allow_format_param=True)
    es_htmx = _es_htmx(request, allow_format_param=True)
    es_ajax = wants_json

    def responder_error(msg):
        if es_ajax:
            return JsonResponse({'ok': False, 'mensaje': msg}, status=400)
        if es_htmx:
            response = HttpResponse(status=200)
            response['HX-Trigger'] = json.dumps({
                'jobdevs:toast': {'tipo': 'error', 'mensaje': msg},
            })
            return response
        messages.error(request, msg)
        return redirect(reverse('dashboard_empresa') + '#ofertas')

    if request.user.rol != 'empresa':
        return responder_error("Solo las empresas pueden publicar proyectos.")

    categorias_solucion = CategoriaSolucion.objects.filter(activo=True)

    if request.method == 'POST':
        pendientes_calificar = services.contar_calificaciones_pendientes_empresa(request.user.id)
        if pendientes_calificar > 0:
            return responder_error(
                f"Debes calificar a los desarrolladores pendientes ({pendientes_calificar}) de tus proyectos finalizados antes de publicar un nuevo proyecto."
            )
        try:
            try:
                vacantes = int(request.POST.get('vacantes', 1))
            except (ValueError, TypeError):
                vacantes = 0

            if vacantes < 1:
                return responder_error(
                    "Las vacantes deben ser un número mayor o igual a 1."
                )

            tipo_solucion = request.POST.get('tipo_solucion')
            categoria = categorias_solucion.filter(slug=tipo_solucion).first()
            if categoria is None and tipo_solucion not in dict(Proyecto.TIPO_SOLUCION):
                return responder_error(
                    "Error: el tipo de solución seleccionado no es válido."
                )

            # Hallazgo 9: Validar que fecha_limite no sea en el pasado
            fecha_limite = request.POST.get('fecha_limite') or None
            if fecha_limite:
                try:
                    fecha_limite_dt = datetime.strptime(fecha_limite, '%Y-%m-%d').date()
                    if fecha_limite_dt < timezone.now().date():
                        return responder_error(
                            "La fecha límite no puede ser anterior a la fecha actual."
                        )
                except ValueError:
                    return responder_error("Formato de fecha límite inválido.")

            fecha_cumplimiento = (request.POST.get('fecha_cumplimiento') or '').strip()
            if not fecha_cumplimiento:
                return responder_error("La fecha de cumplimiento es obligatoria.")
            try:
                fecha_cumplimiento_dt = datetime.strptime(
                    fecha_cumplimiento, '%Y-%m-%d'
                ).date()
                if fecha_cumplimiento_dt < timezone.localdate():
                    return responder_error(
                        "La fecha de cumplimiento no puede estar en el pasado."
                    )
            except ValueError:
                return responder_error("Formato de fecha de cumplimiento inválido.")

            prioridad = request.POST.get('prioridad', 'media')
            if prioridad not in dict(Proyecto.PRIORIDAD):
                prioridad = 'media'

            modalidad = request.POST.get('modalidad', 'remoto')
            if modalidad not in dict(Proyecto.MODALIDAD):
                modalidad = 'remoto'
            ciudad = (request.POST.get('ciudad') or '').strip()
            if modalidad == 'remoto':
                ciudad = ''

            proyecto = Proyecto(
                empresa=request.user,
                titulo=request.POST.get('titulo'),
                descripcion=request.POST.get('descripcion'),
                categoria=categoria,
                tipo_solucion=categoria.slug if categoria else tipo_solucion,
                prioridad=prioridad,
                modalidad=modalidad,
                ciudad=ciudad,
                vacantes=vacantes,
                fecha_limite=fecha_limite,
                fecha_cumplimiento=fecha_cumplimiento,
                estado='publicado',
            )
            # Hallazgo 18: full_clean() para capturar validaciones de modelo de forma limpia.
            # tipo_solucion se excluye porque admite slugs dinamicos de CategoriaSolucion
            # (ya validado contra TIPO_SOLUCION por la vista cuando no hay categoria).
            proyecto.full_clean(exclude=['tipo_solucion'])
            proyecto.save()
            proyecto.registrar_cambio_estado(
                'publicado', request.user, estado_anterior=None
            )

            msg_exito = f"¡Proyecto '{proyecto.titulo}' publicado exitosamente!"
            if es_ajax:
                return JsonResponse({
                    'ok': True,
                    'mensaje': msg_exito,
                    'proyecto_id': proyecto.id,
                    'redirect_url': reverse('dashboard_empresa') + '#ofertas',
                })
            if es_htmx:
                response = HttpResponse(status=204)
                response['HX-Trigger'] = json.dumps({
                    'jobdevs:toast': {'tipo': 'success', 'mensaje': msg_exito},
                    'jobdevs:proyecto-creado': {
                        'proyecto_id': proyecto.id,
                        'reload_hash': 'ofertas',
                    },
                })
                return response

            messages.success(request, msg_exito)
            return redirect(reverse('dashboard_empresa') + '#ofertas')
        except ValidationError as ve:
            return responder_error(f"Error de validación: {', '.join(ve.messages)}")
        except Exception:
            logger.exception("Error inesperado creando proyecto para usuario %s", request.user.id)
            return responder_error("Ocurrió un error interno al crear el proyecto.")

    return redirect(reverse('dashboard_empresa') + '#ofertas')


def _render_ofertas_htmx(request, *, toast=None):
    """Renderiza el partial _tab_ofertas.html actualizado para respuestas HTMX."""
    hoy = timezone.localdate()
    limite_48h = hoy + timedelta(days=2)
    mis_ofertas = list(
        Proyecto.objects.filter(empresa=request.user, estado='publicado')
        .select_related('categoria')
        .annotate(
            num_candidatos=Count(
                'postulaciones',
                filter=Q(postulaciones__estado__in=['pendiente', 'en_negociacion']),
                distinct=True,
            ),
            num_pendientes=Count(
                'postulaciones',
                filter=Q(postulaciones__estado='pendiente'),
                distinct=True,
            ),
            num_contratos=Count('contrataciones', distinct=True),
            num_contratos_cancelados=Count(
                'contrataciones',
                filter=Q(contrataciones__estado='cancelada'),
                distinct=True,
            ),
            num_contratos_activos=Count(
                'contrataciones',
                filter=Q(contrataciones__estado='activa'),
                distinct=True,
            ),
            num_negociaciones=Count(
                'postulaciones',
                filter=Q(postulaciones__estado='en_negociacion'),
                distinct=True,
            ),
        )
        .order_by('-fecha_publicacion')
    )
    for proyecto in mis_ofertas:
        proyecto.cierra_pronto = bool(
            proyecto.fecha_limite and hoy <= proyecto.fecha_limite <= limite_48h
        )
        proyecto.puede_reabrir = bool(
            proyecto.fecha_limite
            and proyecto.fecha_limite < hoy
            and proyecto.num_contratos_cancelados
            and proyecto.vacantes
            > proyecto.num_contratos_activos + proyecto.num_negociaciones
        )

    total_vacantes_ofertas = sum(p.vacantes for p in mis_ofertas)
    total_postulaciones = Postulacion.objects.filter(
        proyecto__empresa=request.user,
        estado='pendiente',
        proyecto__estado__in=['publicado', 'en_desarrollo'],
    ).count()

    response = render(
        request,
        'empresa/partials/_tab_ofertas.html',
        {
            'mis_ofertas': mis_ofertas,
            'total_vacantes_ofertas': total_vacantes_ofertas,
            'total_postulaciones': total_postulaciones,
            'fecha_minima_reapertura': (hoy + timedelta(days=1)).isoformat(),
            'htmx_ofertas_activa': True,
        },
    )
    if toast:
        tipo, mensaje = toast
        response['HX-Trigger'] = json.dumps({
            'jobdevs:toast': {'tipo': tipo, 'mensaje': mensaje},
        })
    return response


@login_required
@require_POST
def reabrir_postulaciones(request, proyecto_id):
    """Amplía explícitamente solo el plazo de postulación tras una cancelación."""
    if request.user.rol != 'empresa':
        raise PermissionDenied

    from ..services import reabrir_postulaciones_proyecto

    error_msg = None
    try:
        reabrir_postulaciones_proyecto(
            proyecto_id=proyecto_id,
            empresa=request.user,
            fecha_limite_raw=request.POST.get('fecha_limite', ''),
        )
    except ValidationError as exc:
        error_msg = ' '.join(exc.messages)

    if error_msg:
        if _es_htmx(request):
            return _render_ofertas_htmx(request, toast=('error', error_msg))
        messages.error(request, error_msg)
        return redirect('dashboard_empresa')

    msg_ok = "Convocatoria reabierta con el nuevo plazo de postulación."
    if _es_htmx(request):
        return _render_ofertas_htmx(request, toast=('success', msg_ok))
    messages.success(request, msg_ok)
    return redirect(f"{reverse('dashboard_empresa')}#ofertas")


@login_required
@require_http_methods(["GET", "POST"])
def editar_proyecto(request, proyecto_id):
    if request.user.rol != 'empresa':
        messages.error(request, "Solo las empresas pueden editar proyectos.")
        return redirect('dashboard_empresa')

    proyecto = get_object_or_404(Proyecto, id=proyecto_id, empresa=request.user)

    if not estado_admite_edicion(proyecto):
        messages.error(
            request, "No puedes editar un proyecto retirado, finalizado o en disputa."
        )
        return redirect('dashboard_empresa')

    permite_edicion_tecnica = services.permite_edicion_tecnica(proyecto)

    if request.method == 'POST' and not permite_edicion_tecnica:
        try:
            services.actualizar_datos_basicos_proyecto(
                proyecto, request.POST.get('titulo'), request.POST.get('prioridad'),
            )
        except services.ErrorEdicionProyecto as exc:
            messages.error(request, str(exc))
            return redirect('editar_proyecto', proyecto_id=proyecto.id)
        messages.success(request, "Datos básicos del proyecto actualizados.")
        if _espera_json(request):
            return JsonResponse({
                'status': 'ok',
                'message': 'Datos básicos del proyecto actualizados.',
            })
        return redirect(f"{reverse('dashboard_empresa')}#desarrollo")

    categorias_solucion = services.categorias_para_edicion(proyecto)

    if request.method == 'POST':
        try:
            services.actualizar_proyecto(proyecto, request.POST, categorias_solucion)

            messages.success(
                request, f"Proyecto '{proyecto.titulo}' actualizado exitosamente."
            )
            if _espera_json(request):
                return JsonResponse({
                    'status': 'ok',
                    'message': f"Proyecto '{proyecto.titulo}' actualizado exitosamente.",
                })
            return redirect(f"{reverse('dashboard_empresa')}#ofertas")
        except services.ErrorEdicionProyecto as exc:
            messages.error(request, str(exc))
            return redirect('editar_proyecto', proyecto_id=proyecto.id)
        except ValidationError as ve:
            msg = f"Error de validación: {', '.join(ve.messages)}"
            messages.error(request, msg)
            if _espera_json(request):
                return JsonResponse({'status': 'error', 'message': msg}, status=400)
            return redirect('editar_proyecto', proyecto_id=proyecto.id)
        except Exception:
            logger.exception("Error inesperado editando proyecto %s", proyecto.id)
            msg = "Ocurrió un error interno al actualizar el proyecto."
            messages.error(request, msg)
            if _espera_json(request):
                return JsonResponse({'status': 'error', 'message': msg}, status=500)
            return redirect('editar_proyecto', proyecto_id=proyecto.id)

    return render(
        request,
        'proyectos/editar_proyecto.html',
        {
            'proyecto': proyecto,
            'categorias_solucion': categorias_solucion,
            'permite_edicion_tecnica': permite_edicion_tecnica,
        },
    )


@login_required
@require_POST
def desactivar_proyecto(request, proyecto_id):
    if request.user.rol != 'empresa':
        return redirect('inicio')

    from ..services import desactivar_proyecto_oferta

    retirado, msg = desactivar_proyecto_oferta(
        proyecto_id=proyecto_id,
        empresa=request.user,
    )
    toast_tipo = 'info' if retirado else 'error'

    if _es_htmx(request):
        return _render_ofertas_htmx(request, toast=(toast_tipo, msg))
    getattr(messages, toast_tipo)(request, msg)
    return redirect('dashboard_empresa')
