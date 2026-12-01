"""Admin views for managing the official SENA whitelist and individual exceptions."""

import re
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from logs.services import registrar_auditoria

from ..decorators import requiere_rol
from ..models import ExcepcionFichaSena, FichaSena, PerfilDesarrollador
from ..services_sena import normalizar_numero_ficha
from .admin_sections import (
    _contexto_sec_verificaciones,
    _es_htmx_request,
    _htmx_admin_section_response,
)


@login_required
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_crear_ficha_sena(request):
    """Crea una nueva ficha en la lista blanca oficial del SENA (solo administrador)."""

    destino = redirect(reverse('dashboard_admin') + '?section=fichasSenaSection')
    es_htmx = _es_htmx_request(request)
    numero_ficha = re.sub(r'[\s\-]+', '', request.POST.get('numero_ficha', '').strip())
    programa = request.POST.get('programa_formacion', '').strip()
    regional = request.POST.get('regional', '').strip() or None
    centro = request.POST.get('centro_formacion', '').strip() or None

    if not numero_ficha or not programa:
        msg = 'El número de ficha y el programa de formación son obligatorios.'
        if es_htmx:
            return _htmx_admin_section_response(
                request,
                'administrador/partials/_sec_verificaciones.html',
                _contexto_sec_verificaciones(active_section='fichasSenaSection'),
                'error',
                msg,
            )
        messages.error(request, msg)
        return destino

    if FichaSena.objects.filter(numero_ficha=numero_ficha).exists():
        msg = f'La ficha {numero_ficha} ya existe en la lista blanca oficial.'
        if es_htmx:
            return _htmx_admin_section_response(
                request,
                'administrador/partials/_sec_verificaciones.html',
                _contexto_sec_verificaciones(active_section='fichasSenaSection'),
                'error',
                msg,
            )
        messages.error(request, msg)
        return destino

    with transaction.atomic():
        ficha = FichaSena.objects.create(
            numero_ficha=numero_ficha,
            programa_formacion=programa,
            regional=regional,
            centro_formacion=centro,
            activa=True,
            creada_por=request.user,
        )
        registrar_auditoria(
            usuario=request.user,
            accion=f'Creó ficha SENA {numero_ficha} ({programa})',
            tabla_afectada='fichas_sena',
            registro_id=ficha.id,
        )
    msg = f'Ficha {numero_ficha} registrada exitosamente en la lista blanca.'
    if es_htmx:
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_verificaciones.html',
            _contexto_sec_verificaciones(active_section='fichasSenaSection'),
            'success',
            msg,
        )
    messages.success(request, msg)
    return destino


@login_required
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_toggle_ficha_sena(request, ficha_id):
    """Activa o desactiva una ficha SENA en la lista blanca (solo administrador)."""

    destino = redirect(reverse('dashboard_admin') + '?section=fichasSenaSection')
    with transaction.atomic():
        ficha = get_object_or_404(FichaSena.objects.select_for_update(), id=ficha_id)
        ficha.activa = not ficha.activa
        ficha.save()

        accion_str = 'Activó' if ficha.activa else 'Desactivó'
        registrar_auditoria(
            usuario=request.user,
            accion=f'{accion_str} ficha SENA {ficha.numero_ficha}',
            tabla_afectada='fichas_sena',
            registro_id=ficha.id,
        )
    estado_str = 'activada' if ficha.activa else 'desactivada'
    msg = f'Ficha {ficha.numero_ficha} {estado_str} correctamente.'
    if _es_htmx_request(request):
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_verificaciones.html',
            _contexto_sec_verificaciones(active_section='fichasSenaSection'),
            'success',
            msg,
        )
    messages.success(request, msg)
    return destino


