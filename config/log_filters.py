"""Filtros de logging para redactar tokens sensibles en rutas y mensajes (M-06)."""

import logging
import re

_RESTABLECER_TOKEN_RE = re.compile(r'(/(?:en/)?restablecer/)([^/\s?&#"\']+)', re.IGNORECASE)


def redactar_tokens_sensibles(valor):
    """Sustituye el segmento token de /restablecer/<token>/ por [REDACTED]."""
    if not isinstance(valor, str):
        return valor
    return _RESTABLECER_TOKEN_RE.sub(r'\1[REDACTED]', valor)


class SensitiveTokenRedactionFilter(logging.Filter):
    """Garantiza que ningún token de recuperación de contraseña aparezca en logs."""

    def filter(self, record):
        if isinstance(record.msg, str):
            record.msg = redactar_tokens_sensibles(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redactar_tokens_sensibles(v) for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redactar_tokens_sensibles(v) for v in record.args
                )
            else:
                record.args = redactar_tokens_sensibles(record.args)
        return True
