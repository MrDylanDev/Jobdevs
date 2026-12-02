import json
import logging
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import URLValidator
from django.db.models import Count, Q
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from config.http import es_htmx, espera_json, htmx_toast_header
from contrataciones.models import Contratacion
from proyectos.models import Entregable, Proyecto

from .models import Avance
from .services import (
    ESTADOS_PROYECTO_REVISABLES,
    EXTENSIONES_PERMITIDAS,
    MAX_AVANCE_BYTES,
    hitos_pendientes_para_desarrollador,
    registrar_avance_proyecto,
    revisar_avance_empresa,
)
from .services import validar_archivo_adjunto as _validar_archivo_adjunto

logger = logging.getLogger(__name__)

__all__ = [
    'ESTADOS_PROYECTO_REVISABLES',
    'EXTENSIONES_PERMITIDAS',
    'MAX_AVANCE_BYTES',
    '_validar_archivo_adjunto',
    'registrar_avance',
    'revisar_avance',
    'ver_avances',
]


def _es_ajax(request):
    return espera_json(request, allow_format_param=True)


def _es_htmx(request):
    return es_htmx(request, allow_format_param=True)


def _json_error(msg, status=400):
    return JsonResponse({'ok': False, 'error': msg, 'mensaje': msg}, status=status)


def _htmx_error(msg, status=400):
    return HttpResponse(
        f'<div class="jdm-error"><i data-lucide="alert-triangle"></i><span>{escape(msg)}</span></div>',
        status=status,
    )


def _clave_r2_evidencia_valida(clave, usuario):
    """La clave debe pertenecer al espacio de evidencias del propio usuario."""
    prefijo = f"avances/evidencias/{usuario.id}/"
    return (
        len(clave) <= 255
        and clave.startswith(prefijo)
        and '..' not in clave
        and len(clave) > len(prefijo)
    )


