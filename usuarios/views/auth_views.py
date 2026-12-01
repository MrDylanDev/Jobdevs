import hashlib
import logging
import secrets
from datetime import timedelta
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from config.http import es_htmx as es_htmx_request
from config.http import espera_json

logger = logging.getLogger(__name__)

from django.core.cache import cache

from ..decorators import api_ratelimit
from ..models import Usuario
from ..services_auth import limpiar_intentos_login, registrar_intento_fallido_login
from ..utils import invalidar_sesiones_activas_usuario

RECUPERACION_COOLDOWN_SECONDS = 120

@api_ratelimit(max_requests=20, window_seconds=60, methods=('POST',))
def login_view(request):
    if request.method == 'POST':
        identificador = (request.POST.get('email') or request.POST.get('username') or '').strip()
        password = request.POST.get('password')
        
        # 1. Autenticación normal primero (previene timing side-channels y enumeración)
        # authenticate() corre hashing para usuarios existentes y un dummy hasher
        # para usuarios inexistentes, igualando el tiempo de respuesta.
        user = authenticate(request=request, username=identificador, password=password)

        if user is not None:
            # Si el usuario proveyó credenciales válidas pero su cuenta está suspendida o inactiva
            if user.estado in ['suspendido', 'inactivo'] or not user.is_active:
                messages.error(
                    request,
                    "Tu cuenta ha sido suspendida o está inactiva. Por favor, comunícate con el administrador para más información."
                )
                return redirect('inicio')

            # Login exitoso: Resetear intentos fallidos si tenía alguno
            limpiar_intentos_login(user)

            login(request, user)
            request.session.cycle_key()

            # Si hay next y es admin, redirigir solo si el host/esquema es seguro y permitido
            next_url = request.POST.get('next', '')
            if next_url and user.rol == 'administrador':
                if url_has_allowed_host_and_scheme(
                    url=next_url,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    return redirect(next_url)

            # Redirección automática según el rol del usuario autenticado
            if user.rol == 'administrador':
                return redirect('dashboard_admin')
            if user.rol == 'empresa':
                return redirect('dashboard_empresa')
            return redirect('dashboard_desarrollador')            
        
        # 2. Credenciales inválidas (usuario no existe o contraseña incorrecta).
        # authenticate() ejecutó exactamente un ciclo criptográfico (hasher real o dummy).
        # Si el usuario existe en DB, incrementamos intentos fallidos y bloqueamos al llegar a 5,
        # pero NUNCA exponemos la existencia de la cuenta ni el conteo en el mensaje de error.
        registrar_intento_fallido_login(identificador)

        messages.error(request, "Correo o contraseña incorrectos.")
        return redirect('inicio')
            
    # Un solo login para todos los roles: el modal de la landing. Si venía un
    # `next` (por ejemplo desde /django-admin/), se conserva para volver ahí.
    inicio_url = reverse('inicio')
    next_url = request.GET.get('next', '')
    if next_url:
        return redirect(f'{inicio_url}?login=1&next={quote(next_url, safe="/")}')
    return redirect(f'{inicio_url}?login=1')


@require_http_methods(["POST"])
def logout_view(request):
    user_id = request.user.id if request.user.is_authenticated else None
    session_key = request.session.session_key if hasattr(request, 'session') else None
    logout(request)
    if user_id is not None:
        from mensajes.consumers import desconectar_websockets_usuario
        desconectar_websockets_usuario(user_id, code=4401, session_key=session_key)
    return redirect('inicio')


@require_http_methods(["GET"])
def api_sesion(request):
    """Comprobación ligera para el cliente del chat: no toca mensajes."""
    if not request.user.is_authenticated:
        return JsonResponse(
            {'ok': False, 'error': 'Sesión expirada.'}, status=401
        )
    return JsonResponse({'ok': True, 'usuario_id': request.user.id})

@api_ratelimit(max_requests=10, window_seconds=60, methods=('POST',))
def recuperar_view(request):
    if request.method == 'POST':
        quiere_json = espera_json(request, allow_format_param=True)
        es_htmx = es_htmx_request(request, allow_format_param=True)

        email = (request.POST.get('email') or '').strip()
        if es_htmx and not email:
            return render(
                request,
                'publico/partials/_recuperar_respuesta.html',
                {
                    'ok': False,
                    'es_error': True,
                    'mensaje': 'Por favor, ingresa un correo electrónico válido.',
                },
            )

        try:
            usuario = Usuario.objects.get(email=email)
            cooldown_key = f'recuperar:cooldown:{usuario.id}'
            en_cooldown = not cache.add(cooldown_key, 1, timeout=RECUPERACION_COOLDOWN_SECONDS)
            if en_cooldown and usuario.token_recuperacion and usuario.token_expiracion and usuario.token_expiracion > timezone.now():
                logger.warning(
                    "Solicitud repetida de recuperación ignorada por cooldown para user_id=%s",
                    usuario.id,
                )
            else:
                token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
                usuario.token_recuperacion = token_hash
                usuario.token_expiracion = timezone.now() + timedelta(hours=1)
                usuario.save(update_fields=['token_recuperacion', 'token_expiracion'])

                enlace = request.build_absolute_uri(reverse('restablecer', args=[token]))

                # Despacho asíncrono con Celery (fallback síncrono si Celery/Redis no está disponible)
                contexto = {
                    'usuario': {
                        'nombre': usuario.nombre,
                        'username': usuario.username,
                        'email': usuario.email,
                        'rol': usuario.rol,
                    },
                    'reset_url': enlace,
                }
                from notificaciones.tasks import despachar_email_transaccional

                despachar_email_transaccional(
                    asunto='Restablecer tu contraseña en JobDevs',
                    template_name='emails/recuperar_password.html',
                    contexto=contexto,
                    destinatarios=[email],
                    fallback_sincrono=True,
                )
        except Usuario.DoesNotExist:
            pass # No revelamos si el email existe o no por seguridad

        mensaje_exito = "Si el correo electrónico existe en nuestra base de datos, recibirás instrucciones para restablecer tu contraseña."
        if quiere_json:
            return JsonResponse({'ok': True, 'mensaje': mensaje_exito})
        if es_htmx:
            return render(
                request,
                'publico/partials/_recuperar_respuesta.html',
                {'ok': True, 'es_error': False, 'mensaje': mensaje_exito},
            )

        messages.success(request, mensaje_exito)
        return redirect(f"{reverse('inicio')}?login=1")
            
    return redirect(f"{reverse('inicio')}?login=1")

def _blindar_respuesta_restablecer(response):
    """Evita fuga de token en Referer o caché de navegador/proxy (M-06)."""
    response['Referrer-Policy'] = 'no-referrer'
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate'
    response['Pragma'] = 'no-cache'
    return response


@api_ratelimit(max_requests=10, window_seconds=300, methods=('POST',))
def restablecer_view(request, token):
    try:
        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
        usuario = Usuario.objects.get(token_recuperacion=token_hash)

        # Verificar expiración
        if not usuario.token_expiracion or usuario.token_expiracion <= timezone.now():
            messages.error(request, "El enlace de recuperación es inválido o ya ha sido utilizado.")
            return _blindar_respuesta_restablecer(redirect(f"{reverse('inicio')}?login=1"))

        if request.method == 'POST':
            password = request.POST.get('password')
            password_confirm = request.POST.get('password_confirm')

            if password != password_confirm:
                messages.error(request, "Las contraseñas no coinciden.")
                return _blindar_respuesta_restablecer(render(request, 'publico/restablecercon.html', {'token': token}))

            if len(password) < 8:
                messages.error(request, "La contraseña debe tener al menos 8 caracteres.")
                return _blindar_respuesta_restablecer(render(request, 'publico/restablecercon.html', {'token': token}))

            # Validar complejidad con los validadores oficiales de Django
            try:
                validate_password(password, user=usuario)
            except ValidationError as e:
                for error in e.messages:
                    messages.error(request, error)
                return _blindar_respuesta_restablecer(render(request, 'publico/restablecercon.html', {'token': token}))

            # Actualizar contraseña e invalidar token
            usuario.set_password(password)
            usuario.token_recuperacion = None
            usuario.token_expiracion = None

            # Solo reactivar si la cuenta estaba bloqueada por exceso de intentos fallidos.
            # Las suspensiones administrativas tienen bloqueado_por_intentos=False y se preservan.
            if getattr(usuario, 'bloqueado_por_intentos', False):
                usuario.bloqueado_por_intentos = False
                usuario.estado = 'activo'
                usuario.is_active = True

            usuario.intentos_fallidos = 0
            usuario.save()

            # Invalidar todas las sesiones activas en otros dispositivos (SCRUM-174)
            invalidar_sesiones_activas_usuario(usuario.id)

            messages.success(request, "Tu contraseña ha sido restablecida exitosamente. Ahora puedes iniciar sesión.")
            return _blindar_respuesta_restablecer(redirect('login'))

        return _blindar_respuesta_restablecer(render(request, 'publico/restablecercon.html', {'token': token}))

    except Usuario.DoesNotExist:
        messages.error(request, "El enlace de recuperación es inválido o ya ha sido utilizado.")
        return _blindar_respuesta_restablecer(redirect('login'))
