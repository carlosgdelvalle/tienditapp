# 2026-11-29 05:13 · Robustez de pagos, recuperación e identidad

- **Qué cambió:** se corrigieron los bloqueos encontrados en la revisión del proyecto sin desplegar ni ejecutar pagos reales.
  - Android: un 409 ya no reaparece como venta offline tras reinicio; el efectivo local conserva `offlineEventId` y muestra pendiente de sincronizar hasta ACK; PEY 502 sin importes muestra «No disponible» en vez de una estimación; PEY/fiado no se despachan cuando la desconexión ya se conoce.
  - Ventas: `Idempotency-Key` protege efectivo, PEY y fiado; las claves no ULID usan SHA-256 estable sin colisiones por puntuación; las claves ULID conservan el folio histórico. Se validan permisos de venta/fiado, cliente activo, límite y sobrepago.
  - PEY y reportes: una cuenta simulada no cruza a un proveedor real; se usa `pey_account_id`. `collectedCents` y la conciliación separan valor comercial de fondos cargados/verificados.
  - Identidad: cambio de tienda compatible con cookie + CSRF y bearer, respuesta `tenant`, logout de empleados y bloqueo de tenants suspendidos/cerrados. Invitaciones de empleados y staff se consumen de forma atómica bajo escritura serializada.
  - Compras/analítica: discrepancias acumuladas incluso con recepciones awaiting, bloqueo tras cancelación, reembolsos limitados/idempotentes y costos sólo para estados finales. Leases SQLite validan emisión, expiración y futuro máximo de 30 s.
  - Catálogo: una referencia de orden de compra devuelve 409 controlado al borrar.
  - Landing: interés anónimo durable y deduplicado, cuerpo/campos/rate limit acotados, sin promesa de contacto, consentimiento simulado, código QR decorativo, enlace de exportación muerto ni afirmación «sin comisión».
  - Documentación: runtimes y migraciones 001–006 actualizados; el migrador SQLite→PostgreSQL queda etiquetado como legacy-core, no como corte completo.
- **Compatibilidad:** `commercialTotalCents` se agrega sin retirar `totalCents`; las métricas CoDi agregan campos explícitos de fondos. Reembolsos aceptan `Idempotency-Key` u `operationKey`. La landing crea `landing_interest` de forma aditiva; analítica agrega columnas/índice de idempotencia de reembolsos. No se cambió `apply_payment`.
- **Evidencia:**
  - `PATH="$PWD/.venv/bin:$PATH" ABARPAY_LOAD_DOTENV=0 ./scripts/verificar.sh` → Gitleaks sin hallazgos (212 commits), **384 passed, 20 skipped**, **16 passed**, `VERIFICAR: OK`.
  - `.venv/bin/python -m pytest -q scripts/tests` → **33 passed**.
  - `cd android && ./gradlew testDebugUnitTest assembleRelease --no-daemon --console=plain` → **BUILD SUCCESSFUL**; reporte XML **184 tests, 0 failures/errors/skipped**.
  - `git diff --check` sin errores.
- **Límites de la evidencia:** los 20 skips requieren PostgreSQL `abarpay_dev` accesible; CI contempla PostgreSQL para aislamiento. No hubo despliegue, llamadas reales a PEY, SMS, prueba física, verificación de publicación/firma del APK ni prueba de restauración. El runtime PostgreSQL sigue sin paridad con la demo y Render sigue siendo SQLite de demostración.