@login_required
def registrar_avance(request, proyecto_id):
    is_ajax = _es_ajax(request)
    is_htmx = _es_htmx(request)

    if request.user.rol != 'desarrollador':
        msg = "Solo los desarrolladores pueden registrar avances."
        if is_ajax:
            return _json_error(msg, status=403)
        if is_htmx:
            return _htmx_error(msg, status=403)
        messages.error(request, msg)
        return redirect('inicio')

    if is_ajax or is_htmx:
        proyecto = Proyecto.objects.filter(id=proyecto_id).first()
        if not proyecto:
            msg = "El proyecto no existe."
            return _json_error(msg, status=404) if is_ajax else _htmx_error(msg, status=404)
    else:
        proyecto = get_object_or_404(Proyecto, id=proyecto_id)

    # 1. Verificar que el desarrollador está contratado para este proyecto (SCRUM-459 / AUD-001)
    contratado = Contratacion.objects.filter(proyecto=proyecto, desarrollador=request.user, estado='activa').exists()
    if not contratado:
        msg = "No tienes un contrato activo para este proyecto."
        if is_ajax:
            return _json_error(msg, status=403)
        if is_htmx:
            return _htmx_error(msg, status=403)
        messages.error(request, msg)
        return redirect(reverse('dashboard_desarrollador') + '?section=activos')

    # 2. Verificar el estado del proyecto: 
    # Solo se permiten avances en proyectos 'en_desarrollo' o 'en_revision' (si hay hitos pendientes).
    # IMPORTANTE: No mutar estado en GET. La transición a 'en_desarrollo' se efectúa atómicamente en POST.
    hitos_pendientes_count = Entregable.objects.filter(proyecto=proyecto, estado='pendiente').count()
    if proyecto.estado not in ('en_desarrollo', 'en_revision') or (proyecto.estado == 'en_revision' and hitos_pendientes_count == 0):
        msg = f"Ya no puedes subir más avances para el proyecto '{proyecto.titulo}', pues ya no se encuentra en estado de desarrollo."
        if is_ajax:
            return _json_error(msg, status=400)
        if is_htmx:
            return _htmx_error(msg, status=400)
        messages.warning(request, msg)
        return redirect(reverse('dashboard_desarrollador') + '?section=activos')

    # 3. SCRUM-205 / SCRUM-309: Verificar si hay hitos pendientes disponibles para el desarrollador
    hitos_pendientes = hitos_pendientes_para_desarrollador(proyecto, request.user)

    if not hitos_pendientes.exists():
        total_hitos = Entregable.objects.filter(proyecto=proyecto).count()
        if total_hitos == 0:
            msg = f"El proyecto '{proyecto.titulo}' aún no tiene hitos definidos por la empresa."
            if is_ajax:
                return _json_error(msg, status=400)
            if is_htmx:
                return _htmx_error(msg, status=400)
            messages.warning(request, msg)
        else:
            msg = f"Todos los hitos del proyecto '{proyecto.titulo}' ya han sido entregados o están en revisión."
            if is_ajax:
                return _json_error(msg, status=400)
            if is_htmx:
                return _htmx_error(msg, status=400)
            messages.info(request, msg)
        return redirect(reverse('dashboard_desarrollador') + '?section=activos')

    url_registrar = reverse('registrar_avance', args=[proyecto.id])

    if request.method == 'GET' and is_ajax:
        return JsonResponse({
            'ok': True,
            'proyecto': {
                'id': proyecto.id,
                'titulo': proyecto.titulo,
            },
            'hitos_pendientes': [
                {'id': h.id, 'titulo': h.titulo, 'descripcion': h.descripcion or ''}
                for h in hitos_pendientes
            ],
            'url_registrar': url_registrar,
        })

    form_data = {
        'entregable_id': '',
        'descripcion': '',
        'archivo_url': '',
    }

    if request.method == 'GET' and is_htmx:
        return render(request, 'avances/partials/_modal_registrar_avance.html', {
            'proyecto': proyecto,
            'hitos_pendientes': hitos_pendientes,
            'form_data': form_data,
            'url_registrar': url_registrar,
            'error': None,
        })

    def _responder_error(msg_error):
        if is_ajax:
            return JsonResponse({'status': 'error', 'error': msg_error}, status=400)
        if is_htmx:
            return render(request, 'avances/partials/_modal_registrar_avance.html', {
                'proyecto': proyecto,
                'hitos_pendientes': hitos_pendientes,
                'form_data': form_data,
                'url_registrar': url_registrar,
                'error': msg_error,
            }, status=200)
        messages.error(request, msg_error)
        return render(request, 'avances/registrar.html', {
            'proyecto': proyecto,
            'hitos_pendientes': hitos_pendientes,
            'form_data': form_data,
        })

    if request.method == 'POST':
        try:
            descripcion = (request.POST.get('descripcion') or '').strip()
            archivo_url = (request.POST.get('archivo_url') or '').strip()
            archivo_adjunto = request.FILES.get('archivo_adjunto')
            entregable_id = (request.POST.get('entregable_id') or '').strip()
            r2_file_key = (request.POST.get('r2_file_key') or '').strip()

            if r2_file_key:
                if not _clave_r2_evidencia_valida(r2_file_key, request.user):
                    return _responder_error("La clave del archivo subido a almacenamiento no es válida.")
                # El archivo ya vive en R2: se ignora el binario multipart para no duplicarlo.
                archivo_adjunto = None

            form_data = {
                'entregable_id': entregable_id,
                'descripcion': descripcion,
                'archivo_url': archivo_url,
            }

            if not entregable_id:
                return _responder_error("Debes seleccionar un hito para registrar el avance.")

            if not descripcion:
                return _responder_error("Debes ingresar una descripción detallada del progreso realizado.")
            
            if archivo_url:
                url_val = URLValidator(schemes=['http', 'https'])
                try:
                    url_val(archivo_url)
                except ValidationError:
                    return _responder_error("La URL de evidencia debe ser una dirección web válida (iniciando con http:// o https://).")

            if archivo_adjunto:
                error_adjunto = _validar_archivo_adjunto(archivo_adjunto)
                if error_adjunto:
                    return _responder_error(error_adjunto)

            entregable = get_object_or_404(Entregable, id=entregable_id, proyecto=proyecto)

            if entregable.estado != 'pendiente':
                return _responder_error(f"El hito '{entregable.titulo}' ya no se encuentra pendiente y no admite nuevos avances.")

            # SCRUM-309 (HU-E13): guardas de asignación individual y de equipo
            if entregable.desarrollador_id and entregable.desarrollador_id != request.user.id:
                return _responder_error(
                    f"El hito '{entregable.titulo}' está asignado a otro desarrollador y no puedes registrar avances sobre él."
                )

            if entregable.equipo_id and not entregable.equipo.miembros.filter(id=request.user.id).exists():
                return _responder_error(
                    f"No eres miembro del equipo '{entregable.equipo.nombre}' asignado al hito '{entregable.titulo}', por lo que no puedes registrar avances sobre él."
                )

            _, paso_a_revision_final = registrar_avance_proyecto(
                proyecto_id=proyecto_id,
                desarrollador=request.user,
                entregable=entregable,
                descripcion=descripcion,
                archivo_url=archivo_url or None,
                archivo_adjunto=archivo_adjunto,
                archivo_r2_key=r2_file_key,
            )
            if paso_a_revision_final:
                messages.info(
                    request,
                    "¡Felicidades! Has enviado el último hito. El proyecto ha pasado a Revisión Final.",
                )
                if not entregable:
                    raise Http404("El hito no existe en este proyecto.")

            redirect_target = reverse('dashboard_desarrollador') + '?section=activos'
            msg_exito = '¡Hito completado y avance registrado exitosamente!'
            if is_htmx:
                response = HttpResponse('')
                response['HX-Trigger'] = htmx_toast_header(
                    msg_exito, tipo='success',
                    extra_triggers={
                        'jobdevs:avance-registrado': {'proyecto_id': proyecto.id},
                    },
                )
                return response
            messages.success(request, msg_exito)
            if is_ajax:
                return JsonResponse({
                    'status': 'ok',
                    'mensaje': msg_exito,
                    'redirect_url': redirect_target,
                })
            return redirect(redirect_target)
        except ValidationError as exc:
            detalle = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
            return _responder_error(f"Error al registrar avance: {detalle}")
        except Exception:
            logger.exception("Error inesperado al registrar avance en proyecto %s", proyecto_id)
            return _responder_error("Ocurrió un error interno al registrar el avance.")

    return render(request, 'avances/registrar.html', {
        'proyecto': proyecto,
        'hitos_pendientes': hitos_pendientes,
        'form_data': form_data,
    })

