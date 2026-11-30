# 2026-11-30 16:24 · Consola administrativa y acceso interno Abarpay

- **Qué cambió:** se aplicó la separación original del producto: Android para operación, `/console` para administración del comercio y `/platform` para el equipo interno de Abarpay.
- **Consola del comercio:** `owner-console.html` ahora tiene sidebar fijo en escritorio, navegación horizontal compacta en pantallas pequeñas, controles más densos, tarjetas KPI y encabezado de administración. La clase `authenticated` activa el shell sólo con una sesión válida. Se agregaron descripción meta y pruebas de contrato responsive.
- **Consola interna:** el runtime PostgreSQL registra `routes_platform.py`. La implementación existente de `PlatformAuth` conserva cuentas individuales con scrypt, sesiones opacas, invitaciones y roles en servidor. Su base SQLite de credenciales es dedicada (`ABARPAY_PLATFORM_DB`, por defecto `platform-auth.db`) y no comparte cookie ni datos del comercio. No se creó una contraseña maestra compartida.
- **QA:** `scripts/staging-apple-containers.sh` genera credenciales iniciales sólo en `.env.staging` (ignorado, permisos 600) y conserva la base en `.local/staging/platform-auth.db`. La consola interna quedó disponible en `http://127.0.0.1:8011/platform`; la del comercio sigue en `/console`. `docs/render-staging.md` documenta variables, disco persistente, cambio de contraseña obligatorio e invitaciones por rol.
- **Evidencia:**
  - Suite completa con PostgreSQL 17 en Apple Containers: **408 passed, 0 skipped**.
  - Login real contra el contenedor: `/platform` 200, `auth/me` configurado, login owner 200, sección Ingresos 200, cambio de contraseña obligatorio; la cookie del staff obtiene **401** en `/api/tenant`.
  - Pruebas específicas de layout/plataforma: **12 passed**.
  - Lighthouse de `/platform`: **Accessibility 1.00, Best Practices 1.00, SEO 1.00**, sin hallazgos. `/console` obtuvo Accessibility 1.00 y Best Practices 1.00 antes de agregar su descripción meta.
  - HTML parseado y `git diff --check` sin errores.
- **Límites:** la base de credenciales del staff usa SQLite dedicada aunque los comercios usan PostgreSQL; requiere volumen persistente en Render. Los datos de las secciones internas siguen marcados SIMULADO. No hubo despliegue remoto ni activación de OIDC/Entra MFA.
