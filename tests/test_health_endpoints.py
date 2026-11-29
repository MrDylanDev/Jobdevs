"""Tests for /healthz/ liveness and /readyz/ readiness endpoints."""

from unittest import mock

import pytest


@pytest.mark.django_db
class TestHealthEndpoints:
    def test_healthz_returns_200_ok(self, client):
        resp = client.get('/healthz/')
        assert resp.status_code == 200
        assert resp.json() == {'status': 'ok'}
        assert 'no-cache' in resp.headers.get('Cache-Control', '').lower()

    def test_readyz_returns_200_when_all_dependencies_healthy(self, client):
        resp = client.get('/readyz/')
        assert resp.status_code == 200
        data = resp.json()
        assert data['status'] == 'ok'
        assert data['checks'] == {'database': 'ok', 'cache': 'ok', 'broker': 'ok'}

    def test_readyz_returns_503_when_cache_fails_without_leaking_exception(self, client):
        with mock.patch('config.health._check_cache', side_effect=RuntimeError('redis secret host')):
            resp = client.get('/readyz/')
        assert resp.status_code == 503
        data = resp.json()
        assert data['status'] == 'unavailable'
        assert data['checks']['cache'] == 'error'
        assert data['checks']['database'] == 'ok'
        assert 'redis secret host' not in resp.content.decode('utf-8')

    def test_readyz_returns_503_when_broker_fails(self, client):
        with mock.patch('config.health._check_broker', side_effect=OSError('connection refused')):
            resp = client.get('/readyz/')
        assert resp.status_code == 503
        data = resp.json()
        assert data['status'] == 'unavailable'
        assert data['checks']['broker'] == 'error'