def _responder_revisar_htmx(
    request, avance, mensaje, tipo='success', error=False, proyecto_recien_finalizado=False
):
    hx_target = (request.headers.get('HX-Target') or '').strip().lstrip('#')
    es_inline = hx_target.startswith('avance-inline-')
    triggers = {
        'jobdevs:toast': {'tipo': tipo, 'mensaje': mensaje},
    }

    if es_inline:
        if error:
            response = HttpResponse('', status=200)
            response['HX-Reswap'] = 'none'
            response['HX-Trigger'] = json.dumps(triggers)
            return response

        es_aceptado = avance.estado == 'aceptado'
        estado_label = 'Aceptado' if es_aceptado else 'Ajustes solicitados'
        borde_color = '#00c853' if es_aceptado else '#e11d48'
        badge_bg = '#e6faf0' if es_aceptado else '#ffe4e6'
        badge_color = '#007c34' if es_aceptado else '#be123c'
        icono = 'check-circle-2' if es_aceptado else 'x-circle'
        titulo_hito = escape(avance.entregable.titulo if avance.entregable else 'Avance General')
        proyecto_titulo = escape(avance.proyecto.titulo)
        comentario_html = ''
        if avance.comentario_revision:
            comentario_html = (
                f'<p style="font-size:12.5px; color:var(--corp-slate-600); margin:6px 0 0 0; font-style:italic;">'
                f'&ldquo;{escape(avance.comentario_revision)}&rdquo;</p>'
            )
        html = (
            f'<div id="{escape(hx_target)}" class="deliverable-alert-corp" '
            f'style="border-left:4px solid {borde_color}; padding:14px 16px;">'
            f'<div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">'
            f'<div style="font-size:13.5px; font-weight:700; color:var(--corp-slate-900); display:flex; align-items:center; gap:6px;">'
            f'<i data-lucide="{icono}" style="width:16px; height:16px; color:{borde_color};"></i>'
            f'<span>{proyecto_titulo} &middot; {titulo_hito}</span>'
            f'</div>'
            f'<span class="badge" style="background:{badge_bg}; color:{badge_color}; font-weight:700; font-size:11px; padding:3px 9px; border-radius:10px;">'
            f'{escape(estado_label)}</span>'
            f'</div>'
            f'{comentario_html}'
            f'</div>'
        )
        response = HttpResponse(html, status=200)
    else:
        avances = (
            Avance.objects.filter(proyecto=avance.proyecto)
            .select_related('desarrollador__perfil_desarrollador', 'entregable')
            .order_by('-fecha_hora')
        )
        response = render(request, 'avances/partials/_lista_avances_revision.html', {
            'proyecto': avance.proyecto,
            'avances': avances,
        })

    response['HX-Trigger'] = json.dumps(triggers)
    if proyecto_recien_finalizado:
        response['HX-Redirect'] = (
            f"{reverse('dashboard_empresa')}?section=historial&calificar_proyecto={avance.proyecto.id}#historial"
        )
    return response


