# QA aislada con Apple Containers

Entorno local desde cero para probar el runtime PostgreSQL y Android sin datos de producción, SMS de operador ni llamadas a PEY.

## Componentes

- Apple Containers CLI 1.1+ (`container`), probado con 1.1.0.
- PostgreSQL 17 en el contenedor `abarpay-staging-db`, volumen `abarpay-staging-pgdata` y puerto host `127.0.0.1:55432`.
- API `abarpay-staging-api` en `http://127.0.0.1:8011`, con `server.runtime:create_production_app` y las migraciones 001–006.
- Consola del comercio en `/console` y consola interna del equipo Abarpay en `/platform`, con cuentas, cookies y base de credenciales separadas. El staff usa cuentas individuales, scrypt y sesiones opacas; no hay una contraseña maestra compartida. Las credenciales QA iniciales sólo están en `.env.staging` y su base local es `.local/staging/platform-auth.db`.
- `server.staging:create_staging_app` añade únicamente un emisor SMS **SIMULADO** con opt-in explícito. El OTP se escribe en `.local/staging/sms-inbox.json` en el Mac, con permisos 600; nunca se expone por HTTP ni se registra en logs.
- `.env.staging` contiene secretos QA generados localmente, está ignorado por Git y tiene permisos 600. No contiene credenciales de producción.

## Arranque y operación

```bash
./scripts/staging-apple-containers.sh up
./scripts/staging-apple-containers.sh status
./scripts/staging-apple-containers.sh logs
./scripts/staging-apple-containers.sh down
```

`up` construye la imagen, aplica las seis migraciones de forma idempotente, crea/actualiza el rol restringido `abarpay_runtime` y espera `/api/health`. El script usa `PGDATA` en un subdirectorio porque el volumen de Apple contiene `lost+found`, y resuelve la IP privada de PostgreSQL desde `container inspect` porque el alias DNS no fue visible para la API en la red QA.

`down` conserva la base y `.env.staging`. Para borrar **todos** los datos QA:

```bash
ABARPAY_STAGING_RESET=YES ./scripts/staging-apple-containers.sh reset
```

## Samsung por USB

```bash
cd android
./gradlew -PABARPAY_DEVICE_TEST=true \
  -POWNER_API_BASE_URL=http://127.0.0.1:8011 \
  assembleDebug
adb -d reverse --no-rebind tcp:8011 tcp:8011
adb -d install -r app/build/outputs/apk/debug/app-debug.apk
```

Usar únicamente el número mexicano sintético acordado para el laboratorio. La automatización puede leer el OTP SIMULADO desde el archivo privado para introducirlo con ADB; no imprimirlo en logs, capturas ni chat. Android Messages no recibe ningún SMS en esta modalidad.

La aplicación QA conserva sus datos previos al instalar con `-r`. El POS SQLite y la caja PostgreSQL son flujos separados; el servidor clásico guardado en Ajustes no cambia la URL del acceso de dueño.

## Verificación de Inventario

El laboratorio incluye las migraciones 007 y 008 y activa el Inventario y la recepción móvil. El dueño entra por **Inicio → Herramientas → Inventario de la tienda**. Los empleados vinculados entran por **Mi turno → Inventario** cuando la tienda les otorga el permiso. Los APK QA deben apuntar únicamente al laboratorio.

Para probar recuperación, interrumpir la respuesta a una operación después del commit usando un proxy local. Volver a abrir el mismo borrador y confirmar. El resultado debe conservar su movimiento. Probar también un conteo de cero, un conteo en kilos, un cambio en otra terminal y una entrega parcial que solo suma tras la aprobación del dueño.

## Verificación obtenida

- `GET /api/health` → `{"status":"ok","runtime":"production","pg":"ok"}`.
- `GET /console` → HTTP 200 y cabecera `X-Abarpay-Simulated-Sms: true`.
- Suite completa contra el PostgreSQL del contenedor: **404 passed, 0 skipped**.
- APK QA compilado e instalado en Samsung SM-A165M.
- Enrolamiento SIMULADO y creación de tienda ficticia verificados en el dispositivo.

Estas pruebas no demuestran entrega SMS de operador, PEY, publicación del APK, alta pública ni aceptación de producción.
