# Despliegue de la demo en Azure Container Apps

Despliega JobDevs como **demo** (no producción) en Azure Container Apps, con Datadog para trazas y métricas.

## Qué se crea

| Recurso | Detalle |
|---|---|
| Grupo de recursos | `rg-jobdevs-demo` en `brazilsouth` |
| Registro de imágenes | Azure Container Registry, nivel Basic |
| Base de datos | PostgreSQL Flexible Server 16, Burstable B1ms, 32 GB |
| Entorno + Log Analytics | Entorno de Container Apps con su espacio de logs |
| Container App `jobdevs-demo` | **4 contenedores** que se hablan por `localhost`: `web`, `worker` (Celery con `-B`), `redis` y `datadog-agent` |

Una sola réplica fija: el planificador de Celery no debe duplicarse. Total 1,75 vCPU y 3,5 GiB.

HTTPS y el dominio `*.azurecontainerapps.io` los pone el *ingress* de Azure.

## Antes de empezar

1. `az` instalado y con sesión: `az login`.
2. Docker en marcha (la imagen se construye en tu máquina y se sube al registro).
3. Estar en `main` con los cambios de despliegue ya fusionados (WhiteNoise y las sondas `/healthz/` y `/readyz/`).
4. Una **clave de API de Datadog** (*Organization Settings → API Keys*). El script la pide sin mostrarla; no la escribas en el repositorio ni en el chat.

   La clave se toma, en este orden, de la variable `DD_API_KEY`, del archivo `~/.config/jobdevs-azure-demo/dd_api_key` (modo 600) o de una pregunta en la terminal. **El paso `app` necesita una terminal interactiva** o uno de los dos primeros métodos. Para guardarla en el archivo sin que quede en el historial de comandos:

   ```bash
   read -rs -p "Clave de Datadog: " k; echo
   install -m 600 /dev/null ~/.config/jobdevs-azure-demo/dd_api_key
   printf %s "$k" > ~/.config/jobdevs-azure-demo/dd_api_key; unset k
   ```

Región, grupo y sitio de Datadog se pueden cambiar con variables:

```bash
JOBDEVS_LOC=brazilsouth JOBDEVS_RG=rg-jobdevs-demo DD_SITE=us5.datadoghq.com deploy/azure/desplegar.sh todo
```

## Uso

```bash
deploy/azure/desplegar.sh --simular todo   # muestra qué haría, sin crear nada
deploy/azure/desplegar.sh todo             # preparar, infra, imagen, app y estado
```

Cada paso se puede repetir por separado:

| Paso | Qué hace |
|---|---|
| `preparar` | Comprueba herramientas, sesión y proveedores registrados |
| `infra` | Crea registro, Log Analytics, entorno y PostgreSQL |
| `imagen` | Construye con `INSTALL_DATADOG=true` y sube al registro |
| `app` | Genera el YAML y crea o actualiza la Container App |
| `datos` | Carga los datos de demostración (`seed_demo_data`) |
| `estado` | Muestra la URL y consulta `/healthz/`, `/readyz/` y `/` |
| `pausar` | Desactiva la app y detiene PostgreSQL: deja de cobrarse el cómputo |
| `reanudar` | Vuelve a encender la base y la app, y consulta el estado |
| `borrar` | Elimina todo el grupo de recursos |

Opciones: `--simular` (no cambia nada) y `--si` (no pide confirmación).

## Secretos

Se generan la contraseña de PostgreSQL y la `DJANGO_SECRET_KEY`, y se guardan solo en `~/.config/jobdevs-azure-demo/estado.env` (modo 600), fuera del repositorio. En Azure viven como secretos de la Container App. El script nunca los imprime.

## Costo

Es una estimación, no una cotización. Con la app siempre encendida, orden de **40 a 70 USD por dos semanas**, sobre todo por los 1,75 vCPU de los cuatro contenedores. Para ahorrar:

- Desplegar 2 o 3 días antes de la exposición y borrar al terminar (`borrar`).
- Una suscripción Azure for Students tiene crédito limitado: revisa el gasto en *Cost Management*.

### Pausar entre ensayos

`pausar` apaga la Container App (sin cómputo no hay cargo) y detiene la base de datos. Siguen costando poco el disco de 32 GB (unos 4 USD al mes) y el registro (unos 0,17 USD al día), que no se pueden pausar. **Azure vuelve a encender la base solo a los 7 días**: repite `pausar` o usa `borrar`. `reanudar` lo deja todo como estaba; la app tarda un par de minutos en quedar lista.

Solo `borrar` lleva el costo a cero, a cambio de perder los datos y de tardar unos 15 minutos en recrearlo.

## Límites conocidos

- **Solo demo.** PostgreSQL permite acceso desde servicios de Azure (`--public-access 0.0.0.0`) y la base no tiene alta disponibilidad.
- **Archivos subidos** (`/media/`): se sirven desde la app con `DJANGO_SERVE_MEDIA` y viven en el disco efímero del contenedor. Se pierden al reiniciar. Los datos de `seed_demo_data` no los necesitan.
- **Correo:** usa el backend de consola, así que los emails salen en los logs, no se envían.
- **Logs en Datadog:** en Container Apps el agente no puede leer la salida estándar de otro contenedor. Las **trazas y métricas** funcionan desde el primer día; los logs quedan en Log Analytics. Los logs ya se emiten en JSON con el identificador de traza.
- **Migraciones:** las ejecutan la web y, 150 s después, el worker; la segunda es una operación vacía.

## Comprobar que funciona

```bash
deploy/azure/desplegar.sh estado
```

`/healthz/` debe responder 200 y `/readyz/` también (comprueba base de datos, Redis y el broker de Celery). En Datadog, el servicio `jobdevs-web` aparece en *APM → Services* a los pocos minutos.
