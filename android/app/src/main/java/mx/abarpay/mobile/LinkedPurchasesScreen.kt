package mx.abarpay.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

private val purchasingStatus = mapOf(
    "draft" to "Borrador", "issued" to "Emitido", "partial" to "Parcial", "received" to "Completo",
    "awaiting_approval" to "Pendiente de aprobación", "approved" to "Aprobada",
)

private data class PurchaseLine(val product: LinkedProduct, val quantity: String = "", val cost: String = "")

@Composable
internal fun LinkedPurchasesScreen(
    api: LinkedInventoryApi,
    journal: LinkedWorkspaceJournal,
    owner: Boolean,
    online: Boolean,
    onClose: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var orders by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var order by remember { mutableStateOf<JSONObject?>(null) }
    var pending by remember { mutableStateOf<JSONObject?>(null) }
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf("") }
    var locked by remember { mutableStateOf(false) }
    var creating by remember { mutableStateOf(false) }
    var receiptOrderId by remember { mutableStateOf<String?>(null) }
    var receivingOrder by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    var products by remember { mutableStateOf<List<LinkedProduct>>(emptyList()) }
    var supplier by remember { mutableStateOf("") }
    var lines by remember { mutableStateOf<List<PurchaseLine>>(emptyList()) }
    var shipment by remember { mutableStateOf("") }
    var received by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var damaged by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var approval by remember { mutableStateOf<JSONObject?>(null) }
    var approvalReason by remember { mutableStateOf("") }

    fun run(action: suspend () -> Unit) {
        if (busy || !online || locked) return
        busy = true
        notice = ""
        scope.launch {
            try {
                action()
            } catch (failure: CancellationException) {
                throw failure
            } catch (failure: InventoryRequestFailure) {
                if (failure.status in 401..403) {
                    locked = true
                    order = null
                    orders = emptyList()
                }
                notice = failure.message.orEmpty()
            } catch (_: Exception) {
                notice = "No se pudo confirmar. Revisa la conexión y vuelve a intentar."
            } finally {
                busy = false
            }
        }
    }

    suspend fun refresh(selected: String? = null) {
        orders = api.request("/orders").getJSONArray("items").objects()
        order = selected?.let { api.request("/orders/$it") }
    }

    fun savePending(attempt: JSONObject?) {
        journal.write("purchase", JSONObject().put("attempt", attempt))
        pending = attempt
    }

    fun saveReceiptDraft(
        orderId: String?, reference: String, quantities: Map<String, String>,
        damagedQuantities: Map<String, String> = emptyMap(),
    ): Boolean =
        try {
            journal.write("receipt-draft", JSONObject().put("orderId", orderId)
                .put("shipment", reference).put("quantities", JSONObject(quantities))
                .put("damaged", JSONObject(damagedQuantities)))
            receiptOrderId = orderId
            shipment = reference
            received = quantities
            damaged = damagedQuantities
            true
        } catch (_: Exception) {
            notice = "No se pudo guardar el borrador de recepción."
            false
        }

    suspend fun send(path: String, data: JSONObject, attemptOrderId: String? = null) {
        val attempt = pending ?: JSONObject().put("path", path).put("body", data)
            .put("key", UUID.randomUUID().toString()).put("orderId", attemptOrderId)
        savePending(attempt)
        try {
            val response = api.request(attempt.getString("path"), body = attempt.getJSONObject("body"), key = attempt.getString("key"))
            if (attempt.getString("path").endsWith("/receipts")) {
                check(saveReceiptDraft(null, "", emptyMap()))
            }
            savePending(null)
            creating = false
            receivingOrder = false
            approval = null
            val selected = attempt.optString("orderId").ifBlank { null }
            refresh(selected ?: response.optString("id").ifBlank { null })
        } catch (failure: InventoryRequestFailure) {
            if (failure.status in setOf(400, 404, 409, 422)) savePending(null)
            throw failure
        }
    }

    LaunchedEffect(journal) {
        try {
            pending = journal.read("purchase")?.optJSONObject("attempt")
            journal.read("receipt-draft")?.let { draft ->
                receiptOrderId = draft.optString("orderId").ifBlank { null }
                shipment = draft.optString("shipment")
                val quantities = draft.getJSONObject("quantities")
                received = quantities.keys().asSequence().associateWith(quantities::getString)
                damaged = draft.optJSONObject("damaged")?.let { entries ->
                    entries.keys().asSequence().associateWith(entries::getString)
                }.orEmpty()
            }
        } catch (_: Exception) {
            locked = true
            notice = "No se pudo recuperar la operación de compras guardada."
        }
        run { refresh(receiptOrderId) }
    }
    LaunchedEffect(query, creating, online) {
        if (!creating || !online || query.isBlank() || locked) {
            products = emptyList()
            return@LaunchedEffect
        }
        delay(220)
        try {
            products = api.request(query = mapOf("q" to query, "limit" to "20"))
                .getJSONArray("items").objects().map(LinkedProduct::from).filter { it.tracked }
        } catch (failure: CancellationException) {
            throw failure
        } catch (_: Exception) {
            products = emptyList()
        }
    }

    fun back() {
        if (busy) return
        if (!online || locked) {
            onClose()
            return
        }
        when {
            creating -> creating = false
            receivingOrder -> receivingOrder = false
            order != null -> run { refresh() }
            else -> onClose()
        }
    }
    BackHandler(onBack = ::back)

    val selected = order
    val selectedId = selected?.getString("id").orEmpty()
    val details = selected?.optJSONArray("items")?.objects().orEmpty()
    val open = selected?.optString("status") in setOf("issued", "partial")

    Column(Modifier.fillMaxSize().safeDrawingPadding().imePadding().padding(horizontal = 16.dp)) {
        TextButton(onClick = ::back, enabled = !busy) { Text("Volver") }
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (notice.isNotBlank()) Text(notice)
        if (locked) return
        if (pending != null) {
            Text("Operación pendiente de confirmación.")
            Button(onClick = { run { send("", JSONObject()) } }, enabled = online && !busy) { Text("Consultar o reintentar") }
        }
        LazyColumn(verticalArrangement = Arrangement.spacedBy(12.dp), contentPadding = PaddingValues(bottom = 20.dp)) {
            when {
                creating -> {
                    item {
                        Title("Nuevo pedido")
                        OutlinedTextField(supplier, { supplier = it.take(120) }, label = { Text("Proveedor") },
                            modifier = Modifier.fillMaxWidth(), singleLine = true)
                        OutlinedTextField(query, { query = it.take(120) }, label = { Text("Buscar producto") },
                            modifier = Modifier.fillMaxWidth(), singleLine = true)
                    }
                    items(products, key = { "search-" + it.id }) { product ->
                        LinkedInventoryProductRow(product, enabled = !busy && lines.none { it.product.id == product.id }) {
                            lines += PurchaseLine(product)
                            query = ""
                        }
                    }
                    items(lines, key = { "order-" + it.product.id }) { line ->
                        Panel {
                            SectionLabel(line.product.name)
                            InventoryPurchaseQuantity(line.quantity, line.product.unit) { quantity ->
                                lines = lines.map { if (it.product.id == line.product.id) it.copy(quantity = quantity) else it }
                            }
                            OutlinedTextField(line.cost, { cost ->
                                lines = lines.map { if (it.product.id == line.product.id) it.copy(cost = cost.take(15)) else it }
                            }, label = { Text("Costo unitario en pesos (opcional)") }, modifier = Modifier.fillMaxWidth(),
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal))
                            TextButton(onClick = { lines = lines.filterNot { it.product.id == line.product.id } }) {
                                Text("Quitar producto")
                            }
                        }
                    }
                    item {
                        val valid = supplier.isNotBlank() && lines.isNotEmpty() && lines.all {
                            (inventoryQuantity(it.quantity, it.product.unit) ?: 0) > 0 &&
                                (it.cost.isBlank() || (parseCashCents(it.cost) ?: -1) in 0..Int.MAX_VALUE.toLong())
                        }
                        Button(onClick = {
                            run {
                                val payload = JSONObject().put("supplier", supplier).put("lines", JSONArray(lines.map {
                                    JSONObject().put("productId", it.product.id)
                                        .put("quantityMilli", inventoryQuantity(it.quantity, it.product.unit))
                                        .put("unitCostCents", parseCashCents(it.cost) ?: JSONObject.NULL)
                                }))
                                send("/orders", payload)
                            }
                        }, enabled = valid && !busy && online && pending == null) { Text("Guardar pedido") }
                    }
                }
                receivingOrder -> {
                    item {
                        Title("Registrar recepción")
                        OutlinedTextField(shipment, { saveReceiptDraft(selectedId, it.take(120), received, damaged) }, label = { Text("Folio de la entrega") },
                            modifier = Modifier.fillMaxWidth(), singleLine = true)
                        MutedText("Incluye las unidades dañadas en el total entregado.")
                    }
                    items(details, key = { it.getString("productId") }) { line ->
                        val id = line.getString("productId")
                        Panel {
                            SectionLabel(line.getString("name"))
                            MutedText("Por recibir: " + qtyText(line.getInt("pendingMilli"), line.getString("unit")))
                            InventoryPurchaseQuantity(received[id].orEmpty(), line.getString("unit"), "Entregadas") {
                                saveReceiptDraft(selectedId, shipment, received + (id to it), damaged)
                            }
                            InventoryPurchaseQuantity(damaged[id].orEmpty(), line.getString("unit"), "Dañadas") {
                                saveReceiptDraft(selectedId, shipment, received, damaged + (id to it))
                            }
                            val delivered = receiptQuantity(received[id].orEmpty(), line.getString("unit"))
                            val rejected = receiptQuantity(damaged[id].orEmpty(), line.getString("unit"))
                            if (delivered != null && rejected != null) {
                                if (rejected > delivered) {
                                    Text("Las unidades dañadas superan las entregadas.", color = MaterialTheme.colorScheme.error)
                                } else if (delivered > 0) {
                                    MutedText("En buen estado: " + qtyText(delivered - rejected, line.getString("unit")))
                                }
                            }
                        }
                    }
                    item {
                        val valid = details.all {
                            val id = it.getString("productId")
                            val unit = it.getString("unit")
                            val delivered = receiptQuantity(received[id].orEmpty(), unit)
                            val rejected = receiptQuantity(damaged[id].orEmpty(), unit)
                            delivered != null && rejected != null && rejected <= delivered
                        }
                        val recorded = details.mapNotNull { line ->
                            val id = line.getString("productId")
                            inventoryQuantity(received[id].orEmpty(), line.getString("unit"))?.takeIf { it > 0 }?.let {
                                JSONObject().put("productId", id).put("quantityMilli", it)
                                    .put("damagedMilli", receiptQuantity(damaged[id].orEmpty(), line.getString("unit")))
                            }
                        }
                        Button(onClick = {
                            run { send("/orders/$selectedId/receipts", JSONObject().put("shipmentRef", shipment)
                                .put("lines", JSONArray(recorded)), selectedId) }
                        }, enabled = valid && recorded.isNotEmpty() && shipment.isNotBlank() && !busy &&
                            online && pending == null) { Text("Enviar a aprobación") }
                    }
                }
                selected != null -> {
                    item {
                        Title(selected.getString("supplier"))
                        Text(purchasingStatus[selected.getString("status")].orEmpty())
                        if (owner && selected.optString("status") == "draft") Button(onClick = {
                            run {
                                api.request("/orders/$selectedId/issue", body = JSONObject())
                                refresh(selectedId)
                            }
                        }, enabled = !busy && online && pending == null) { Text("Emitir pedido") }
                        if (open) Button(onClick = {
                            if (receiptOrderId == selectedId || saveReceiptDraft(selectedId, "", emptyMap())) receivingOrder = true
                        }, enabled = !busy && online && pending == null && (receiptOrderId == null || receiptOrderId == selectedId)) {
                            Text(if (receiptOrderId == selectedId) "Continuar recepción" else "Registrar recepción")
                        }
                        if (receiptOrderId == selectedId && pending == null) TextButton(onClick = {
                            saveReceiptDraft(null, "", emptyMap())
                        }, enabled = !busy) { Text("Descartar borrador de recepción") }
                        if (receiptOrderId != null && receiptOrderId != selectedId) {
                            MutedText("Tienes una recepción en borrador en otro pedido.")
                        }
                    }
                    items(details, key = { it.getString("productId") }) { line ->
                        val unit = line.getString("unit")
                        Panel {
                            SectionLabel(line.getString("name"))
                            Text("Pedido: " + qtyText(line.getInt("orderedMilli"), unit))
                            Text("Aceptado: " + qtyText(line.getInt("receivedMilli"), unit))
                            val damagedQuantity = line.optInt("damagedMilli")
                            if (damagedQuantity > 0) Text("Dañado: " + qtyText(damagedQuantity, unit))
                            Text("Por recibir: " + qtyText(line.getInt("pendingMilli"), unit))
                            if (owner && !line.isNull("unitCostCents")) MutedText("Costo unitario: " + money(line.getLong("unitCostCents")))
                        }
                    }
                    item { SectionLabel("Historial de recepciones") }
                    items(selected.optJSONArray("receipts")?.objects().orEmpty(), key = { it.getString("id") }) { receipt ->
                        Panel {
                            Text("Entrega " + receipt.optString("shipmentRef"))
                            Text(purchasingStatus[receipt.getString("status")].orEmpty())
                            MutedText(fiadoDateText(receipt.getDouble("createdAt")) + " · " +
                                receipt.optString("actor").takeUnless { it == "null" }.orEmpty())
                            if (!receipt.isNull("approvedAt")) MutedText(
                                "Aprobada " + fiadoDateText(receipt.getDouble("approvedAt")) + " · " +
                                    receipt.optString("approver").takeUnless { it == "null" }.orEmpty(),
                            )
                            receipt.optJSONArray("lines")?.objects()?.forEach { line ->
                                val product = details.find { it.getString("productId") == line.getString("productId") }
                                if (product != null) {
                                    val unit = product.getString("unit")
                                    val delivered = line.getInt("quantityMilli")
                                    Text(product.getString("name") + " · " + qtyText(delivered, unit) + " entregadas")
                                    Text(qtyText(line.optInt("damagedMilli"), unit) + " dañadas · " +
                                        qtyText(line.optInt("acceptedMilli", delivered), unit) + " en buen estado")
                                }
                            }
                            if (!receipt.isNull("excessReason")) MutedText("Excedente: " + receipt.getString("excessReason"))
                            if (owner && receipt.optString("status") == "awaiting_approval") Button(onClick = {
                                approvalReason = ""
                                approval = receipt
                            }, enabled = online && !busy && pending == null) { Text("Revisar y aprobar") }
                        }
                    }
                }
                else -> {
                    item {
                        Title("Compras y recepción")
                        if (owner) Button(onClick = {
                            supplier = ""
                            lines = emptyList()
                            query = ""
                            creating = true
                        }, enabled = !busy && online && pending == null) { Text("Nuevo pedido") }
                        if (orders.isEmpty()) MutedText("Todavía no hay pedidos.")
                    }
                    items(orders, key = { it.getString("id") }) { item ->
                        OutlinedCard(onClick = { run { refresh(item.getString("id")) } },
                            enabled = online && !busy && pending == null, modifier = Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(12.dp)) {
                                Text(item.getString("supplier"))
                                MutedText(purchasingStatus[item.getString("status")].orEmpty())
                            }
                        }
                    }
                }
            }
        }
    }

    approval?.let { receipt ->
        val excess = receipt.optJSONArray("lines")?.objects().orEmpty().any { line ->
            val ordered = details.find { it.getString("productId") == line.getString("productId") }
            val accepted = line.optInt("acceptedMilli", line.getInt("quantityMilli"))
            ordered != null && accepted > ordered.getInt("pendingMilli")
        }
        AlertDialog(onDismissRequest = { if (!busy) approval = null }, title = { Text("Aprobar recepción") },
            text = {
                Column {
                    Text("Al aprobar se actualizarán las existencias confirmadas.")
                    OutlinedTextField(approvalReason, { approvalReason = it.take(180) },
                        label = { Text(if (excess) "Motivo del excedente" else "Motivo si hay excedente") },
                        modifier = Modifier.fillMaxWidth())
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    run { send("/receipts/${receipt.getString("id")}/approve",
                        JSONObject().put("excessReason", approvalReason), selectedId) }
                }, enabled = (!excess || approvalReason.isNotBlank()) && !busy && online && pending == null) { Text("Aprobar") }
            }, dismissButton = { TextButton(onClick = { approval = null }, enabled = !busy) { Text("Cancelar") } })
    }
}

@Composable
private fun InventoryPurchaseQuantity(quantity: String, unit: String, label: String = "Cantidad", onChange: (String) -> Unit) {
    OutlinedTextField(quantity, { onChange(it.take(12)) }, label = { Text(label + " · " + unitLabel(unit)) },
        modifier = Modifier.fillMaxWidth(), singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal))
}

private fun receiptQuantity(value: String, unit: String): Int? =
    if (value.isBlank()) 0 else inventoryQuantity(value, unit)
