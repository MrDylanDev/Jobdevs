"""Unit tests for Datadog JSON logging, trace correlation filter, and opt-in ddtrace bootstrap."""

import importlib
import json
import logging
import sys
import types

from config import observability
from config.logging_utils import DatadogTraceFilter, JsonLogFormatter


class TestDatadogLogging:
    def test_json_formatter_emits_structured_payload_with_default_trace_fields(self):
        filt = DatadogTraceFilter()
        fmt = JsonLogFormatter()
        record = logging.LogRecord(
            name='usuarios.test',
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg='Login exitoso para %s',
            args=('ana',),
            exc_info=None,
        )
        assert filt.filter(record) is True
        data = json.loads(fmt.format(record))

        assert data['level'] == 'INFO'
        assert data['logger'] == 'usuarios.test'
        assert data['message'] == 'Login exitoso para ana'
        assert data['dd.trace_id'] == '0'
        assert data['dd.span_id'] == '0'
        assert 'timestamp' in data
        assert 'dd.service' in data

    def test_trace_filter_reads_active_ddtrace_context(self, monkeypatch):
        fake_tracer = types.SimpleNamespace(
            get_log_correlation_context=lambda: {
                'trace_id': '123456789',
                'span_id': '987654321',
                'service': 'jobdevs-web',
                'env': 'staging',
                'version': '2.0.0',
            }
        )
        fake_ddtrace = types.SimpleNamespace(tracer=fake_tracer)
        monkeypatch.setitem(sys.modules, 'ddtrace', fake_ddtrace)

        filt = DatadogTraceFilter()
        fmt = JsonLogFormatter()
        record = logging.LogRecord(
            name='proyectos.services',
            level=logging.WARNING,
            pathname=__file__,
            lineno=20,
            msg='Evento trazado',
            args=(),
            exc_info=None,
        )
        filt.filter(record)
        data = json.loads(fmt.format(record))

        assert data['dd.trace_id'] == '123456789'
        assert data['dd.span_id'] == '987654321'
        assert data['dd.service'] == 'jobdevs-web'
        assert data['dd.env'] == 'staging'
        assert data['dd.version'] == '2.0.0'

    def test_json_formatter_includes_exception_traceback(self):
        fmt = JsonLogFormatter()
        try:
            raise ValueError('fallo simulado')
        except ValueError:
            exc_info = sys.exc_info()

        record = logging.LogRecord(
            name='config.health',
            level=logging.ERROR,
            pathname=__file__,
            lineno=30,
            msg='Error capturado',
            args=(),
            exc_info=exc_info,
        )
        data = json.loads(fmt.format(record))
        assert 'ValueError: fallo simulado' in data['exception']


class TestDatadogBootstrap:
    def test_init_datadog_is_noop_when_disabled(self, monkeypatch):
        monkeypatch.setattr(observability, '_INITIALIZED', False)
        monkeypatch.setenv('DD_TRACE_ENABLED', 'false')
        assert observability.is_datadog_enabled() is False
        assert observability.init_datadog() is False

    def test_init_datadog_patches_integrations_when_enabled(self, monkeypatch):
        called = {}

        def fake_patch(**kwargs):
            called.update(kwargs)

        monkeypatch.setattr(observability, '_INITIALIZED', False)
        monkeypatch.setenv('DD_TRACE_ENABLED', 'true')
        monkeypatch.setitem(sys.modules, 'ddtrace', types.SimpleNamespace(patch=fake_patch))

        assert observability.init_datadog() is True
        assert called == {
            'django': True,
            'psycopg': True,
            'redis': True,
            'celery': True,
            'httpx': True,
            'logging': True,
        }
        # Idempotent on second call
        assert observability.init_datadog() is True

    def test_settings_switches_to_json_log_format_when_dd_trace_enabled(self, monkeypatch):
        monkeypatch.setenv('DD_TRACE_ENABLED', 'true')
        monkeypatch.delenv('LOG_FORMAT', raising=False)
        import config.settings

        try:
            importlib.reload(config.settings)
            assert config.settings.DD_TRACE_ENABLED is True
            assert config.settings.LOG_FORMAT == 'json'
            assert config.settings.LOGGING['handlers']['console']['formatter'] == 'json'
        finally:
            monkeypatch.setenv('DD_TRACE_ENABLED', 'false')
            importlib.reload(config.settings)
