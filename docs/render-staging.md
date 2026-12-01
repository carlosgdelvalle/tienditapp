# Render · staging PostgreSQL desde cero

Configuración recomendada para un entorno **nuevo y aislado**. No sustituye `abarpay-api` ni su disco SQLite de demostración. El runtime PostgreSQL incluye Inventario y recepción móvil bajo sus indicadores de habilitación. PEY, analítica y landing quedan fuera de este runtime.

Hay dos consolas independientes: `/console` para la administración de cada comercio y `/platform` para el equipo interno de Abarpay. Las cuentas, sesiones, roles y cookies del staff son separados; cada integrante recibe una invitación individual, no una contraseña maestra compartida.

## Servicio web

| Ajuste | Valor |
| --- | --- |
| Nombre sugerido | `abarpay-api-staging` |
| Runtime | Python |
| Rama | `main` después del PR; mientras revisión, la rama candidata |
| Build | `pip install -r server/requirements.txt` |
| Start | `python -m uvicorn server.runtime:create_production_app --factory --host 0.0.0.0 --port "$PORT" --workers 1 --no-access-log` |
| Health check | `/api/health` |
| Auto deploy | Desactivado hasta completar aceptación |
| Disco persistente | `/var/data` para credenciales del staff; los datos de comercios viven en PostgreSQL separado |

## Variables obligatorias

| Variable | Valor/contenido |
| --- | --- |
| `PYTHON_VERSION` | `3.12.12` |
| `ABARPAY_RUNTIME` | `production` |
| `MODO_DEMO` | `false` |
| `ABARPAY_PG_DSN` | DSN del rol restringido `abarpay_runtime`, base staging, con `sslmode=require` si lo exige el proveedor |
| `ABARPAY_TZ` | `America/Mexico_City` |
| `SECURE_COOKIES` | `true` |
| `COOKIE_SAMESITE` | `lax` |
| `PUBLIC_BASE_URL` | `https://<servicio-staging>.onrender.com` |

No usar el DSN del propietario/migrador para el proceso web. Aplicar `migrations/001_schema.sql` a `008_mobile_receiving.sql`, en orden, con el principal migrador. Después crear `abarpay_runtime` con `LOGIN NOSUPERUSER NOBYPASSRLS`, contraseña propia y `GRANT abarpay_app TO abarpay_runtime`.

## Inventario móvil

- `ABARPAY_INVENTORY_V2=true` habilita el inventario autenticado con migración 007. El inicio del runtime comprueba las políticas RLS de sus tablas antes de servir solicitudes.
- `ABARPAY_INVENTORY_RECEIVING=true` habilita Compras y recepción junto con Inventario y la migración 008. Activarla después de verificar el recorrido de una entrega parcial y su aprobación repetida.
- Las dos opciones vienen apagadas en el runtime. El laboratorio local las activa para verificación. Para desactivar una capacidad basta reiniciar con su opción apagada. Se conservan los movimientos, las decisiones y los borradores. Revisar en logs los resultados de operaciones y reintentos, y en Compras las recepciones pendientes.

## Acceso inicial del equipo Abarpay

| Variable | Valor/contenido |
| --- | --- |
| `ABARPAY_PLATFORM_DB` | `/var/data/platform-auth/platform.db` |
| `ABARPAY_PLATFORM_ADMIN_EMAIL` | Correo individual del propietario inicial de la consola interna |
| `ABARPAY_PLATFORM_ADMIN_PASSWORD` | Contraseña aleatoria temporal, guardada sólo en el gestor de secretos |
| `ABARPAY_PLATFORM_ADMIN_NAME` | Nombre visible del propietario inicial |

El primer inicio crea esa única cuenta con cambio de contraseña obligatorio. Después, el propietario invita al resto del equipo con roles `operations`, `marketing`, `finance` o `analyst`. `ABARPAY_PLATFORM_SETUP_OPEN` debe permanecer ausente: el alta pública inicial no debe abrirse en Render.

## Identidad: elegir una opción para dueños

### Opción A · teléfono con LabsMobile

| Variable | Valor |
| --- | --- |
| `ABARPAY_OWNER_SMS_PROVIDER` | `labsmobile` |
| `ABARPAY_OWNER_CODE_KEY` | Secreto aleatorio independiente de al menos 32 bytes |
| `ABARPAY_LABSMOBILE_USERNAME` | Usuario de la cuenta verificada |
| `ABARPAY_LABSMOBILE_TOKEN` | Token API dedicado a staging |
| `ABARPAY_LABSMOBILE_MX_PREFIX` | `52` o `521`, según confirmación escrita de LabsMobile para la ruta mexicana |

### Opción B · pasarela HTTPS propia

`ABARPAY_OWNER_SMS_PROVIDER=generic`, `ABARPAY_OWNER_CODE_KEY`, `ABARPAY_OWNER_SMS_URL=https://...` y `ABARPAY_OWNER_SMS_TOKEN`. La pasarela recibe `{to, message}` con Bearer y debe responder éxito HTTP.

### OIDC adicional/alternativo

- Auth0: `AUTH0_DOMAIN`, `AUTH0_AUDIENCE`; opcionalmente `AUTH0_EMAIL_CLAIM` y `AUTH0_NAME_CLAIM` si cambian los namespaces predeterminados.
- Entra: `ENTRA_TENANT`, `ENTRA_AUDIENCE`.
- Ajustes opcionales: `OIDC_CLOCK_SKEW_SECONDS`, `OIDC_JWKS_TTL_SECONDS`, `OIDC_HTTP_TIMEOUT_SECONDS`.

Si se configura acceso telefónico, el runtime retira Auth0 del conjunto de emisores de dueños; conservar Entra sólo si se decidió para el equipo.

## SMTP (opcional por ahora)

`SMTP_HOST=mail.smtp2go.com`, `SMTP_PORT=2525`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM=mailer@abarpay.app`, `SMTP_FROM_NAME=Abarpay`, `EMAIL_BASE_URL=https://<servicio>`. La contraseña expuesta debe rotarse antes. El módulo existe, pero todavía no hay worker/outbox conectado al runtime: configurar SMTP no prueba envío ni habilita correos.

## No configurar en este runtime

- `ABARPAY_STAGING_SIMULATED_SMS` ni `ABARPAY_STAGING_INBOX`: son exclusivos del laboratorio local.
- `ABARPAY_DB`, `OWNER_PIN`, `PEY_API_KEY`, `PEY_WEBHOOK_SECRET`: pertenecen a la demo SQLite o a una futura integración PEY en PostgreSQL; el runtime actual no los utiliza.
- `ABARPAY_LOAD_DOTENV=1`: Render debe recibir variables desde su gestor de secretos, no desde un archivo.

Nunca pegar valores secretos en `render.yaml`, documentación, tickets, capturas o chat.
