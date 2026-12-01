# Datadog Observability Guide

JobDevs ships with opt-in Datadog observability covering **APM distributed tracing**, **structured JSON log correlation**, **health/readiness probes**, and a **Datadog Agent** Docker Compose profile.

By default (`DD_TRACE_ENABLED=false`), Datadog is completely inactive so local development and CI require no API key or agent container.

## 1. Endpoints

| Endpoint | Purpose | Checks |
| --- | --- | --- |
| `GET /healthz/` | Liveness probe (process up) | None (always `200 {"status": "ok"}`) |
| `GET /readyz/` | Readiness probe (dependencies ready) | PostgreSQL (`SELECT 1`), Cache round-trip (Redis), Celery broker connection. Returns `200` or `503` without leaking internal exception messages. |

The `Dockerfile` `HEALTHCHECK` probes `/healthz/`.

## 2. Environment Variables

Add the following variables to your deployment `.env`:

```env
INSTALL_DATADOG=true
DD_TRACE_ENABLED=true
DD_API_KEY=<your-datadog-api-key>
DD_SITE=datadoghq.com
DD_ENV=production
DD_VERSION=1.0.0
DD_SERVICE=jobdevs-web
DD_SERVICE_CELERY=jobdevs-celery
DD_AGENT_HOST=datadog-agent
DD_TRACE_AGENT_PORT=8126
DD_LOGS_INJECTION=true
LOG_FORMAT=json
```

## 3. Running with Docker Compose

Build the image with `ddtrace` included and start the stack with the `datadog` profile:

```bash
INSTALL_DATADOG=true docker compose build web celery_worker
docker compose --profile datadog up -d
```

- `web` (Gunicorn + Uvicorn ASGI) and `celery_worker` automatically wrap execution with `ddtrace-run` in `docker/entrypoint.sh` and initialize `ddtrace.patch(django=True, psycopg=True, redis=True, celery=True, httpx=True, logging=True)` via `config/observability.py`.
- `datadog-agent` (`gcr.io/datadoghq/agent:7`) collects APM traces on port `8126`, DogStatsD metrics on `8125/udp`, and container JSON logs from Docker.
- `config/logging_utils.py` injects `dd.trace_id`, `dd.span_id`, `dd.service`, `dd.env`, and `dd.version` into every JSON log line so logs correlate directly with APM traces in Datadog.