@login_required
@require_POST
def revisar_avance(request, avance_id):
    es_htmx = _es_htmx(request)

    if request.user.rol != 'empresa':
        msg = "Solo las empresas pueden revisar avances."
        if es_htmx:
            response = _htmx_error(msg, status=403)
            response['HX-Trigger'] = htmx_toast_header(msg, tipo='error')
            return response
        messages.error(request, msg)
        return redirect('inicio')

    avance = get_object_or_404(Avance, id=avance_id, proyecto__empresa=request.user)

    # SCRUM-220: bloquear la revisión si el proyecto ya no está activo
    if avance.proyecto.estado not in ESTADOS_PROYECTO_REVISABLES:
        msg = f"No se pueden revisar avances en un proyecto con estado '{avance.proyecto.get_estado_display()}'."
        if es_htmx:
            return _responder_revisar_htmx(request, avance, msg, tipo='error', error=True)
        messages.error(request, msg)
        return redirect('ver_avances', proyecto_id=avance.proyecto.id)

    if avance.estado != 'pendiente':
        msg = f"Este avance ya fue {avance.get_estado_display().lower()} y no puede volver a revisarse."
        if es_htmx:
            return _responder_revisar_htmx(request, avance, msg, tipo='error', error=True)
        messages.error(request, msg)
        return redirect('ver_avances', proyecto_id=avance.proyecto.id)

    accion = request.POST.get('accion')
    comentario = request.POST.get('comentario', '')

    if accion not in ['aceptar', 'rechazar']:
        msg = "Acción de revisión no válida."
        if es_htmx:
            return _responder_revisar_htmx(request, avance, msg, tipo='error', error=True)
        messages.error(request, msg)
        return redirect('ver_avances', proyecto_id=avance.proyecto.id)

    if accion == 'rechazar' and not comentario.strip():
        msg = "Debes escribir un comentario explicando por qué rechazas el avance."
        if es_htmx:
            return _responder_revisar_htmx(request, avance, msg, tipo='error', error=True)
        messages.error(request, msg)
        return redirect('ver_avances', proyecto_id=avance.proyecto.id)

    try:
        avance, proyecto_recien_finalizado = revisar_avance_empresa(
            avance_id=avance_id,
            empresa=request.user,
            accion=accion,
            comentario=comentario,
        )

        if accion == 'aceptar':
            msg_toast = f"Hito '{avance.entregable.titulo}' aceptado."
            tipo_toast = 'success'
            if not es_htmx:
                messages.success(request, msg_toast)
        else:
            msg_toast = f"Avance en '{avance.entregable.titulo}' rechazado. Se ha notificado al desarrollador."
            tipo_toast = 'warning'
            if not es_htmx:
                messages.warning(request, f"Hito '{avance.entregable.titulo}' rechazado.")
                messages.warning(request, "Avance rechazado. Se ha notificado al desarrollador y el proyecto ha vuelto a 'En Desarrollo'.")

        if es_htmx:
            return _responder_revisar_htmx(
                request,
                avance,
                msg_toast,
                tipo=tipo_toast,
                proyecto_recien_finalizado=proyecto_recien_finalizado,
            )

        if proyecto_recien_finalizado:
            return redirect(f"{reverse('dashboard_empresa')}?section=historial&calificar_proyecto={avance.proyecto.id}#historial")

        next_url = request.POST.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return HttpResponseRedirect(next_url)
        return redirect('ver_avances', proyecto_id=avance.proyecto.id)
    except ValidationError as exc:
        msg = ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
        if es_htmx:
            return _responder_revisar_htmx(request, avance, msg, tipo='error', error=True)
        messages.error(request, msg)
        return redirect('ver_avances', proyecto_id=avance.proyecto.id)
    except Exception:
        logger.exception("Error inesperado al revisar avance %s", avance.id)
        msg = "Ocurrió un error interno al revisar el avance."
        if es_htmx:
            return _responder_revisar_htmx(request, avance, msg, tipo='error', error=True)
        messages.error(request, msg)
        return redirect('ver_avances', proyecto_id=avance.proyecto.id)

