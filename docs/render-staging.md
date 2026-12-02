# Render · staging PostgreSQL desde cero

Configuración recomendada para un entorno **nuevo y aislado**. No sustituye `abarpay-api` ni su disco SQLite de demostración. El runtime PostgreSQL incluye Inventario y recepción móvil bajo sus indicadores de habilitación. La portada y el registro de interés anónimo usan PostgreSQL. CoDi se habilita para un solo comercio demo.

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

No usar el DSN del propietario/migrador para el proceso web. Aplicar `migrations/001_schema.sql` y las migraciones 003 a 014, en orden, con el propietario del esquema. Reservar `002_seed.sql` para pruebas aisladas. La 010 habilita las funciones propietarias bajo RLS sin conceder acceso al principal web. Después crear `abarpay_runtime` con `LOGIN NOSUPERUSER NOBYPASSRLS`, contraseña propia y `GRANT abarpay_app TO abarpay_runtime`.

## CoDi en el demo PostgreSQL

- Aplicar la migración 009. Configurar `ABARPAY_PG_CODI_TENANT_ID` con el UUID del comercio designado. PEY usa la cuenta CoDi vinculada a la clave. Los QR nuevos omiten `bankAccountId` y los webhooks firmados los identifican por el QR guardado. El runtime solo expone el cobro a teléfonos vinculados de ese comercio con permiso de venta.
- Configurar `ABARPAY_PG_PEY_API_KEY` en el entorno privado. Si la configuración de PEY tiene otra firma, usar `ABARPAY_PG_PEY_WEBHOOK_SECRET`; si se conserva la firma ya instalada, el runtime lee `PEY_WEBHOOK_SECRET`. PEY publica a `/webhooks/pey`. Conservar la ruta histórica `/api/webhooks/pey` si está registrada.
- El QR de demo cobra $0.01 MXN y Android separa ese importe del precio de catálogo. Una firma PEY válida o la conciliación consulta el QR y registra el pago una sola vez. Los cobros de prueba los realiza una persona desde su banco.
- Un resultado incierto al crear un QR queda por conciliar. Ante una incidencia, localizar el folio en PEY por el `saleId` guardado en la referencia y verificar el QR y sus transacciones antes de habilitar otro cobro del mismo operador. Conservar el intento, los pagos y sus referencias para revisión.

## Corte de la demo pública

- Crear el comercio desde el teléfono designado con identidad verificada y preparar su catálogo ficticio. Verificar el destino de CoDi con el propietario.
- Antes de cambiar el comando de arranque, respaldar y verificar la base SQLite activa según [el runbook de Render](despliegue-render.md). Revisar los QR pendientes del servicio y completar su conciliación antes del corte.
- Conservar el disco y `ABARPAY_PLATFORM_DB` para la consola interna y el respaldo. La deprecación se aplica al SQLite de comercio. Las dos consolas mantienen sus identidades independientes.
- Tras el despliegue, comprobar `/api/health` con PostgreSQL y CoDi configurados, la portada, `/console`, `/platform` y el recorrido del Android vinculado. Para volver al runtime histórico, deshabilitar primero nuevas ventas del entorno PostgreSQL y conservar su historial y sus pagos pendientes para conciliación. No ejecutar simultáneamente el cobro en ambos runtimes.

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
- `ABARPAY_DB` y `OWNER_PIN` pertenecen al runtime histórico de comercio. Configurar `ABARPAY_PLATFORM_DB` por separado.
- `ABARPAY_LOAD_DOTENV=1`: Render debe recibir variables desde su gestor de secretos, no desde un archivo.

Nunca pegar valores secretos en `render.yaml`, documentación, tickets, capturas o chat.

## Inscripción privada del dueño

Configurar `ABARPAY_OWNER_SMS_PROVIDER=private` y aplicar la migración 012. Este modo habilita la vinculación por código privado y el inicio de sesión con la clave del dispositivo. Bloquea el envío por SMS y el alta de comercios desde el API. El comercio y la membresía se preparan con el propietario del esquema antes de emitir el código.

Generar 32 bytes aleatorios en base64url sin relleno y entregar el código al dueño por un canal privado. Guardar solo su SHA-256 (hexadecimal), el UUID del usuario preasignado y un vencimiento breve en `owner_auth.private_enrollments`. El dueño abre **Consola → Entrar a mi tienda** en el Android configurado para este servicio y escribe el código. El intercambio verifica la firma del dispositivo y consume el código en la misma transacción que la vinculación. No publicar el código ni guardarlo en logs.

En el primer arranque de Render, `python -m server.render_cutover` crea en el disco una copia consistente de SQLite y verifica su integridad. El archivo comercial histórico y la copia del personal viven en rutas separadas. Si existe un QR SQLite activo, el arranque se detiene para que se pueda conciliar con el runtime anterior.


## Cierre, Equipo y Management

