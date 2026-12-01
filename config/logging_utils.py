"""Structured JSON logging and optional Datadog trace correlation filter."""

import json
import logging
import os
from datetime import UTC, datetime


def _get_ddtrace_context():
    """Return Datadog trace correlation fields when ddtrace is installed and active."""
    try:
        from ddtrace import tracer

        ctx = tracer.get_log_correlation_context()
        return {
            'trace_id': str(ctx.get('trace_id', '0') or '0'),
            'span_id': str(ctx.get('span_id', '0') or '0'),
            'service': ctx.get('service') or os.environ.get('DD_SERVICE', 'jobdevs'),
            'env': ctx.get('env') or os.environ.get('DD_ENV', 'development'),
            'version': ctx.get('version') or os.environ.get('DD_VERSION', '1.0.0'),
        }
    except Exception:
        return {
            'trace_id': '0',
            'span_id': '0',
            'service': os.environ.get('DD_SERVICE', 'jobdevs'),
            'env': os.environ.get('DD_ENV', 'development'),
            'version': os.environ.get('DD_VERSION', '1.0.0'),
        }


class DatadogTraceFilter(logging.Filter):
    """Attach Datadog trace correlation attributes to every log record."""

    def filter(self, record):
        ctx = _get_ddtrace_context()
        record.dd_trace_id = ctx['trace_id']
        record.dd_span_id = ctx['span_id']
        record.dd_service = ctx['service']
        record.dd_env = ctx['env']
        record.dd_version = ctx['version']
        return True


class JsonLogFormatter(logging.Formatter):
    """Single-line JSON log formatter compatible with Datadog Log Management."""

    def format(self, record):
        payload = {
            'timestamp': datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            'level': record.levelname,
            'logger': record.name,
            'module': record.module,
            'message': record.getMessage(),
            'dd.trace_id': getattr(record, 'dd_trace_id', '0'),
            'dd.span_id': getattr(record, 'dd_span_id', '0'),
            'dd.service': getattr(record, 'dd_service', os.environ.get('DD_SERVICE', 'jobdevs')),
            'dd.env': getattr(record, 'dd_env', os.environ.get('DD_ENV', 'development')),
            'dd.version': getattr(record, 'dd_version', os.environ.get('DD_VERSION', '1.0.0')),
        }
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)
