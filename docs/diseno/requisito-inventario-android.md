# Inventario Android · Requisito de producto

Propuesta para revisión · 1 de diciembre de 2026

Base revisada: `58219a1`. Este documento define el comportamiento objetivo y sus pruebas de aceptación. Los datos y umbrales del piloto son propuestas.

## Objetivo

Que la persona que atiende o repone pueda encontrar un producto, saber qué existencias puede confiar y registrar lo que vio en el estante en pocos pasos. Que el dueño pueda decidir qué reponer y explicar una diferencia de inventario sin reconstruir la jornada a partir de mensajes o tickets. Durante todo el proceso, **Cobrar** sigue siendo un acceso directo e independiente.

La primera pantalla responde **«¿Qué necesita atención hoy?»**. La ficha responde **«¿Cuánto hay y por qué cambió?»**. El flujo de conteo responde **«¿Cuánto vi y qué falta por confirmar?»**.

## Necesidad y personas

| Persona | Trabajo durante el turno | Criterio de diseño |
| --- | --- | --- |
| Dueño o encargado | Detectar faltantes, decidir reposición, corregir diferencias y revisar quién movió el stock | Un resumen que lleve a productos concretos. El historial explica el cambio con motivo, fecha y responsable. |
| Empleado autorizado | Consultar una presentación, contar mientras repone, anotar merma o preparar una recepción | Identificación rápida, botones grandes, cantidades en la unidad del producto y posibilidad de retomar la tarea. |
| Persona que solo cobra | Resolver si queda una presentación y seguir con la venta | La disponibilidad del catálogo de Cobrar basta para el turno. El acceso a Inventario y sus acciones depende del permiso. |

La tiendita o miscelánea es el escenario principal. Papelerías, mercerías y tlapalerías son escenarios para probar el manejo de variantes, piezas pequeñas, granel o unidades mixtas. Los tiempos, la frecuencia de conteo y el trabajo con conectividad irregular son hipótesis de uso para validar en campo. La interfaz admite tienda operada por una sola persona y turnos compartidos con dos teléfonos.

## Punto de partida

| Evidencia en la rama | Implicación para el requisito |
| --- | --- |
| Android muestra una lista perezosa filtrada por nombre, acciones de ajuste inmediato y confirmación de conteo por voz. [Pantalla actual](../../android/app/src/main/java/mx/abarpay/mobile/Screens.kt) | Conservar búsqueda, lista perezosa y revisión de voz. Retirar los ajustes de escritura directa de cada fila y separar observación de entrada o salida. |
| `/inventory` devuelve existencias y último movimiento. `/set` fija el total y `/adjust` aplica un delta. Android envía los renglones del conteo por voz en llamadas sucesivas y omite el cero. [Contrato actual](../v2-contract.md) · [ViewModel](../../android/app/src/main/java/mx/abarpay/mobile/ShopViewModel.kt) · [Rutas](../../server/main.py) | Guardar un cero explícito, proteger contra conteos desactualizados e informar el resultado por renglón si una operación se interrumpe. Estos son cambios de comportamiento, no solo de presentación. |
| El catálogo permite productos, servicios y platillos sin seguimiento. El contrato v2 calcula el valor a precio de venta. [Modelo actual](../../android/app/src/main/java/mx/abarpay/mobile/Domain.kt) · [Contrato actual](../v2-contract.md) | Tratar los artículos sin seguimiento como tales y evitar mezclar valor a precio de venta, costo y existencias físicas. |
| El diseño de producción contempla discrepancias, compras y recepciones pendientes de aprobación. Hay rutas de recepción en el servidor de demo del repositorio. [Diseño de producción](../produccion/05-caja-offline-e-inventario.md) · [Rutas de compras](../../server/routes_purchasing.py) | Reutilizar esos contratos cuando estén disponibles. Verificar capacidades de cada entorno antes de exponer recepción o conciliación en Android. |

## Recorrido de un turno

