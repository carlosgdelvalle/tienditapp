# Abarpay para Android

App Kotlin + Jetpack Compose para Android 8.0/API 26 o posterior. Versión actual **1.2.3 / code 15**, target/compile SDK 35 y JVM 17. Dinero en centavos y cantidades en miliunidades (`1000 = 1 unidad`). No ejecuta Python, no contiene claves de PEY y no llama directamente a PEY.

## Dos integraciones, no intercambiables

1. **POS demo SQLite:** consume la API v1 de `server.main:app`, una sola tienda e identidad simulada con `X-Employee-Id`. Release apunta a `BuildConfig.DEMO_SERVER` en Render. Este acceso no es autenticación de producción.
2. **Caja de dueño/equipo PostgreSQL:** se habilita al compilar con `OWNER_API_BASE_URL`. Añade acceso por teléfono/dispositivo, aprobación QR de consola, membresías y caja offline con identidad verificada. La URL queda vacía por defecto y no apunta a la demo SQLite.

La configuración de una integración no convierte la otra en producción ni cambia sus reglas de negocio.

## Flujos principales

- **Inicio y cobro:** catálogo con búsqueda/categorías, botones, texto, dictado con `RecognizerIntent`, CameraX + ML Kit y código manual. El carrito y el borrador sobreviven el cierre del proceso; el servidor vuelve a calcular precios y totales.
- **Efectivo:** `POST /api/sales` con `paymentMethod:"cash"`, efectivo recibido, total esperado y versión de catálogo cuando aplica. Una clave de operación estable protege reintentos y recuperación. Nunca llama a PEY.
- **Efectivo offline:** finaliza localmente sólo con autorización/catálogo vigente, conserva venta y outbox de forma atómica y muestra **pendiente de sincronizar** hasta recibir el ACK del servidor. Un 409 definitivo no se convierte en venta offline al reabrir.
- **PEY/CoDi:** requiere conexión. El servidor crea el QR; la app consulta cada 3 segundos y sólo muestra éxito con `paid_pey`. Conserva `por_conciliar`, `failed`, `canceled` y `expired`; permite cancelar cobros pendientes. Una respuesta incompleta muestra importe **No disponible**, nunca sustituye una estimación local.
- **Fiado:** requiere conexión y permiso. Alta/selección de cliente, cargos, saldo, abonos parciales, liquidación e historial.
- **Inventario y catálogo:** consulta, ajustes y conteo por voz; el dueño puede crear/editar/borrar items según las referencias existentes. Los servicios pueden no llevar existencias.
- **Equipo:** invitaciones por enlace/QR, apodo, permisos y revocación. La variante PostgreSQL agrega enrolamiento del teléfono del empleado.
- **Otros:** gastos con dictado, tareas, comprobantes imagen/PDF, reportes, soporte y consolas web servidas por el backend.
- **Simulación:** `DemoRepository` funciona sin red ni dinero. El QR simulado no sirve para pagar y la confirmación se etiqueta SIMULADA.

## Contrato y dinero

Contrato base en [`../docs/v1-contract.md`](../docs/v1-contract.md), extensiones en [`../docs/v2-contract.md`](../docs/v2-contract.md) y contratos de producción en [`../docs/produccion/contracts/`](../docs/produccion/contracts/).

El móvil envía productos, cantidades, método, empleado y, cuando aplica, efectivo recibido, cliente, `Idempotency-Key`, `expectedTotalCents` y `catalogVersion`. Estos dos últimos son cotizaciones para validación, **no precios autoritativos**: el servidor conserva la autoridad sobre catálogo, total, cambio, pagos e inventario.

Estados PEY: `pending`, `paid_pey`, `por_conciliar`, `failed`, `canceled`, `expired`. Efectivo: `paid_cash`; fiado: `credit`. En el POS clásico, `offlineEventId` distingue localmente un efectivo pendiente de ACK sin cambiar el contrato público de venta.

## Compilar y probar

Requisitos: JDK 17/21, Android SDK Platform 35, Build Tools 35.0.0, Gradle 8.13, AGP 8.11.1 y Kotlin 2.1.21.

```sh
cd android
./gradlew testDebugUnitTest assembleRelease
```

La verificación actual contiene **184 pruebas Gradle**: dominio, JSON, reintentos, respuestas PEY incompletas, recuperación tras cierre, 409 de stock, ACK offline, permisos, compras/ventas y flujos Compose. No realizan pagos reales ni llamadas a PEY. [`scripts/test-core.sh`](scripts/test-core.sh) ejecuta además el subconjunto JVM ligero.

- Debug: `app/build/outputs/apk/debug/app-debug.apk`, paquete `mx.abarpay.mobile.dev`.
- Release: `app/build/outputs/apk/release/app-release.apk`, paquete `mx.abarpay.mobile`.
- La firma release se configura sólo si existe el archivo local documentado en `app/build.gradle.kts`. Compilar release no equivale a publicar un APK piloto con firma, hash y procedencia verificados.

## Límites y aceptación pendiente

- El POS demo sigue siendo mono-tienda y sin autenticación real; sus headers y PIN no son fronteras de seguridad.
- Si una creación queda incierta, la app conserva el bloqueo y la referencia en vez de reintentar a ciegas. La recuperación debe usar el mismo identificador de operación.
- Robolectric no sustituye cámara, voz, TalkBack, texto al 200 %, reinicio físico, dos cajas independientes ni cambios reales de conectividad. Esos recorridos permanecen en [`../docs/produccion/pruebas-samsung.md`](../docs/produccion/pruebas-samsung.md).
- No hay publicación automática del APK ni prueba de actualización con outbox pendiente en esta verificación local.