@login_required
def ver_avances(request, proyecto_id):
    es_ajax = _es_ajax(request)
    es_htmx = _es_htmx(request)

    if es_ajax or es_htmx:
        proyecto = Proyecto.objects.filter(id=proyecto_id).first()
        if not proyecto:
            msg = "El proyecto no existe."
            return _json_error(msg, status=404) if es_ajax else _htmx_error(msg, status=404)
    else:
        proyecto = get_object_or_404(Proyecto, id=proyecto_id)

    # Verificar si el usuario tiene relación con el proyecto (Desarrollador, Empresa, Admin)
    es_admin = request.user.rol == 'administrador'
    es_empresa_duena = (request.user.rol == 'empresa' and proyecto.empresa == request.user)
    es_desarrollador_relacionado = Contratacion.objects.filter(
        proyecto=proyecto, 
        desarrollador=request.user
    ).exists()

    if not (es_admin or es_empresa_duena or es_desarrollador_relacionado):
        msg = "No tienes permisos para ver los avances de este proyecto."
        if es_ajax:
            return _json_error(msg, status=403)
        if es_htmx:
            return _htmx_error(msg, status=403)
        messages.error(request, msg)
        if request.user.rol == 'desarrollador':
            return redirect('dashboard_desarrollador')
        elif request.user.rol == 'empresa':
            return redirect('dashboard_empresa')
        return redirect('inicio')
        
    # Consulta de avances optimizada con select_related
    avances = Avance.objects.filter(proyecto=proyecto).select_related('desarrollador__perfil_desarrollador', 'entregable').order_by('-fecha_hora')
    
    # Obtener el progreso total desde ORM
    progreso = Entregable.objects.filter(proyecto=proyecto).aggregate(
        hitos_completados=Count('id', filter=Q(estado='completado')),
        hitos_totales=Count('id'),
    )
    hitos_completados = progreso['hitos_completados'] or 0
    hitos_totales = progreso['hitos_totales'] or 0

    if es_ajax or es_htmx:
        avances_data = []
        for a in avances:
            avances_data.append({
                'id': a.id,
                'entregable_id': a.entregable_id,
                'entregable_titulo': a.entregable.titulo if a.entregable else 'Avance general',
                'desarrollador': a.desarrollador.nombre or a.desarrollador.username,
                'descripcion': a.descripcion,
                'archivo_url': a.evidencia_url,
                'archivo_adjunto_url': reverse('descargar_archivo_avance', args=[a.id]) if a.archivo_adjunto else '',
                'archivo_adjunto_nombre': os.path.basename(a.archivo_adjunto.name) if a.archivo_adjunto else '',
                'fecha': a.fecha_hora.strftime('%d/%m/%Y %H:%M'),
                'estado': a.estado,
                'estado_label': a.get_estado_display(),
                'observaciones': getattr(a, 'comentario_revision', None) or '',
            })

        hitos_qs = proyecto.entregables.all().order_by('fecha_creacion')
        progreso_pct = round((hitos_completados / hitos_totales) * 100) if hitos_totales else 0
        puede_registrar = (request.user.rol == 'desarrollador' and proyecto.estado == 'en_desarrollo')
        registrar_url = reverse('registrar_avance', args=[proyecto.id])
        empresa_nombre = proyecto.empresa.nombre or proyecto.empresa.username

        if es_htmx:
            return render(request, 'avances/partials/_modal_ver_avances.html', {
                'proyecto': proyecto,
                'empresa_nombre': empresa_nombre,
                'estado_label': proyecto.get_estado_display(),
                'progreso_pct': progreso_pct,
                'hitos_completados': hitos_completados,
                'hitos_totales': hitos_totales,
                'hitos': hitos_qs,
                'avances_items': avances_data,
                'puede_registrar': puede_registrar,
                'registrar_url': registrar_url,
            })

        hitos_data = [
            {
                'id': h.id,
                'titulo': h.titulo,
                'descripcion': h.descripcion or '',
                'estado': h.estado,
                'estado_label': h.get_estado_display(),
            }
            for h in hitos_qs
        ]

        return JsonResponse({
            'ok': True,
            'proyecto': {
                'id': proyecto.id,
                'titulo': proyecto.titulo,
                'estado': proyecto.estado,
                'estado_label': proyecto.get_estado_display(),
                'progreso': progreso_pct,
                'hitos_completados': hitos_completados,
                'hitos_totales': hitos_totales,
                'empresa': empresa_nombre,
            },
            'hitos': hitos_data,
            'avances': avances_data,
            'puede_registrar': puede_registrar,
            'registrar_url': registrar_url,
        })

    # Datos del sub-tab "Hitos del Proyecto" para alternar sin recargar la página (solo empresa)
    hitos = []
    equipos = []
    tiene_multiples_contratos = False
    desarrolladores_activos = []

    if request.user.rol == 'empresa' and proyecto.empresa_id == request.user.id:
        hitos = Entregable.objects.filter(proyecto=proyecto).select_related('desarrollador', 'equipo').order_by('fecha_creacion')
        equipos = proyecto.equipos.all()
        contratos_activos = Contratacion.objects.filter(proyecto=proyecto, estado='activa')
        tiene_multiples_contratos = contratos_activos.count() >= 2
        desarrolladores_activos = contratos_activos.select_related('desarrollador')

    return render(request, 'avances/ver_lista.html', {
        'proyecto': proyecto, 
        'avances': avances,
        'hitos': hitos,
        'equipos': equipos,
        'tiene_multiples_contratos': tiene_multiples_contratos,
        'desarrolladores_activos': desarrolladores_activos,
        'hitos_completados': hitos_completados,
        'hitos_totales': hitos_totales
    })