1. **Al abrir**, el encargado entra en «Por reponer», reconoce los artículos agotados y arma la lista de lo que hace falta. Cada indicador lleva a su lista.
2. **Frente al estante**, el empleado busca o escanea una presentación. Puede consultar sus existencias o empezar un conteo. Elige «Contar» y apunta el total físico. Si ya está revisando un anaquel, agrega varios artículos a la misma ronda.
3. **Al recibir mercancía**, registra cuánto llegó. Los productos esperados, realmente recibidos y aprobados tienen estados distintos. Una entrega parcial deja visible lo que falta.
4. **Si encuentra una diferencia**, comprueba la presentación y el motivo. Una rotura se registra como salida por merma. Un conteo indica el total observado. Un conflicto entre teléfonos se revisa con las existencias actuales.
5. **Al entregar el turno**, el encargado consulta pendientes e historial por producto, persona y fecha. El siguiente turno puede retomar los borradores permitidos y distinguir lo ya guardado.

## Requisitos del módulo

| ID | Capacidad | Comportamiento requerido |
| --- | --- | --- |
| INV-01 | Resumen accionable | Inventario abre con «Agotados», «Por reponer» y «Por revisar». Cada indicador cuenta productos distintos de la tienda y abre el filtro correspondiente. Agotados = saldo confirmado cero. Por reponer = saldo positivo hasta el mínimo configurado, incluido el mínimo. Por revisar = saldo negativo heredado o discrepancia abierta. Una discrepancia puede coexistir con una alerta de disponibilidad. Mostrar cuándo se actualizó el saldo y si hay cambios locales pendientes. |
| INV-02 | Buscar y recorrer | Búsqueda por nombre, alias y código de barras, con variante y unidad visibles. Ignorar mayúsculas, acentos y espacios accidentales al buscar por texto. Filtrar por estado y categoría, con orden alfabético estable e identificación inequívoca si hay dos presentaciones parecidas. La lista conserva búsqueda, filtros y posición al volver de la ficha. Distinguir catálogo vacío de búsqueda sin coincidencias. |
| INV-03 | Ficha del producto | Mostrar nombre, presentación, unidad, existencias confirmadas, mínimo y última actualización. El precio vigente queda como referencia secundaria. Distinguir los movimientos confirmados, los pendientes de sincronizar y los pendientes de aprobar. Las acciones explícitas son «Contar», «Registrar entrada» y «Registrar salida» cuando aplican. Historial con fecha, responsable, motivo, cantidad firmada y referencia de venta, recepción o corrección si existe. El historial se ordena de más reciente a más antiguo. |
| INV-04 | Conteo en una ronda | Permitir contar un artículo o varios por búsqueda o escaneo. Un escaneo selecciona la presentación. Escanearla otra vez vuelve a su renglón. Capturar el total observado, incluido cero. Un campo vacío significa pendiente. Unidades discretas aceptan enteros y granel acepta hasta tres decimales en la unidad base. La revisión muestra existencia usada como referencia, total contado y diferencia. Se puede corregir, quitar un renglón, cancelar o confirmar. Si hay un borrador, Inventario muestra «Continuar conteo» con el avance. El borrador sobrevive a una interrupción en el mismo teléfono y conserva tienda y autor. |
| INV-05 | Conteo por voz | Usar voz como captura opcional de un borrador. Mostrar y permitir editar producto y cantidad. Si no se reconoce la presentación o la cantidad, pedir que se elija o complete antes de aplicar ese renglón. Ante ruido, permiso de micrófono denegado o servicio indisponible, ofrecer captura manual en la misma ronda sin perder lo ya anotado. |
| INV-06 | Entradas y salidas | La entrada suma lo recibido. La salida resta merma, daño, caducidad u otra salida con motivo. El conteo fija un total observado y registra su diferencia. Pedir cantidad, unidad y motivo según operación. En operaciones manuales, usar cantidad positiva para el movimiento y un total no negativo para el conteo. Si una salida superaría el stock actual, mostrar la existencia y ofrecer volver a contar o revisar. La confirmación muestra el efecto antes de escribir. |
| INV-07 | Reposición | El dueño puede definir un mínimo por producto en su unidad base y revisar una lista de reposición agrupable por categoría. Las cantidades de compra sugeridas, si se agregan, deben venir de un objetivo definido y mostrado; la primera entrega puede funcionar solo con existencias y mínimo. El empleado autorizado puede consultar la lista. |
| INV-08 | Recepción vinculada | Cuando la tienda tenga compras habilitadas, elegir pedido y capturar recibido por renglón, incluidos faltantes y parciales. Un exceso se presenta al dueño para decisión según las reglas de compras. «Pendiente de aprobación» no suma al saldo confirmado. La aprobación registra entrada, cantidad y referencia una sola vez, y actualiza lo pendiente del pedido. Una entrada manual no duplica una recepción ya vinculada. Los costos son visibles solo para el dueño. |
| INV-09 | Permisos y colaboración | El dueño puede configurar mínimos y revisar o aprobar discrepancias y recepciones. El empleado con permiso de inventario consulta y registra conteos, ajustes autorizados y borradores de recepción. El empleado sin permiso conserva el flujo de Cobrar. Los permisos se validan en servidor en cada cambio; los borradores de otro perfil o tienda quedan separados. Una revocación impide confirmar aunque la pantalla ya esté abierta. |
| INV-10 | Conexión y conflictos | Con conexión, confirmar únicamente al recibir acuse del servidor. Sin conexión, mostrar último saldo conocido y permitir guardar un borrador. Al reconectar, verificar permisos y vigencia; el conteo absoluto compara la revisión de inventario de cada producto y detiene el renglón si el stock cambió. Mostrar cantidad observada, existencia actual y la opción de volver a contar o que el responsable resuelva con motivo. No reintentar un conteo absoluto contra stock nuevo sin revisión. |
| INV-11 | Historial y consistencia | Cada operación confirmada actualiza saldo y escribe su movimiento en la misma transacción. El mismo identificador de operación devuelve el resultado existente al reintentar. En lote, mostrar qué renglones quedaron guardados, pendientes o en conflicto y reintentar solo los pendientes con la misma identidad. Las correcciones son nuevos movimientos; el historial original permanece. Una venta asentada o un CoDi confirmado se conserva íntegro ante una discrepancia de inventario y se vincula a su revisión. |
| INV-12 | Escala, accesibilidad y datos | Mantener listas perezosas y paginación cuando el contrato lo requiera. Usar texto junto con el color para estados, controles de al menos 48 dp y etiquetas completas para TalkBack. A 200 % se permite desplazar, sin acciones cortadas ni campos que dependan de dos columnas. Los artículos sin control de existencias se identifican y se excluyen de alertas, conteos y reposición. Una unidad de compra solo se convierte si la equivalencia está definida para ese producto. |

