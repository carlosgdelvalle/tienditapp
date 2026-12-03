package mx.abarpay.mobile

import android.app.Activity
import android.content.Intent
import android.speech.RecognizerIntent
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.text.Normalizer
import java.util.UUID

private val inventoryFilters = mapOf("all" to "Todos", "out" to "Agotados", "low" to "Por reponer", "review" to "Por revisar")

private fun String.stockSearchKey(): String = Normalizer.normalize(trim().lowercase(), Normalizer.Form.NFD)
    .replace(Regex("\\p{M}+"), "").replace(Regex("\\s+"), " ")

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun LinkedInventoryScreen(
    auth: OwnerAuth,
    baseUrl: String,
    tenantId: String,
    storeName: String,
    actorId: String,
    owner: Boolean,
    onClose: () -> Unit,
) {
    val context = LocalContext.current
    val api = remember(baseUrl, tenantId, actorId) { LinkedInventoryApi(baseUrl, tenantId, auth, actorId) }
    val journal = remember(baseUrl, tenantId, actorId) { LinkedWorkspaceJournal(context, baseUrl, tenantId, actorId, "inventory") }
    val scope = rememberCoroutineScope()
    val connected = cashNetworkAvailable()
    var online by remember { mutableStateOf(false) }
    var initialized by remember { mutableStateOf(false) }
    var denied by remember { mutableStateOf(false) }
    var products by remember { mutableStateOf<List<LinkedProduct>>(emptyList()) }
    var cached by remember { mutableStateOf<Map<String, LinkedProduct>>(emptyMap()) }
    var counts by remember { mutableStateOf(JSONObject()) }
    var categories by remember { mutableStateOf<List<String>>(emptyList()) }
    var snapshotAt by remember { mutableDoubleStateOf(0.0) }
    var total by remember { mutableIntStateOf(0) }
    var nextOffset by remember { mutableIntStateOf(0) }
    var receiving by remember { mutableStateOf(false) }
    var query by rememberSaveable { mutableStateOf("") }
    var category by rememberSaveable { mutableStateOf("") }
    var filter by rememberSaveable { mutableStateOf("all") }
    var view by rememberSaveable { mutableStateOf("browse") }
    var historyProductId by remember { mutableStateOf("") }
    var selectedId by rememberSaveable { mutableStateOf("") }
    var detail by remember { mutableStateOf<LinkedProduct?>(null) }
    var history by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var hasMoreHistory by remember { mutableStateOf(false) }
    var round by remember { mutableStateOf<List<InventoryLine>>(emptyList()) }
    var scanning by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf("") }
    var minimum by rememberSaveable { mutableStateOf<String?>(null) }
    var reviewId by rememberSaveable { mutableStateOf<String?>(null) }
    var reviewReason by rememberSaveable { mutableStateOf("") }
    var reviewMovement by rememberSaveable { mutableStateOf<String?>(null) }
    val scroll = rememberLazyListState()

    fun deniedAccess() {
        denied = true
        online = false
        products = emptyList()
        detail = null
        history = emptyList()
        notice = "Actualiza tu acceso a la tienda."
    }

    fun run(action: suspend () -> Unit) {
        if (busy || denied) return
        busy = true
        notice = ""
        scope.launch {
            try {
                action()
            } catch (failure: CancellationException) {
                throw failure
            } catch (failure: InventoryRequestFailure) {
                if (failure.status in 401..403) deniedAccess() else notice = failure.message.orEmpty()
            } catch (_: java.io.IOException) {
                online = false
                notice = "Sin conexión. Revisa las operaciones pendientes cuando vuelva la señal."
            } catch (_: Exception) {
                notice = "No se pudo guardar o cargar esta operación."
            } finally {
                busy = false
            }
        }
    }

    suspend fun saveCache() = withContext(Dispatchers.IO) {
        journal.write("catalog", JSONObject()
            .put("products", JSONArray(cached.values.map(LinkedProduct::json)))
            .put("counts", counts).put("categories", JSONArray(categories)).put("snapshotAt", snapshotAt))
    }

    suspend fun fetch(offset: Int = 0) {
        val selection = Triple(query, category, filter)
        val result = api.request(query = mapOf("q" to selection.first, "category" to selection.second,
            "status" to selection.third, "offset" to offset.toString()))
        if (selection != Triple(query, category, filter)) return
        val page = result.getJSONArray("items").objects().map(LinkedProduct::from)
        products = if (offset == 0) page else (products + page).distinctBy { it.id }
        total = result.getInt("total")
        nextOffset = offset + page.size
        counts = result.getJSONObject("counts")
        val names = result.getJSONArray("categories")
        categories = List(names.length()) { names.getString(it) }
        receiving = result.optBoolean("receiving")
        cached = cached + page.associateBy { it.id }
        snapshotAt = System.currentTimeMillis() / 1000.0
        online = true
        denied = false
        saveCache()
    }

    suspend fun loadHistory(id: String, append: Boolean) {
        val result = api.request("/products/$id/history", mapOf("offset" to if (append) history.size.toString() else "0"))
        if (selectedId != id) return
        historyProductId = id
        history = (if (append) history else emptyList()) + result.getJSONArray("items").objects()
        hasMoreHistory = result.getBoolean("hasMore")
    }

    suspend fun showDetail(id: String) {
        selectedId = id
        detail = cached[id]
        view = "detail"
        history = emptyList()
        hasMoreHistory = false
        if (connected && online) {
            val product = LinkedProduct.from(api.request("/products/$id"))
            detail = product
            cached = cached + (id to product)
            saveCache()
            loadHistory(id, false)
        }
    }

    fun saveRound(lines: List<InventoryLine>) {
        journal.write("round", JSONObject().put("lines", JSONArray(lines.map(InventoryLine::json))))
        round = lines
    }

    fun editRound(lines: List<InventoryLine>) {
        try {
            saveRound(lines)
        } catch (_: Exception) {
            notice = "No se pudo conservar el borrador. Intenta de nuevo."
        }
    }

    fun addToRound(product: LinkedProduct, kind: String = "count") {
        if (!product.tracked) {
            notice = "Este artículo no lleva inventario."
            return
        }
        if (round.none { it.product.id == product.id && it.kind == kind }) {
            editRound(round + InventoryLine(product, kind = kind))
        }
        view = "round"
    }

    suspend fun submit(line: InventoryLine) {
        // Persist before network I/O. A lost acknowledgement can replay only this payload.
        val payload = if (line.state == InventoryLineState.UNCONFIRMED) {
            line.outcome ?: line.payload().apply { remove("unit") }
        } else line.payload()
        val attempt = line.copy(state = InventoryLineState.UNCONFIRMED, outcome = payload)
        saveRound(round.map { if (it.key == line.key) attempt else it })
        val completed = try {
            val result = api.request("/products/${line.product.id}/operations", body = payload, key = line.key)
            val current = line.product.copy(stock = result.getInt("stockMilli"), revision = result.getLong("stockRevision"))
            // Replays describe the original operation. The follow-up read supplies the current stock.
            attempt.copy(product = current, state = InventoryLineState.SAVED, outcome = result)
        } catch (failure: InventoryRequestFailure) {
            if (failure.status >= 500 || failure.status in 401..403) throw failure
            attempt.copy(
                state = if (failure.outcome.optString("code") == "STALE_STOCK") InventoryLineState.CONFLICT
                else InventoryLineState.REJECTED,
                outcome = failure.outcome,
            )
        }
        saveRound(round.map { if (it.key == line.key) completed else it })
    }

    fun submitRound() = run {
        check(connected && online)
        round.filter { it.ready || it.state == InventoryLineState.UNCONFIRMED }.forEach { submit(it) }
        fetch()
    }

    val voice = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { response ->
        val text = response.data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()
        if (response.resultCode == Activity.RESULT_OK && !text.isNullOrBlank()) run {
            val recognized = api.request("/voice", body = JSONObject().put("text", text))
            var updated = round
            recognized.getJSONArray("items").objects().forEach { item ->
                val id = item.getString("productId")
                val product = LinkedProduct.from(api.request("/products/$id"))
                val existing = updated.lastOrNull { it.product.id == id && it.kind == "count" }
                if (existing == null) {
                    val value = if (item.isNull("qtyMilli")) "" else qtyInputText(item.getInt("qtyMilli"))
                    updated = updated + InventoryLine(product, quantity = value)
                } else if (existing.state == InventoryLineState.DRAFT && !item.isNull("qtyMilli")) {
                    updated = updated.map { if (it.key == existing.key) it.copy(quantity = qtyInputText(item.getInt("qtyMilli"))) else it }
                }
            }
            saveRound(updated)
            notice = recognized.optString("note").takeUnless { it == "null" }.orEmpty()
            view = "round"
        }
    }

    LaunchedEffect(journal) {
        try {
            withContext(Dispatchers.IO) {
                journal.read("catalog")?.let { data ->
                    cached = data.getJSONArray("products").objects().map(LinkedProduct::from).associateBy { it.id }
                    counts = data.getJSONObject("counts")
                    val names = data.getJSONArray("categories")
                    categories = List(names.length()) { names.getString(it) }
                    snapshotAt = data.optDouble("snapshotAt", 0.0)
                }
                round = journal.read("round")?.getJSONArray("lines")?.objects()?.map(InventoryLine::from).orEmpty()
            }
            if (selectedId.isNotEmpty()) detail = cached[selectedId]
        } catch (_: IllegalStateException) {
            notice = "No se pudo recuperar el inventario de este teléfono."
        } catch (_: Exception) {
            notice = "No se pudo leer el borrador de inventario."
        }
        initialized = true
    }
    LaunchedEffect(initialized, connected, query, category, filter) {
        if (!initialized) return@LaunchedEffect
        if (!connected) {
            online = false
            return@LaunchedEffect
        }
        delay(230)
        loading = true
        try {
            fetch()
            if (view == "detail" && selectedId.isNotEmpty() && historyProductId != selectedId) {
                showDetail(selectedId)
            }
        } catch (failure: CancellationException) {
            throw failure
        } catch (failure: InventoryRequestFailure) {
            if (failure.status in 401..403 || failure.status == 404) deniedAccess()
            else notice = failure.message.orEmpty()
        } catch (_: Exception) {
            online = false
            notice = "No pudimos actualizar el inventario."
        } finally {
            loading = false
        }
    }

    fun back() {
        if (busy) return
        when {
            scanning -> scanning = false
            view == "browse" -> onClose()
            else -> view = "browse"
        }
    }
    BackHandler(onBack = ::back)

    if (scanning) {
        ContinuousScannerScreen(
            onResult = { code ->
                scanning = false
                val roundScan = view == "round"
                run {
                    val product = LinkedProduct.from(api.request("/barcode", mapOf("code" to code)))
                    if (roundScan) addToRound(product) else showDetail(product.id)
                }
            },
            onClose = { scanning = false },
            instruction = if (view == "round") "Acerca el código para elegir qué contar"
            else "Acerca el código para abrir la ficha",
            returnLabel = "Toca la X para volver a Inventario",
        )
        return
    }
    if (view == "purchases" && receiving && !denied) {
        LinkedPurchasesScreen(api, journal, owner, online, onClose = { view = "browse"; run { fetch() } })
        return
    }

    val visible = if (online) products else cached.values.filter { p ->
        (query.isBlank() || (listOf(p.name) + p.aliases).any { it.stockSearchKey().contains(query.stockSearchKey()) }) &&
            (category.isEmpty() || p.category == category) && when (filter) {
                "out" -> p.tracked && p.stock == 0
                "low" -> p.tracked && p.stock in 1..p.minimum
                "review" -> p.tracked && p.review
                else -> true
            }
    }.sortedWith(compareBy<LinkedProduct> { it.name.stockSearchKey() }.thenBy { it.id })
    val ready = round.count { it.ready || it.state == InventoryLineState.UNCONFIRMED }
    val listState = rememberLazyListState()
    val current = detail

    Column(Modifier.fillMaxSize().safeDrawingPadding().imePadding().padding(horizontal = 16.dp)) {
        TextButton(onClick = ::back, enabled = !busy) { Text(if (view == "browse") "Volver" else "Volver a inventario") }
        if (busy || loading) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (notice.isNotBlank()) Text(notice, style = MaterialTheme.typography.bodyMedium)
        if (denied) {
            OutlinedButton(onClick = { denied = false; run { fetch() } }) { Text("Actualizar acceso") }
            return
        }

        if (view == "browse") {
            LazyColumn(state = scroll, verticalArrangement = Arrangement.spacedBy(10.dp),
                contentPadding = PaddingValues(bottom = 20.dp)) {
                item {
                    Title("Inventario")
                    MutedText(storeName)
                    if (snapshotAt > 0.0) MutedText(
                        (if (online) "Actualizado: " else "Último saldo conocido: ") + fiadoDateText(snapshotAt),
                    )
                    if (initialized && !online && cached.isNotEmpty()) {
                        MutedText("Disponible sin conexión: productos consultados en este teléfono.")
                    }
                }
                item {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        inventoryFilters.filterKeys { it != "all" }.forEach { (key, label) ->
                            FilterChip(selected = filter == key, onClick = {
                                filter = if (filter == key) "all" else key
                                scope.launch { scroll.scrollToItem(0) }
                            }, label = { Text("${counts.optInt(key)} $label") }, modifier = Modifier.testTag("inventory-$key"))
                        }
                    }
                }
                item {
                    OutlinedTextField(query, { query = it.take(160) }, Modifier.fillMaxWidth().testTag("inventory-search"),
                        label = { Text("Buscar producto o código") }, singleLine = true)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        TextButton(onClick = { scanning = true }, enabled = online) { Text("Escanear código") }
                        TextButton(onClick = { run { fetch() } }, enabled = connected && !busy) { Text("Actualizar") }
                        if (receiving) TextButton(onClick = { view = "purchases" }, enabled = online) {
                            Text("Compras y recepción")
                        }
                    }
                }
                if (categories.isNotEmpty()) item {
                    var categoryMenu by remember { mutableStateOf(false) }
                    TextButton(onClick = { categoryMenu = true }) { Text(category.ifBlank { "Todas las categorías" }) }
                    DropdownMenu(expanded = categoryMenu, onDismissRequest = { categoryMenu = false }) {
                        (listOf("") + categories).forEach { value ->
                            DropdownMenuItem(text = { Text(value.ifBlank { "Todas las categorías" }) }, onClick = {
                                category = value
                                categoryMenu = false
                            })
                        }
                    }
                }
                if (round.isNotEmpty()) item {
                    Button(onClick = { view = "round" }) { Text("Continuar conteo · ${round.count { it.state == InventoryLineState.SAVED }}/${round.size} guardados") }
                }
                if (visible.isEmpty() && initialized && !loading) item {
                    MutedText(if (query.isBlank() && filter == "all" && category.isBlank()) "No hay productos disponibles."
                        else "No encontramos productos con esta búsqueda o filtro.")
                }
                items(visible, key = { it.id }) { product ->
                    LinkedInventoryProductRow(product, enabled = !busy) { run { showDetail(product.id) } }
                }
                if (online && nextOffset < total) item {
                    TextButton(onClick = { run { fetch(nextOffset) } }, enabled = !busy && !loading) { Text("Ver más") }
                }
            }
        } else if (view == "detail" && current != null) {
            LazyColumn(state = listState, verticalArrangement = Arrangement.spacedBy(12.dp),
                contentPadding = PaddingValues(bottom = 20.dp)) {
                item {
                    Title(current.name)
                    if (current.category.isNotBlank()) MutedText(current.category)
                    if (current.tracked) {
                        SectionLabel("${qtyText(current.stock, current.unit)} · existencia confirmada")
                        MutedText("Mínimo: ${qtyText(current.minimum, current.unit)}")
                    } else MutedText("Sin seguimiento de existencias")
                    MutedText(money(current.price))
                    if (current.updatedAt > 0) MutedText("Último movimiento: ${fiadoDateText(current.updatedAt)}")
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (current.tracked) {
                            Button(onClick = { addToRound(current) }, enabled = !busy, modifier = Modifier.testTag("inventory-count")) {
                                Text("Contar")
                            }
                            OutlinedButton(onClick = { addToRound(current, "entry") }, enabled = !busy) { Text("Registrar entrada") }
                            OutlinedButton(onClick = { addToRound(current, "exit") }, enabled = !busy) { Text("Registrar salida") }
                            if (owner && online) TextButton(onClick = { minimum = qtyInputText(current.minimum) }) { Text("Editar mínimo") }
                        }
                    }
                }
                items(current.cases, key = { it.getString("id") }) { entry ->
                    Panel {
                        val resolved = !entry.isNull("resolvedAt")
                        SectionLabel(if (resolved) "Diferencia revisada" else "Por revisar")
                        if (resolved) {
                            Text(entry.optString("resolutionReason"))
                            MutedText(fiadoDateText(entry.getDouble("resolvedAt")) + " · " +
                                entry.optString("resolver").takeUnless { it == "null" }.orEmpty())
                            if (!entry.isNull("resolutionMovementId")) {
                                MutedText("Conteo " + entry.getString("resolutionMovementId"))
                            }
                        }
                        if (!entry.isNull("observedMilli")) Text("Se contó " + qtyText(entry.getInt("observedMilli"), current.unit))
                        if (!entry.isNull("saleId")) Text("Venta " + entry.getString("saleId"))
                        if (!entry.isNull("movementId")) MutedText("Movimiento " + entry.getString("movementId"))
                        if (!resolved && owner && online) TextButton(onClick = {
                            reviewId = entry.getString("id")
                            reviewReason = ""
                            reviewMovement = null
                        }) { Text("Revisar diferencia") }
                    }
                }
                item {
                    SectionLabel("Historial")
                    if (history.isEmpty()) MutedText(if (online) "Sin movimientos." else "Disponible al conectar.")
                }
                items(history, key = { it.getString("id") }) { movement ->
                    Panel {
                        Text(movement.getString("reason") + " · " + qtyText(movement.getInt("deltaMilli"), current.unit))
                        MutedText(fiadoDateText(movement.getDouble("createdAt")) + " · " +
                            movement.optString("actor").takeUnless { it.isBlank() || it == "null" }.orEmpty())
                        listOf("saleId" to "Venta", "receiptId" to "Recepción").forEach { (key, label) ->
                            if (!movement.isNull(key)) MutedText("$label " + movement.getString(key))
                        }
                    }
                }
                if (hasMoreHistory) item {
                    TextButton(onClick = { run { loadHistory(current.id, true) } }, enabled = online && !busy) { Text("Ver más movimientos") }
                }
            }
        } else if (view == "round") {
            LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 20.dp)) {
                item {
                    Title("Conteo y ajustes")
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        TextButton(onClick = { view = "browse" }, enabled = !busy) { Text("Buscar otro producto") }
                        TextButton(onClick = { scanning = true }, enabled = online && !busy) { Text("Escanear producto") }
                        TextButton(onClick = {
                            try {
                                voice.launch(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                                    .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                                    .putExtra(RecognizerIntent.EXTRA_LANGUAGE, "es-MX"))
                            } catch (_: android.content.ActivityNotFoundException) {
                                notice = "Puedes capturar el conteo a mano."
                            }
                        }, enabled = online && !busy) { Text("Contar por voz") }
                    }
                    if (round.isEmpty()) MutedText("Agrega un producto para continuar.")
                }
                items(round, key = { it.key }) { line ->
                    InventoryRoundLine(line, busy,
                        onEdit = { edited -> editRound(round.map { if (it.key == line.key) edited else it }) },
                        onRemove = { editRound(round.filterNot { it.key == line.key }) },
                        onRecount = {
                            run {
                                val fresh = LinkedProduct.from(api.request("/products/${line.product.id}"))
                                if (!fresh.tracked) {
                                    notice = "Este producto ya no lleva inventario."
                                } else {
                                    saveRound(round.map {
                                        if (it.key == line.key) InventoryLine(fresh, kind = line.kind, reason = line.reason) else it
                                    })
                                }
                            }
                        }, online = online)
                }
                item {
                    Button(onClick = ::submitRound, modifier = Modifier.testTag("inventory-confirm"),
                        enabled = ready > 0 && online && !busy) { Text("Confirmar $ready") }
                    if (round.any { it.state == InventoryLineState.SAVED || it.state == InventoryLineState.REJECTED }) {
                        TextButton(onClick = {
                            editRound(round.filterNot { it.state in setOf(InventoryLineState.SAVED, InventoryLineState.REJECTED) })
                        }, enabled = !busy) { Text("Limpiar líneas terminadas") }
                    }
                }
            }
        } else if (initialized) {
            MutedText("Abre el producto desde el directorio.")
        }
    }

    minimum?.let { value ->
        if (current != null) AlertDialog(
            onDismissRequest = { minimum = null },
            title = { Text("Mínimo de reposición") },
            text = {
                OutlinedTextField(value, { minimum = it }, label = { Text("Cantidad · " + unitLabel(current.unit)) },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), singleLine = true)
            },
            confirmButton = {
                val amount = inventoryQuantity(value, current.unit)
                TextButton(onClick = {
                    run {
                        api.request("/products/${current.id}/minimum", body = JSONObject().put("minimumMilli", amount))
                        minimum = null
                        showDetail(current.id)
                        fetch()
                    }
                }, enabled = amount != null && online && !busy) { Text("Guardar mínimo") }
            },
            dismissButton = { TextButton(onClick = { minimum = null }) { Text("Cancelar") } },
        )
    }
    reviewId?.let { id ->
        AlertDialog(
            onDismissRequest = { if (!busy) reviewId = null },
            title = { Text("Resolver diferencia") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    val caseTime = current?.cases?.find { it.optString("id") == id }?.optDouble("createdAt", 0.0) ?: 0.0
                    val recount = history.firstOrNull {
                        it.optString("reason").startsWith("Conteo") && it.optDouble("createdAt", 0.0) >= caseTime
                    }
                    if (recount != null) TextButton(onClick = {
                        reviewMovement = if (reviewMovement == null) recount.getString("id") else null
                    }) { Text(if (reviewMovement == null) "Vincular último conteo" else "Conteo vinculado") }
                    OutlinedTextField(reviewReason, { reviewReason = it.take(180) }, label = { Text("Motivo de la resolución") })
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    run {
                        api.request("/cases/$id/resolve", body = JSONObject().put("reason", reviewReason)
                            .put("movementId", reviewMovement ?: JSONObject.NULL), key = UUID.randomUUID().toString())
                        reviewId = null
                        showDetail(selectedId)
                        fetch()
                    }
                }, enabled = reviewReason.isNotBlank() && online && !busy) { Text("Confirmar resolución") }
            },
            dismissButton = { TextButton(onClick = { reviewId = null }, enabled = !busy) { Text("Cancelar") } },
        )
    }
}

