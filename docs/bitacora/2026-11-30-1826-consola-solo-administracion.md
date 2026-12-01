# 2026-11-30 18:26 · La consola deja de ser una caja registradora

- **Qué cambió:** se retiró por completo `sale-form`, sus campos y su manejador JavaScript de `server/static/owner-console.html`. La consola del comercio ya no registra ventas: la operación de caja queda exclusivamente en Android.
- **Administración:** Inicio conserva KPI y ahora muestra **Ventas recientes** en modo lectura, con el texto «Las ventas se registran desde la app Android. Aquí sólo consultas el resultado.» El historial y las ventas recientes usan el mismo `saleRow` y `GET /api/sales`. Se eliminaron intentos pendientes, cotizaciones y botón `Registrar venta` del navegador.
- **Contrato preservado:** `POST /api/sales` permanece disponible para Android y el backend; no se retiró capacidad móvil ni se cambió la base.
- **Runbook:** `docs/produccion/pruebas-samsung.md` ahora exige registrar la venta en Android y usar la consola para catálogo, inventario e historial. `AGENTS.md` y `README.md` documentan explícitamente la separación.
- **Regresión:** `test_owner_console_layout.py` verifica ausencia de `sale-form`, `sale-product`, `record-sale`, `pendingSale` y del POST de venta en el HTML.
- **Evidencia:** **14 pruebas específicas** de layout/identidad/plataforma; **409 passed, 0 skipped** en toda la suite con PostgreSQL 17. En el contenedor, `sale-form` no existe, `recent-sales-items` sí existe y no hay desbordamiento horizontal. Lighthouse: **Accessibility 1.00, Best Practices 1.00, SEO 1.00**, sin hallazgos. `node --check` del script inline y `git diff --check` sin errores.