### Criterios de aceptación

| Caso | Entrada o situación | Resultado comprobable |
| --- | --- | --- |
| A01 · Localizar, INV-01–03 | Catálogo con 2,000 artículos ficticios, nombres con acentos y variantes casi idénticas | Se identifica la presentación por búsqueda y por código. Tras volver de la ficha se conservan consulta, filtro y posición. Los artículos sin seguimiento no aparecen como agotados. |
| A02 · Contar, INV-04–06 | Existencias de 8 piezas, 2 kg y 5 piezas. Se cuentan 0, 1.250 kg y se deja el tercero sin capturar | La revisión muestra −8 piezas y −0.750 kg; el tercer renglón queda pendiente. Cancelar no modifica existencias. Confirmar actualiza solo los dos renglones explícitos y conserva su unidad. |
| A03 · Ronda interrumpida, INV-04–05 e INV-10 | Se dicta un producto ambiguo, se pierde la conexión y se cierra la app | Al volver aparece la ronda, su autor y los productos ya anotados. La ambigüedad se resuelve manualmente. El saldo oficial no cambia mientras el borrador está pendiente. |
| A04 · Operación equivocada, INV-03 y 06 | Con saldo 6, llegan 4 piezas y se rompe 1 | La entrada produce 10, la merma deja 9 y un conteo de 7 deja 7, con tres movimientos distintos. Una salida de 8 desde saldo 7 recibe rechazo y una opción clara de recuperación. |
| A05 · Reposición, INV-01 e INV-07 | El dueño configura mínimo 5. Saldos 0, 4, 5, 6 y −1, además de un artículo sin seguimiento | Indicadores 1 agotado, 2 por reponer y 1 por revisar, en ausencia de otras discrepancias. Cada recuento coincide con las filas del filtro. |
| A06 · Venta durante conteo, INV-10–11 | Dos teléfonos. A cuenta con saldo 6. B vende una pieza antes de que A confirme | La venta y su movimiento permanecen. A ve saldo actual 5, su conteo y el conflicto; no se sobrescribe el saldo. Repetir tras un timeout no duplica movimientos. |
| A07 · Lote interrumpido, INV-10–11 | Se guarda el primer renglón, el segundo tiene conflicto y se corta la respuesta | Al recuperar se identifica el ya guardado y su movimiento, el conflicto y los pendientes. Reintentar conserva la identidad de cada operación y no vuelve a aplicar el primero. |
| A08 · Recibir, INV-08 | Pedido de 12 piezas; llegan 8. El dueño aprueba y se repite la solicitud | Antes de aprobar, el saldo confirmado se conserva. Después aumenta 8 una sola vez. Se muestran 4 por recibir, con fecha y responsable, sin confundirlas con stock. |
| A09 · Revocación, INV-09 | Un empleado crea borrador y pierde el permiso antes de enviar | El servidor rechaza el cambio. La app indica qué pasó. Cobrar sigue disponible si ese permiso continúa vigente. |
| A10 · Accesibilidad, INV-02–05, INV-08 e INV-12 | Samsung Galaxy A16 al 100 % y 200 %, teclado abierto y TalkBack; conteo manual y por voz, filtro, conflicto y recepción | Se encuentran y se operan los controles. Se anuncian producto, unidad, estado y error. Confirmación y cancelación siguen accesibles. Los mensajes de estado no dependen del color. |
| A11 · Venta asentada con faltante, INV-10–11 | Un CoDi se confirma o llega la sincronización de un efectivo ya cobrado cuando otra terminal consumió la última unidad | La venta conserva importe, fecha y referencia. Se puede abrir la discrepancia vinculada desde Inventario. Repetir la confirmación o la sincronización conserva una sola venta y los efectos ya aplicados. |