@login_required
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_crear_excepcion_ficha_sena(request):
    """SCRUM-225 (RF 9.1.2): autoriza una excepción individual a la lista blanca SENA."""

    destino = redirect(reverse('dashboard_admin') + '?section=fichasSenaSection')
    es_htmx = _es_htmx_request(request)
    desarrollador_id = request.POST.get('desarrollador_id')
    numero_ficha = normalizar_numero_ficha(request.POST.get('numero_ficha', ''))
    justificacion = request.POST.get('justificacion', '').strip()
    dias_vigencia_raw = request.POST.get('dias_vigencia', '').strip()

    def _error_resp(msg):
        if es_htmx:
            return _htmx_admin_section_response(
                request,
                'administrador/partials/_sec_verificaciones.html',
                _contexto_sec_verificaciones(active_section='fichasSenaSection'),
                'error',
                msg,
            )
        messages.error(request, msg)
        return destino

    if not desarrollador_id or not numero_ficha or not justificacion:
        return _error_resp(
            'El desarrollador, el número de ficha y la justificación son obligatorios.'
        )

    try:
        perfil = PerfilDesarrollador.objects.select_related('usuario').get(id=desarrollador_id)
    except (PerfilDesarrollador.DoesNotExist, ValueError, TypeError):
        return _error_resp('El desarrollador indicado no existe.')

    if not dias_vigencia_raw:
        return _error_resp('Los días de vigencia son obligatorios para una excepción temporal.')
    try:
        dias = int(dias_vigencia_raw)
    except (TypeError, ValueError):
        return _error_resp('Los días de vigencia deben ser un número entero.')
    if dias <= 0:
        return _error_resp('Los días de vigencia deben ser mayores que cero.')
    try:
        fecha_expiracion = timezone.now() + timedelta(days=dias)
    except OverflowError:
        return _error_resp('Los días de vigencia exceden el rango de fechas permitido.')

    with transaction.atomic():
        excepcion = ExcepcionFichaSena.objects.create(
            desarrollador=perfil,
            numero_ficha=numero_ficha,
            justificacion=justificacion,
            autorizado_por=request.user,
            fecha_expiracion=fecha_expiracion,
            activa=True,
        )
        registrar_auditoria(
            usuario=request.user,
            accion=(
                f'Creó excepción SENA para {perfil.usuario.username} '
                f'(Ficha {numero_ficha})'
            ),
            tabla_afectada='excepciones_ficha_sena',
            registro_id=excepcion.id,
        )
    msg = f'Excepción autorizada para la ficha {numero_ficha}.'
    if es_htmx:
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_verificaciones.html',
            _contexto_sec_verificaciones(active_section='fichasSenaSection'),
            'success',
            msg,
        )
    messages.success(request, msg)
    return destino


@login_required
@require_POST
@requiere_rol('administrador', raise_exception=True)
def admin_revocar_excepcion_ficha_sena(request, excepcion_id):
    """SCRUM-225 (RF 9.1.2): revoca una excepción individual a la lista blanca SENA."""

    destino = redirect(reverse('dashboard_admin') + '?section=fichasSenaSection')
    with transaction.atomic():
        excepcion = get_object_or_404(
            ExcepcionFichaSena.objects.select_for_update().select_related('desarrollador__usuario'),
            id=excepcion_id,
        )
        from logs.db_maintenance import revocar_excepcion
        revocar_excepcion(excepcion.pk)

        registrar_auditoria(
            usuario=request.user,
            accion=(
                f'Revocó excepción SENA de {excepcion.desarrollador.usuario.username} '
                f'(Ficha {excepcion.numero_ficha})'
            ),
            tabla_afectada='excepciones_ficha_sena',
            registro_id=excepcion.id,
        )
    msg = f'Excepción de la ficha {excepcion.numero_ficha} revocada correctamente.'
    if _es_htmx_request(request):
        return _htmx_admin_section_response(
            request,
            'administrador/partials/_sec_verificaciones.html',
            _contexto_sec_verificaciones(active_section='fichasSenaSection'),
            'success',
            msg,
        )
    messages.success(request, msg)
    return destino
