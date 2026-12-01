name: ${APP}
type: Microsoft.App/containerApps
location: ${LOC}
properties:
  managedEnvironmentId: ${ENV_ID}
  configuration:
    activeRevisionsMode: Single
    ingress:
      external: true
      targetPort: 8000
      transport: auto
      allowInsecure: false
    registries:
      - server: ${ACR_SERVER}
        username: ${ACR_USER}
        passwordSecretRef: acr-password
    secrets:
      - name: acr-password
        value: "${ACR_PASSWORD}"
      - name: django-secret-key
        value: "${DJANGO_SECRET_KEY}"
      - name: db-password
        value: "${PG_PASS}"
      - name: dd-api-key
        value: "${DD_API_KEY}"
  template:
    # Una sola réplica: el planificador de Celery (-B) no debe duplicarse.
    scale:
      minReplicas: 1
      maxReplicas: 1
    containers:
      - name: web
        image: ${IMAGE}
        resources:
          cpu: 0.5
          memory: 1Gi
        env:
          - { name: DJANGO_SETTINGS_MODULE, value: config.settings }
          - { name: DJANGO_DEBUG, value: "False" }
          - { name: DJANGO_SECRET_KEY, secretRef: django-secret-key }
          - { name: DJANGO_ALLOWED_HOSTS, value: "${FQDN}" }
          - { name: DJANGO_CSRF_TRUSTED_ORIGINS, value: "https://${FQDN}" }
          - { name: DJANGO_SECURE_PROXY_SSL_HEADER, value: "True" }
          - { name: DJANGO_SECURE_SSL_REDIRECT, value: "True" }
          - { name: DJANGO_SESSION_COOKIE_SECURE, value: "True" }
          - { name: DJANGO_CSRF_COOKIE_SECURE, value: "True" }
          - { name: DJANGO_SECURE_HSTS_SECONDS, value: "0" }
          - { name: DJANGO_SERVE_MEDIA, value: "True" }
          - { name: DB_ENGINE, value: django.db.backends.postgresql }
          - { name: DB_HOST, value: "${PG_HOST}" }
          - { name: DB_PORT, value: "5432" }
          - { name: DB_NAME, value: "${PG_DB}" }
          - { name: DB_USER, value: "${PG_ADMIN}" }
          - { name: DB_PASSWORD, secretRef: db-password }
          - { name: REDIS_URL, value: "redis://localhost:6379/0" }
          - { name: CELERY_BROKER_URL, value: "redis://localhost:6379/0" }
          - { name: CELERY_RESULT_BACKEND, value: "redis://localhost:6379/0" }
          - { name: LOG_FORMAT, value: json }
          - { name: DD_TRACE_ENABLED, value: "true" }
          - { name: DD_AGENT_HOST, value: localhost }
          - { name: DD_TRACE_AGENT_PORT, value: "8126" }
          - { name: DD_SITE, value: "${DD_SITE}" }
          - { name: DD_ENV, value: demo }
          - { name: DD_SERVICE, value: jobdevs-web }
          - { name: DD_VERSION, value: "${TAG}" }
          - { name: DD_LOGS_INJECTION, value: "true" }
        probes:
          # Las sondas llegan por IP: sin Host válido Django responde 400, y sin
          # X-Forwarded-Proto la redirección a HTTPS no se considera sana.
          - type: Startup
            httpGet:
              path: /healthz/
              port: 8000
              httpHeaders:
                - { name: Host, value: "${FQDN}" }
                - { name: X-Forwarded-Proto, value: https }
            periodSeconds: 5
            failureThreshold: 60
          - type: Liveness
            httpGet:
              path: /healthz/
              port: 8000
              httpHeaders:
                - { name: Host, value: "${FQDN}" }
                - { name: X-Forwarded-Proto, value: https }
            periodSeconds: 20
            failureThreshold: 3
          - type: Readiness
            httpGet:
              path: /readyz/
              port: 8000
              httpHeaders:
                - { name: Host, value: "${FQDN}" }
                - { name: X-Forwarded-Proto, value: https }
            periodSeconds: 15
            failureThreshold: 3
      - name: worker
        image: ${IMAGE}
        # Espera a que la web termine las migraciones antes de arrancar Celery.
        command: ["/bin/sh", "-c"]
        args:
          - "sleep 150; exec /entrypoint.sh celery -A config worker -B -l info --concurrency=2"
        resources:
          cpu: 0.5
          memory: 1Gi
        env:
          - { name: DJANGO_SETTINGS_MODULE, value: config.settings }
          - { name: DJANGO_DEBUG, value: "False" }
          - { name: DJANGO_SECRET_KEY, secretRef: django-secret-key }
          - { name: DJANGO_ALLOWED_HOSTS, value: "${FQDN}" }
          - { name: DB_ENGINE, value: django.db.backends.postgresql }
          - { name: DB_HOST, value: "${PG_HOST}" }
          - { name: DB_PORT, value: "5432" }
          - { name: DB_NAME, value: "${PG_DB}" }
          - { name: DB_USER, value: "${PG_ADMIN}" }
          - { name: DB_PASSWORD, secretRef: db-password }
          - { name: REDIS_URL, value: "redis://localhost:6379/0" }
          - { name: CELERY_BROKER_URL, value: "redis://localhost:6379/0" }
          - { name: CELERY_RESULT_BACKEND, value: "redis://localhost:6379/0" }
          - { name: LOG_FORMAT, value: json }
          - { name: DD_TRACE_ENABLED, value: "true" }
          - { name: DD_AGENT_HOST, value: localhost }
          - { name: DD_TRACE_AGENT_PORT, value: "8126" }
          - { name: DD_SITE, value: "${DD_SITE}" }
          - { name: DD_ENV, value: demo }
          - { name: DD_SERVICE, value: jobdevs-celery }
          - { name: DD_VERSION, value: "${TAG}" }
          - { name: DD_LOGS_INJECTION, value: "true" }
      - name: redis
        image: public.ecr.aws/docker/library/redis:7-alpine
        command: ["redis-server", "--maxmemory", "128mb", "--maxmemory-policy", "allkeys-lru", "--save", ""]
        resources:
          cpu: 0.25
          memory: 0.5Gi
      - name: datadog-agent
        image: gcr.io/datadoghq/agent:7
        resources:
          cpu: 0.5
          memory: 1Gi
        env:
          - { name: DD_API_KEY, secretRef: dd-api-key }
          - { name: DD_SITE, value: "${DD_SITE}" }
          - { name: DD_HOSTNAME, value: "${APP}" }
          - { name: DD_ENV, value: demo }
          - { name: DD_APM_ENABLED, value: "true" }
          - { name: DD_APM_NON_LOCAL_TRAFFIC, value: "false" }
          - { name: DD_LOGS_ENABLED, value: "false" }
          - { name: DD_PROCESS_AGENT_ENABLED, value: "false" }