## Entregas y criterio de éxito

1. **Inventario diario.** Resumen, búsqueda, ficha, historial, mínimos, conteo manual y de voz, entradas y salidas, borradores y protección contra conflicto. El alcance de un entorno se prueba de extremo a extremo antes de habilitar escrituras. Los estados y validaciones obligatorios nacen junto con la pantalla que los usa.
2. **Recepción.** Añadir el vínculo con pedido, aprobación y parciales en los entornos con contrato verificado. Probar el ciclo completo, incluida la recepción interrumpida. La pantalla diaria conserva su camino corto.
3. **Decisión de reposición avanzada.** Sugerencias calculadas por objetivo, costos y existencias por ubicación requieren datos y validación adicionales. Proveedores, órdenes e impuestos pertenecen a Compras. Reportes conserva valoración y comparativos; aquí se prioriza operar el stock.

Para el piloto, medir en el flujo actual y en el prototipo con las mismas tareas y un catálogo de prueba. Metas iniciales propuestas: mediana de **10 segundos** para localizar una presentación y leer su saldo, **30 segundos** para registrar y confirmar un conteo de un producto, y **90 %** de tareas sin ayuda para búsqueda, conteo y reposición. Medir también selecciones de presentación equivocada, abandonos y renglones recuperados después de una interrupción. **Cero escrituras duplicadas o sobrescrituras silenciosas** en los escenarios de aceptación. Los números de velocidad se ajustan con la línea base; las reglas de integridad se mantienen.

Validar con dueños y empleados de tiendita o miscelánea y contrastar al menos un negocio con variantes o unidades mixtas. Observar una ronda de conteo, una entrega parcial y una consulta en hora de venta. Confirmar palabras para distinguir «Contar», «Entrada» y «Salida» y quién puede aprobar cada excepción. Revisión de producto: Carlos. La validación de campo y las pruebas de operación son entregables de diseño y construcción posteriores.