@Composable
internal fun LinkedInventoryProductRow(product: LinkedProduct, enabled: Boolean = true, onClick: () -> Unit) {
    OutlinedCard(onClick = onClick, enabled = enabled, modifier = Modifier.fillMaxWidth().heightIn(min = 54.dp)) {
        Column(Modifier.padding(12.dp)) {
            Text(product.name, style = MaterialTheme.typography.titleMedium)
            MutedText(if (!product.tracked) "Sin seguimiento de existencias"
                else qtyText(product.stock, product.unit) + if (product.review) " · Por revisar" else "")
            if (product.category.isNotBlank()) MutedText(product.category)
        }
    }
}

@Composable
private fun InventoryRoundLine(
    line: InventoryLine, busy: Boolean, onEdit: (InventoryLine) -> Unit,
    onRemove: () -> Unit, onRecount: () -> Unit, online: Boolean,
) {
    Panel {
        SectionLabel(line.product.name)
        val operation = when (line.kind) { "entry" -> "Entrada"; "exit" -> "Salida"; else -> "Conteo físico" }
        Text(operation)
        MutedText("Referencia: " + qtyText(line.product.stock, line.product.unit))
        when (line.state) {
            InventoryLineState.DRAFT -> {
                OutlinedTextField(line.quantity, { onEdit(line.copy(quantity = it.take(12))) },
                    label = { Text("Cantidad · " + unitLabel(line.product.unit)) },
                    modifier = Modifier.fillMaxWidth().testTag("inventory-quantity"),
                    isError = line.quantity.isNotBlank() && line.milli == null,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), enabled = !busy, singleLine = true)
                if (line.kind == "entry") MutedText("Si esta entrega tiene pedido, regístrala en Compras y recepción.")
                if (line.kind != "count") OutlinedTextField(line.reason, { onEdit(line.copy(reason = it.take(180))) },
                    label = { Text("Motivo") }, enabled = !busy, modifier = Modifier.fillMaxWidth())
                line.milli?.let { quantity ->
                    val delta = when (line.kind) {
                        "entry" -> quantity.toLong()
                        "exit" -> -quantity.toLong()
                        else -> quantity.toLong() - line.product.stock
                    }
                    if (delta in Int.MIN_VALUE.toLong()..Int.MAX_VALUE.toLong()) Text(
                        "Cambio previsto: " + (if (delta > 0) "+" else "") + qtyText(delta.toInt(), line.product.unit),
                    )
                }
                TextButton(onClick = onRemove, enabled = !busy) { Text("Quitar renglón") }
            }
            InventoryLineState.SAVED -> Text("Guardado · " + qtyText(line.product.stock, line.product.unit))
            InventoryLineState.UNCONFIRMED -> Text("Pendiente de confirmación · " + line.quantity)
            InventoryLineState.CONFLICT, InventoryLineState.REJECTED -> {
                Text(if (line.state == InventoryLineState.CONFLICT) "La existencia cambió" else
                    line.outcome?.optString("message")?.ifBlank { null } ?: "El cambio requiere revisión")
                Text("Registraste: " + line.quantity)
                val current = line.outcome?.takeUnless { it.isNull("stockMilli") }?.optInt("stockMilli")
                if (current != null) Text("Existencia actual: " + qtyText(current, line.product.unit))
                TextButton(onClick = onRecount, enabled = !busy && online) { Text("Revisar y capturar de nuevo") }
            }
        }
    }
}