@login_required
def descargar_archivo_avance(request, avance_id):
    """Sirve el archivo adjunto privado de un avance solo a participantes autorizados (H-01)."""
    avance = get_object_or_404(
        Avance.objects.select_related('proyecto'),
        pk=avance_id,
    )
    user = request.user
    proyecto = avance.proyecto
    es_admin = user.rol == 'administrador'
    es_empresa_duena = user.rol == 'empresa' and proyecto.empresa_id == user.id
    es_dev_autorizado = (
        user.rol == 'desarrollador'
        and Contratacion.objects.filter(
            proyecto=proyecto,
            desarrollador=user,
            estado__in=('activa', 'finalizada', 'en_disputa'),
        ).exists()
    )
    if not (es_admin or es_empresa_duena or es_dev_autorizado):
        raise PermissionDenied('No tienes permisos para descargar esta evidencia.')
    if not avance.archivo_adjunto:
        raise Http404('El avance no tiene archivo adjunto.')
    try:
        archivo = avance.archivo_adjunto.open('rb')
    except FileNotFoundError as exc:
        raise Http404('El archivo adjunto no está disponible.') from exc
    nombre = os.path.basename(avance.archivo_adjunto.name)
    response = FileResponse(archivo, as_attachment=True, filename=nombre)
    response['Cache-Control'] = 'private, no-store, no-cache, must-revalidate'
    response['Pragma'] = 'no-cache'
    response['X-Content-Type-Options'] = 'nosniff'
    return response
