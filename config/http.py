"""Shared HTTP content-negotiation and HTMX response helpers."""

import json


def espera_json(request, *, allow_format_param=False, allow_origen_dashboard=False):
    """Return True when the client explicitly expects JSON (Fetch Accept, XHR, or optional flags)."""
    accept = request.headers.get('Accept') or ''
    if 'application/json' in accept:
        return True
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return True
    if allow_format_param and request.GET.get('format') == 'json':
        return True
    if allow_origen_dashboard and request.POST.get('origen') == 'dashboard':
        return True
    return False


def es_htmx(request, *, allow_format_param=False, allow_origen_dashboard=False):
    """Return True for HTMX partial requests that do not explicitly ask for JSON."""
    return request.headers.get('HX-Request') == 'true' and not espera_json(
        request,
        allow_format_param=allow_format_param,
        allow_origen_dashboard=allow_origen_dashboard,
    )


def htmx_toast_header(mensaje, tipo='info', extra_triggers=None):
    """Build a JSON payload for the HX-Trigger header carrying a JobDevs toast event."""
    payload = {'jobdevs:toast': {'tipo': tipo, 'mensaje': mensaje}}
    if extra_triggers:
        payload.update(extra_triggers)
    return json.dumps(payload)