- Aplicar la migración 013. El cierre usa la zona horaria del comercio y el importe cobrado para CoDi confirmado. Pendientes y por conciliar tienen sus propios contadores.
- Con el modo privado, Equipo emite enlaces de un solo uso con permisos y vencimiento de 24 horas. Android debe incluir el flujo de inscripción privada de empleados. Pegar el enlace solo en el canal privado seleccionado por el dueño.
- Para los comercios adicionales, guardar `ABARPAY_PG_CODI_CONFIGURATIONS` en el entorno secreto de Render como arreglo JSON. Cada objeto tiene `tenantId`, `id` (UUID de versión), `apiKey`, `webhookSecret` y `active` (opcional, por defecto true). Configurar `/webhooks/pey/<id>` en PEY. Mantener las versiones anteriores con `active=false` mientras se pueden liquidar sus QR. La configuración CDV inicial conserva la ruta `/webhooks/pey`; dejarla disponible junto con sus credenciales durante la transición.
- En `/platform`, Management muestra el estado del comercio, la vinculación del equipo y la configuración de CoDi. Crecimiento, Ingresos y Datos conservan sus datos SIMULADOS.

## Compras, operación y aprovisionamiento

Aplicar la migración 014 antes de desplegar. Activar `ABARPAY_INVENTORY_RECEIVING=1` junto con Inventario para habilitar Compras en web y Android. El dueño crea y emite pedidos; el personal con permiso de inventario puede registrar recepciones desde el teléfono. Aprobar en cualquiera de los dos clientes actualiza el mismo pedido y el mismo libro de inventario de forma idempotente. El costo se muestra solamente al dueño.

**Tareas**, **Soporte** y **Ajustes** usan la sesión de la tienda. Soporte muestra el estado de la venta, pagos y el resultado de los webhooks posteriores a la migración 014. Los pagos anteriores conservan su origen. Los eventos históricos sin folio vinculado no se asignan por inferencia.

Para reemplazar el dispositivo de un empleado, sincronizar antes las ventas sin conexión. En Equipo, editar el miembro y seleccionar **Vincular nuevo celular**. El enlace privado se usa en el dispositivo nuevo. El anterior sigue vinculado hasta el canje; entonces se revocan sus sesiones y se conserva el historial del empleado. Un enlace nuevo reemplaza el anterior. La operación está acotada a empleados de un solo comercio.

En **Management**, propietario y administrador del equipo Abarpay pueden crear un comercio, emitir y revocar el código inicial del dueño y consultar la auditoría. Operaciones conserva el directorio de solo lectura. Configurar `PUBLIC_BASE_URL` con el origen HTTPS de la consola para verificar el origen de las escrituras. La emisión y la revocación requieren motivo y el código se entrega en privado. La configuración bancaria sigue el procedimiento separado de CoDi.


## Cierre histórico, cobranzas y soporte de comercios

Aplicar la migración 015 antes de publicar esta entrega. Agrega el registro de recordatorios bajo RLS y una consulta acotada que verifica la vinculación de empleados. La versión anterior puede seguir ejecutándose con el esquema actualizado.

- **Cierre histórico.** Máximo 31 días por consulta y 10,000 movimientos por CSV. Se usa la zona horaria del comercio, importes en centavos y fecha de confirmación o cobro para las ventas pagadas. Si ya se verificó el destino CoDi, se puede configurar `verifiedAccountLast4` en la versión activa del arreglo existente, o `ABARPAY_PG_CODI_VERIFIED_ACCOUNT_LAST4` para la configuración inicial. Guardar sólo cuatro dígitos. Dejarlo ausente cuando no haya verificación.
- **Fiado.** El dueño registra el consentimiento y abre WhatsApp tras revisar el mensaje. La aplicación sólo registra el envío cuando el dueño lo marca. El registro no almacena el mensaje ni confirma su entrega.
- **Compras.** Se considera sin avance un pedido con saldo pendiente y siete días desde su emisión o última recepción, lo que haya ocurrido después.
- **Salud.** El personal autorizado ve un listado real de comercios y tickets abiertos. El detalle del ticket muestra folio, estado y antigüedad. Notas de clientes y datos bancarios quedan fuera de la vista de staff.

## Verificación operativa de cobros y soporte

Aplicar la migración 016 antes de iniciar la revisión de folios, soporte y conciliación. La consulta desde el folio conserva el importe y el identificador del QR. Para el equipo interno, la consulta queda vinculada al ticket y deja el motivo en la auditoría.

**Cambio de destino CoDi.** Confirmar el destino con el dueño desde su canal autenticado y guardar en la auditoría interna la referencia de esa confirmación y los últimos cuatro dígitos verificados. Guardar los secretos exclusivamente en el gestor de Render. Asociar la configuración a ese comercio, preparar el webhook de la nueva versión y conservar la versión anterior inactiva para revisar sus folios existentes. Verificar la selección de cuenta con dos comercios y PEY SIMULADO antes de solicitar la publicación. Cualquier verificación con dinero real sigue el procedimiento humano de $0.01 MXN. Si falla la activación, restaurar la versión anterior como destino de cobros nuevos y conservar el historial de las dos configuraciones.
