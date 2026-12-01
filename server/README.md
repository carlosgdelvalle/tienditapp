# Abarpay · backend y consolas

El repositorio contiene **dos entry points FastAPI distintos**. `ABARPAY_RUNTIME=production` no cambia la base de `server.main:app`: el runtime debe seleccionarse explícitamente.

| Runtime | Uso y alcance |
| --- | --- |
| `server.main:app` | Demo pública mono-tienda con SQLite, identidad/PIN simulados, efectivo, PEY, fiado, inventario, compras, reportes, outbox, consolas y landing. Es la configuración actual de Render. |
| `server.runtime:create_production_app --factory` | Vertical slice PostgreSQL con identidad verificada, membresías, RLS, catálogo, caja online/offline, inventario/fiado/gastos, consola del comercio y consola interna `/platform` para el equipo Abarpay. No incluye PEY/webhooks, compras, analítica ni landing. |

## Arranque de la demo

Desde la raíz, con el entorno virtual y dependencias instalados:

```bash
ABARPAY_LOAD_DOTENV=1 ABARPAY_DB=server/data/abarpay.db MODO_DEMO=true \
  .venv/bin/python -m uvicorn server.main:app --host 0.0.0.0 --port 8000
```

El `.env` no se lee salvo `ABARPAY_LOAD_DOTENV=1`. Variables principales: `PEY_API_KEY`, `PEY_WEBHOOK_SECRET`, `MODO_DEMO`, `OWNER_PIN`, `ABARPAY_DB`, `PEY_DEMO_CHARGE_CENTS`, `PEY_TIMEOUT_SECONDS`, `PEY_EXPIRATION_SECONDS` y `ABARPAY_TZ`.

Una base nueva crea tienda y dueño, sin catálogo; `SEED_CATALOG=true` habilita el catálogo ficticio de desarrollo. La base activa de Render vive en `/var/data/abarpay.db`; las bases locales son sólo de desarrollo.

- Consola demo: `http://127.0.0.1:8000/console`.
- Landing pre-launch: `http://127.0.0.1:8000/`.
- Salud: `GET /api/health`.
- Contratos: [`../docs/v1-contract.md`](../docs/v1-contract.md), [`../docs/v2-contract.md`](../docs/v2-contract.md) y [`../docs/produccion/contracts/`](../docs/produccion/contracts/).

La consola SQLite usa PIN compartido y `X-Owner-Pin`; los headers de empleado/plataforma son SIMULADOS. Ninguno es autenticación para datos reales.

## Runtime PostgreSQL

Aplicar `migrations/001_schema.sql` y las migraciones 003 a 012 en orden como propietario del esquema. La 002 solo carga el conjunto de pruebas. Proporcionar un DSN de servicio restringido:

```bash
ABARPAY_RUNTIME=production MODO_DEMO=false ABARPAY_PG_DSN='<dsn>' \
  .venv/bin/python -m uvicorn server.runtime:create_production_app --factory \
  --host 0.0.0.0 --port 8000
```

El arranque falla cerrado si faltan RLS/roles o si el principal es inseguro. La identidad exige teléfono/dispositivo configurado o un emisor OIDC. Cambiar Render a este comando sin plan de paridad y migración retiraría funciones de la demo.

`scripts/migrate_sqlite_to_pg.py` es un migrador **legacy-core**, no una migración completa del demo actual: omite campos nuevos de fiado, compras, caja, outbox y otros estados. No usarlo para corte productivo sin extenderlo y ensayar conciliación en una copia aislada.

## Reglas de dinero, reintentos y stock

- Dinero entero en centavos; cantidades en miliunidades. Precios y totales salen del catálogo del servidor.
- `totalCents` es el valor comercial. En demo PEY, `chargedCents` normalmente es 1; “Cobrado” y la conciliación de fondos usan el cargo verificado, no el total comercial.
- `Idempotency-Key` protege efectivo, PEY y fiado. La misma operación no repite venta, QR, deuda, pago ni stock; otra carga con la misma clave devuelve 409.
- Efectivo: `paid_cash`, cambio y stock en una transacción. Fiado: `credit`, cargo y stock; se validan permisos, cliente activo, límite y sobrepagos.
- PEY nace `pending` y sólo `apply_payment` en SQLite o `apply_payment_pg` en PostgreSQL lo marca `paid_pey` tras webhook firmado o conciliación con importe exacto. Un pago extra o distinto queda registrado sin aplicar.
- Cuentas bancarias simuladas/locales nunca se envían a un cliente PEY real. El proveedor recibe `pey_account_id`; la pareja explícitamente SIMULADA conserva fixtures locales.
- Offline valida `issuedAt <= occurredAt <= min(expiresAt, servidor + 30 s)` y acepta la sincronización tardía de operaciones realizadas durante el lease.
- Compras conserva discrepancias acumuladas por recepciones previas y bloquea aprobaciones de órdenes canceladas.
- Reembolsos de Control validan importe restante e idempotencia; el total comercial y los fondos CoDi son métricas separadas.

## Webhook PEY

`POST /webhooks/pey` verifica Standard Webhooks (`webhook-id`, `webhook-timestamp`, `webhook-signature`) con HMAC-SHA256, tolerancia de reloj y deduplicación. Acepta el payload plano observado en PEY y el formato anidado. Un QR desconocido no inventa ventas; un monto distinto deja `por_conciliar`.

No hay scheduler de conciliación: ocurre al consultar una venta o al cancelar con `pendingOnly=true`. Si la creación del QR expira antes de conocer `qrId`, la revisión manual sigue siendo necesaria. Cancelar no revoca el QR bancario ni reembolsa.

## Landing pre-launch

El interés es anónimo, durable en el motor del runtime y marcado SIMULADO; no recoge contacto, no promete seguimiento y no representa alta, consentimiento ni ingreso. El endpoint limita cuerpo, campos y ritmo por proceso, y deduplica reintentos. La participación en datos y los códigos de acceso no se simulan como si existieran.

## Pruebas

```bash
ABARPAY_LOAD_DOTENV=0 .venv/bin/python -m pytest -q server/tests
./scripts/verificar.sh
cd ../android && ./gradlew testDebugUnitTest assembleRelease
```

Verificación del árbol actual: **404 backend passed, 0 skipped** contra PostgreSQL 17 en Apple Containers; **184 Android passed** y `assembleRelease` aprobado. La guía reproducible está en [`../docs/despliegue-apple-containers.md`](../docs/despliegue-apple-containers.md). CI también contempla PostgreSQL para aislamiento. `FakePey` está marcado SIMULADO y ninguna prueba realiza pagos reales.

## Límites conocidos

- La demo pública no es una frontera de seguridad ni debe contener datos reales.
- El runtime PostgreSQL no tiene paridad funcional con la demo.
- La imagen del QR no se persiste en SQLite; un reintento conserva venta/QR id pero puede requerir consulta para recuperar presentación.
- Cancelar una venta pagada repone stock pero no devuelve dinero automáticamente.
- SMTP, recordatorios, analítica/agregados y varios proveedores tienen componentes SIMULADOS o no conectados a workers de producción.
- Las pruebas físicas de dos cajas, accesibilidad, restauración/rollback y actualización del APK con outbox siguen siendo criterios de aceptación separados.
