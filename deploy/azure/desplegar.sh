#!/usr/bin/env bash
# Despliegue de la demo de JobDevs en Azure Container Apps, con Datadog.
#
# Uso:   deploy/azure/desplegar.sh [--simular] [--si] <paso>
# Pasos: preparar | infra | imagen | app | datos | estado | pausar | reanudar | borrar | todo
#
# Es idempotente: se puede repetir cualquier paso. Los secretos generados se guardan
# solo en ~/.config/jobdevs-azure-demo/estado.env (modo 600), fuera del repositorio.
set -euo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
APP="${JOBDEVS_APP:-jobdevs-demo}"
LOC="${JOBDEVS_LOC:-brazilsouth}"
RG="${JOBDEVS_RG:-rg-jobdevs-demo}"
DD_SITE="${DD_SITE:-us5.datadoghq.com}"
PG_DB="jobdevs"
PG_ADMIN="jobdevsadmin"
ESTADO_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/jobdevs-azure-demo"
ESTADO="$ESTADO_DIR/estado.env"

SIMULAR=0
CONFIRMAR=1
PASO=""

log()  { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die()  { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

# Ejecuta un comando; en modo simulación solo lo muestra, sin secretos.
run() {
  if [ "$SIMULAR" -eq 1 ]; then
    local linea="$*"
    [ -n "${PG_PASS:-}" ] && linea="${linea//$PG_PASS/***}"
    [ -n "${DJANGO_SECRET_KEY:-}" ] && linea="${linea//$DJANGO_SECRET_KEY/***}"
    printf '    [simulación] %s\n' "$linea"
    return 0
  fi
  "$@"
}

# Consulta de solo lectura: se ejecuta siempre, también en simulación.
leer() { "$@" 2>/dev/null || true; }

confirmar() {
  [ "$CONFIRMAR" -eq 0 ] && return 0
  [ "$SIMULAR" -eq 1 ] && return 0
  local r
  read -r -p "    $1 Escribe 'si' para continuar: " r
  [ "$r" = "si" ] || die "Cancelado."
}

cargar_estado() {
  mkdir -p "$ESTADO_DIR" && chmod 700 "$ESTADO_DIR"
  if [ -f "$ESTADO" ]; then
    # shellcheck disable=SC1090
    . "$ESTADO"
  fi
  if [ -z "${SUFIJO:-}" ]; then
    SUFIJO="$(openssl rand -hex 3)"
    PG_PASS="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 28)Aa1"
    DJANGO_SECRET_KEY="$(openssl rand -base64 60 | tr -d '\n=+/' | head -c 64)"
    if [ "$SIMULAR" -eq 0 ]; then
      umask 077
      {
        echo "SUFIJO=$SUFIJO"
        echo "PG_PASS=$PG_PASS"
        echo "DJANGO_SECRET_KEY=$DJANGO_SECRET_KEY"
      } > "$ESTADO"
    fi
  fi
  ACR="acrjobdevs${SUFIJO}"
  PG="pg-jobdevs-${SUFIJO}"
  LAW="law-jobdevs-${SUFIJO}"
  ENV="env-jobdevs-${SUFIJO}"
  ACR_SERVER="${ACR}.azurecr.io"
}

paso_preparar() {
  log "Comprobando herramientas y sesión"
  for c in az docker openssl envsubst curl; do
    command -v "$c" >/dev/null 2>&1 || die "Falta '$c' en el PATH."
  done
  az account show >/dev/null 2>&1 || die "No hay sesión de Azure. Ejecuta: az login"
  info "Suscripción: $(az account show --query name -o tsv)"
  info "Región: $LOC   Grupo de recursos: $RG   Datadog: $DD_SITE"
  for p in Microsoft.App Microsoft.DBforPostgreSQL Microsoft.ContainerRegistry Microsoft.OperationalInsights; do
    estado="$(leer az provider show -n "$p" --query registrationState -o tsv)"
    [ "$estado" = "Registered" ] || die "Proveedor $p no registrado ($estado). Ejecuta: az provider register -n $p --wait"
  done
  run az extension add --name containerapp --upgrade --yes >/dev/null
  info "Todo listo."
}

paso_infra() {
  log "Creando infraestructura en $LOC"
  confirmar "Se crearán un grupo de recursos, un registro de imágenes, PostgreSQL B1ms y un entorno de Container Apps (consumen crédito)."
  run az group create -n "$RG" -l "$LOC" -o none

  if [ -z "$(leer az acr show -n "$ACR" -g "$RG" --query name -o tsv)" ]; then
    info "Registro de imágenes $ACR"
    run az acr create -n "$ACR" -g "$RG" -l "$LOC" --sku Basic --admin-enabled true -o none
  fi

  if [ -z "$(leer az monitor log-analytics workspace show -g "$RG" -n "$LAW" --query name -o tsv)" ]; then
    info "Log Analytics $LAW"
    run az monitor log-analytics workspace create -g "$RG" -n "$LAW" -l "$LOC" -o none
  fi
  LAW_ID="$(leer az monitor log-analytics workspace show -g "$RG" -n "$LAW" --query customerId -o tsv)"
  LAW_KEY="$(leer az monitor log-analytics workspace get-shared-keys -g "$RG" -n "$LAW" --query primarySharedKey -o tsv)"

  # Las versiones recientes del CLI crean por defecto entornos 'Express', que solo admiten
  # un contenedor por app. La demo usa cuatro (web, worker, Redis y Datadog), así que hace
  # falta el modo estándar. El modo no se puede cambiar: se recrea si ya existe como Express.
  local modo
  modo="$(leer az containerapp env show -n "$ENV" -g "$RG" --query properties.environmentMode -o tsv)"
  if [ "$modo" = "Express" ]; then
    local apps
    apps="$(leer az containerapp list -g "$RG" --query 'length(@)' -o tsv)"
    [ "${apps:-0}" = "0" ] || die "El entorno $ENV es 'Express' y ya tiene apps. Bórralas o usa 'borrar' antes de recrearlo."
    info "El entorno $ENV es 'Express' (un solo contenedor por app). Se recreará en modo estándar."
    confirmar "Se elimina el entorno vacío $ENV y se vuelve a crear."
    run az containerapp env delete -n "$ENV" -g "$RG" --yes -o none
  fi
  if [ -z "$(leer az containerapp env show -n "$ENV" -g "$RG" --query name -o tsv)" ] || [ "$modo" = "Express" ]; then
    info "Entorno de Container Apps $ENV (modo estándar)"
    run az containerapp env create -n "$ENV" -g "$RG" -l "$LOC" --environment-mode WorkloadProfiles \
      --logs-workspace-id "$LAW_ID" --logs-workspace-key "$LAW_KEY" -o none
  fi

  if [ -z "$(leer az postgres flexible-server show -g "$RG" -n "$PG" --query name -o tsv)" ]; then
    info "PostgreSQL 16 $PG (Burstable B1ms, 32 GB). Tarda unos minutos."
    run az postgres flexible-server create -g "$RG" -n "$PG" -l "$LOC" \
      --admin-user "$PG_ADMIN" --admin-password "$PG_PASS" \
      --sku-name Standard_B1ms --tier Burstable --version 16 --storage-size 32 \
      --public-access 0.0.0.0 --yes -o none
  fi
  if [ -z "$(leer az postgres flexible-server db list -g "$RG" -s "$PG" --query "[?name=='${PG_DB}'].name" -o tsv)" ]; then
    info "Base de datos $PG_DB"
    run az postgres flexible-server db create -g "$RG" -s "$PG" --name "$PG_DB" -o none
  fi
  info "Infraestructura lista."
}

paso_imagen() {
  log "Construyendo y subiendo la imagen"
  TAG="$(git -C "$RAIZ" rev-parse --short HEAD)"
  IMAGE="${ACR_SERVER}/jobdevs:${TAG}"
  info "Imagen: $IMAGE (con ddtrace incluido)"
  run az acr login -n "$ACR"
  run docker build -f "$RAIZ/Dockerfile" --build-arg INSTALL_DATADOG=true -t "$IMAGE" "$RAIZ"
  run docker push "$IMAGE"
  [ "$SIMULAR" -eq 0 ] && echo "TAG=$TAG" > "$ESTADO_DIR/imagen.env"
  return 0
}

paso_app() {
  log "Desplegando la Container App"
  if [ -z "${DD_API_KEY:-}" ]; then
    local archivo="${DD_API_KEY_FILE:-$ESTADO_DIR/dd_api_key}"
    if [ -r "$archivo" ]; then
      DD_API_KEY="$(tr -d '[:space:]' < "$archivo")"
      info "Clave de Datadog leída de $archivo"
    elif [ "$SIMULAR" -eq 1 ]; then
      DD_API_KEY="simulada"
    elif [ -t 0 ]; then
      read -r -s -p "    Clave de API de Datadog (no se muestra): " DD_API_KEY || true
      echo
    else
      die "No hay terminal interactiva para pedir la clave de Datadog. Guárdala en $archivo (modo 600), exporta DD_API_KEY o ejecuta el script en una terminal normal."
    fi
  fi
  [ -n "${DD_API_KEY:-}" ] || die "Falta la clave de API de Datadog."
  [ -f "$ESTADO_DIR/imagen.env" ] && . "$ESTADO_DIR/imagen.env"
  TAG="${TAG:-$(git -C "$RAIZ" rev-parse --short HEAD)}"
  IMAGE="${ACR_SERVER}/jobdevs:${TAG}"

  ENV_DOMAIN="$(leer az containerapp env show -n "$ENV" -g "$RG" --query properties.defaultDomain -o tsv)"
  ENV_ID="$(leer az containerapp env show -n "$ENV" -g "$RG" --query id -o tsv)"
  PG_HOST="$(leer az postgres flexible-server show -g "$RG" -n "$PG" --query fullyQualifiedDomainName -o tsv)"
  ACR_USER="$(leer az acr credential show -n "$ACR" --query username -o tsv)"
  ACR_PASSWORD="$(leer az acr credential show -n "$ACR" --query 'passwords[0].value' -o tsv)"
  if [ "$SIMULAR" -eq 1 ]; then
    ENV_DOMAIN="${ENV_DOMAIN:-ejemplo.brazilsouth.azurecontainerapps.io}"
    ENV_ID="${ENV_ID:-/subscriptions/.../managedEnvironments/$ENV}"
    PG_HOST="${PG_HOST:-$PG.postgres.database.azure.com}"
    ACR_USER="${ACR_USER:-$ACR}"; ACR_PASSWORD="${ACR_PASSWORD:-simulada}"
  fi
  [ -n "$ENV_DOMAIN" ] && [ -n "$PG_HOST" ] || die "Falta la infraestructura. Ejecuta primero el paso 'infra'."
  FQDN="${APP}.${ENV_DOMAIN}"

  export APP LOC ENV_ID ACR_SERVER ACR_USER ACR_PASSWORD DJANGO_SECRET_KEY PG_PASS PG_HOST PG_DB PG_ADMIN \
         DD_API_KEY DD_SITE IMAGE FQDN TAG
  local vars='${APP} ${LOC} ${ENV_ID} ${ACR_SERVER} ${ACR_USER} ${ACR_PASSWORD} ${DJANGO_SECRET_KEY} ${PG_PASS} ${PG_HOST} ${PG_DB} ${PG_ADMIN} ${DD_API_KEY} ${DD_SITE} ${IMAGE} ${FQDN} ${TAG}'
  umask 077
  YAML_TMP="$(mktemp)"
  trap 'rm -f "${YAML_TMP:-}"' EXIT
  envsubst "$vars" < "$RAIZ/deploy/azure/containerapp.yaml.tpl" > "$YAML_TMP"

  if [ -n "$(leer az containerapp show -n "$APP" -g "$RG" --query name -o tsv)" ]; then
    info "Actualizando $APP"
    run az containerapp update -n "$APP" -g "$RG" --yaml "$YAML_TMP" -o none
  else
    info "Creando $APP"
    run az containerapp create -n "$APP" -g "$RG" --yaml "$YAML_TMP" -o none
  fi
  info "URL: https://${FQDN}"
}

paso_datos() {
  log "Cargando los datos de demostración"
  local cmd="az containerapp exec -n $APP -g $RG --container web --command 'python manage.py seed_demo_data'"
  if [ -t 0 ] || [ "$SIMULAR" -eq 1 ]; then
    run az containerapp exec -n "$APP" -g "$RG" --container web --command "python manage.py seed_demo_data"
  else
    # 'exec' exige una terminal: sin ella se crea una virtual con 'script'.
    command -v script >/dev/null 2>&1 || die "Sin terminal interactiva y sin 'script'. Ejecuta este paso en una terminal normal."
    script -qec "$cmd" /dev/null </dev/null
  fi
}

paso_estado() {
  log "Estado de la demo"
  FQDN="$(leer az containerapp show -n "$APP" -g "$RG" --query properties.configuration.ingress.fqdn -o tsv)"
  [ -n "$FQDN" ] || { info "La app todavía no existe."; return 0; }
  info "URL: https://${FQDN}"
  info "Réplicas: $(leer az containerapp replica list -n "$APP" -g "$RG" --query 'length(@)' -o tsv)"
  for ruta in /healthz/ /readyz/ /; do
    codigo="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "https://${FQDN}${ruta}" || echo 000)"
    printf '    %-10s -> HTTP %s\n' "$ruta" "$codigo"
  done
}

paso_pausar() {
  log "Pausando la demo"
  confirmar "La app quedará apagada y la base de datos detenida (el disco y el registro siguen costando poco)."
  local rev r
  rev="$(leer az containerapp revision list -n "$APP" -g "$RG" --query "[?properties.active].name" -o tsv)"
  if [ -n "$rev" ]; then
    for r in $rev; do
      info "Desactivando la revisión $r"
      run az containerapp revision deactivate -n "$APP" -g "$RG" --revision "$r" -o none
    done
  else
    info "No hay revisión activa."
  fi
  if [ "$(leer az postgres flexible-server show -g "$RG" -n "$PG" --query state -o tsv)" = "Ready" ]; then
    info "Deteniendo PostgreSQL $PG"
    run az postgres flexible-server stop -g "$RG" -n "$PG" -o none
  else
    info "PostgreSQL ya está detenido o no existe."
  fi
  info "Aviso: Azure vuelve a encender la base de datos sola a los 7 días. Repite 'pausar' o usa 'borrar'."
}

paso_reanudar() {
  log "Reanudando la demo"
  if [ "$(leer az postgres flexible-server show -g "$RG" -n "$PG" --query state -o tsv)" = "Stopped" ]; then
    info "Iniciando PostgreSQL $PG (tarda unos minutos)"
    run az postgres flexible-server start -g "$RG" -n "$PG" -o none
  fi
  local ultima
  ultima="$(leer az containerapp revision list -n "$APP" -g "$RG" --all --query "sort_by([],&properties.createdTime)[-1].name" -o tsv)"
  if [ -n "$ultima" ]; then
    info "Activando la revisión $ultima"
    run az containerapp revision activate -n "$APP" -g "$RG" --revision "$ultima" -o none
  else
    info "No hay revisiones: ejecuta el paso 'app'."
  fi
  info "La app tarda un par de minutos en quedar lista (migraciones y worker)."
  [ "$SIMULAR" -eq 1 ] || paso_estado
}

paso_borrar() {
  log "Borrando TODOS los recursos de la demo"
  confirmar "Se elimina el grupo '$RG' con la base de datos, el registro y la app. No se puede deshacer."
  run az group delete -n "$RG" --yes --no-wait
  info "Borrado en curso. El archivo de secretos locales se conserva: $ESTADO"
}

uso() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0; }

for a in "$@"; do
  case "$a" in
    --simular) SIMULAR=1 ;;
    --si) CONFIRMAR=0 ;;
    -h|--help) uso ;;
    *) PASO="$a" ;;
  esac
done
[ -n "$PASO" ] || uso

cargar_estado
[ "$SIMULAR" -eq 1 ] && info "MODO SIMULACIÓN: no se crea ni se cambia nada en Azure."

case "$PASO" in
  preparar) paso_preparar ;;
  infra)    paso_preparar; paso_infra ;;
  imagen)   paso_imagen ;;
  app)      paso_app ;;
  datos)    paso_datos ;;
  estado)   paso_estado ;;
  pausar)   paso_pausar ;;
  reanudar) paso_reanudar ;;
  borrar)   paso_borrar ;;
  todo)     paso_preparar; paso_infra; paso_imagen; paso_app; paso_estado ;;
  *)        die "Paso desconocido: $PASO" ;;
esac
