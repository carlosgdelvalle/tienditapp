# 2026-11-29 07:27 · QA desde cero con Apple Containers y PostgreSQL

- **Qué cambió:** se agregó `Dockerfile`/`.dockerignore`, `server/staging.py` y `scripts/staging-apple-containers.sh` para una QA aislada con PostgreSQL 17, migraciones 001–006, API de identidad verificada y bandeja SMS SIMULADO privada. Se documentaron el laboratorio (`docs/despliegue-apple-containers.md`) y los ajustes de un staging separado en Render (`docs/render-staging.md`).
- **Compatibilidad y seguridad:** `.env.staging` se genera localmente con secretos QA, permisos 600 e ignorado por Git. La base vive en un volumen separado; el proceso web usa `abarpay_runtime` con `NOSUPERUSER NOBYPASSRLS` y `abarpay_app`. `PGDATA` usa un subdirectorio por `lost+found`; la API recibe la IP privada descubierta con `container inspect`. No se imprimen DSN, contraseñas ni OTP.
- **Evidencia:**
  - `container system status` → Apple Containers 1.1.0, servicio running.
  - `./scripts/staging-apple-containers.sh up` → `GET /api/health` = `{"status":"ok","runtime":"production","pg":"ok"}`; `/console` HTTP 200 y `X-Abarpay-Simulated-Sms: true`.
  - Suite completa con DSN del contenedor → **404 passed, 0 skipped**.
  - `./gradlew -PABARPAY_DEVICE_TEST=true -POWNER_API_BASE_URL=http://127.0.0.1:8011 assembleDebug` → BUILD SUCCESSFUL.
  - Samsung SM-A165M desbloqueado por USB: instalación `mx.abarpay.mobile.qa` exitosa, enrolamiento con número sintético y código SIMULADO no impreso, y creación de «Tienda QA Apple» verificada en la interfaz. La aprobación física del QR de consola quedó en curso al cerrar este registro.
- **Límites:** no hubo datos de producción, SMS de operador, PEY, despliegue en Render, publicación del APK ni pago real. La QA usa HTTP loopback y `SECURE_COOKIES=false` sólo para el laboratorio USB; Render requiere HTTPS y `SECURE_COOKIES=true`.
