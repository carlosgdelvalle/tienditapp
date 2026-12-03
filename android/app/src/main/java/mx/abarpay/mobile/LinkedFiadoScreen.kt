package mx.abarpay.mobile

import android.content.Context
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.UUID

@Composable
internal fun LinkedFiadoScreen(
    api: EmployeeApi,
    baseUrl: String,
    tenantId: String,
    storeName: String,
    actor: String,
    onClose: () -> Unit,
    legacyEmployee: Boolean = false,
    journalOverride: LinkedWorkspaceJournal? = null,
) {
    val path = "/api/mobile/$tenantId/fiado/customers"
    val context = LocalContext.current
    val prefs = remember(context) { context.getSharedPreferences("abarpay_employee_work", Context.MODE_PRIVATE) }
    val legacyKey = "$baseUrl:$tenantId:fiado"
    val journal = remember(context, baseUrl, tenantId, actor, journalOverride) {
        journalOverride ?: LinkedWorkspaceJournal(context, baseUrl, tenantId, actor, "fiado")
    }
    var storageError by remember(journal) { mutableStateOf(false) }
    var pending by remember(journal) { mutableStateOf<JSONObject?>(null) }
    val scope = rememberCoroutineScope()
    var rows by remember { mutableStateOf(emptyList<JSONObject>()) }
    var selected by remember { mutableStateOf<JSONObject?>(null) }
    var detail by remember { mutableStateOf<JSONObject?>(null) }
    var amount by remember { mutableStateOf("") }
    var note by remember { mutableStateOf("") }
    var payment by remember { mutableStateOf(true) }
    var settle by remember { mutableStateOf(false) }
    var method by remember { mutableStateOf<String?>(null) }
    var search by remember { mutableStateOf("") }
    var shown by remember { mutableStateOf(40) }
    var progress by remember { mutableStateOf("") }
    var notice by remember { mutableStateOf("") }
    var error by remember { mutableStateOf(false) }

    fun run(message: String, work: suspend () -> Unit) {
        if (progress.isNotEmpty()) return
        progress = message
        notice = ""
        error = false
        scope.launch {
            try {
                work()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                if (failure is ApiFailure && failure.code in setOf(401, 403)) {
                    rows = emptyList()
                    selected = null
                    detail = null
                }
                notice = (failure as? ApiFailure)?.message ?: "No se pudo confirmar. Revisa tu conexión."
                error = true
            } finally {
                progress = ""
            }
        }
    }

    suspend fun refreshData() {
        val id = selected?.getString("id")
        if (id == null) rows = api.request(path).getJSONArray("items").objects()
        else detail = api.request("$path/$id")
    }

    suspend fun clearAttempt(attempt: JSONObject) {
        withContext(Dispatchers.IO) {
            if (attempt.getString("url").startsWith("/api/employee/")) {
                check(prefs.edit().remove(legacyKey).commit())
            } else {
                journal.write("payment", JSONObject())
            }
        }
        pending = null
    }

    fun record(body: JSONObject?, endpoint: String?) = run("Guardando…") {
        val attempt = pending ?: JSONObject().put("url", checkNotNull(endpoint))
            .put("key", UUID.randomUUID().toString()).put("body", checkNotNull(body))
        if (pending == null) {
            withContext(Dispatchers.IO) { journal.write("payment", attempt) }
            pending = attempt
        }
        try {
            api.request(attempt.getString("url"), attempt.getJSONObject("body"), attempt.getString("key"))
        } catch (failure: ApiFailure) {
            if (failure.code in setOf(400, 404, 409, 422)) {
                clearAttempt(attempt)
                if (failure.code == 409) {
                    detail = null
                    if (settle) amount = ""
                    settle = false
                    try {
                        refreshData()
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (_: Exception) {
                        // Keep the original conflict visible and require a fresh balance.
                    }
                }
            }
            throw failure
        }
        clearAttempt(attempt)
        amount = ""
        note = ""
        settle = false
        method = null
        detail = null
        notice = if (attempt.getJSONObject("body").optBoolean("settleBalance")) "Saldo liquidado."
            else if (attempt.getJSONObject("body").optString("kind") == "payment") "Abono registrado."
            else "Cargo registrado."
        try {
            refreshData()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            notice += " Actualiza para consultar el saldo."
        }
    }

    LaunchedEffect(journal) {
        run("Cargando…") {
            try {
                pending = withContext(Dispatchers.IO) {
                    journal.read("payment")?.takeIf { it.has("key") }
                        ?: if (legacyEmployee) prefs.getString(legacyKey, null)?.let(::JSONObject) else null
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                storageError = true
            }
            if (!storageError && pending == null) refreshData()
        }
    }
    BackHandler { if (progress.isEmpty()) onClose() }
    EmployeeLayout {
        Text("Fiado", style = MaterialTheme.typography.headlineSmall)
        Text(storeName)
        val item = selected
        if (notice.isNotBlank()) Text(notice,
            color = if (error) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface)
        if (storageError) {
            Text("No se pudo leer el registro guardado en este celular.", color = MaterialTheme.colorScheme.error)
        } else if (pending != null) {
            Text("Hay un registro por confirmar. Consulta el resultado antes de volver a registrar.")
            Button(onClick = { record(null, null) }, enabled = progress.isEmpty()) { Text("Confirmar registro pendiente") }
        } else if (item == null) {
            if (progress.isEmpty() && rows.isEmpty() && !error) {
                Text("Todavía no hay clientes de fiado.")
            }
            if (rows.isNotEmpty()) {
                OutlinedTextField(
                    value = search, onValueChange = { search = it; shown = 40 }, singleLine = true,
                    label = { Text("Buscar cliente") }, modifier = Modifier.fillMaxWidth(),
                )
            }
            val matches = rows.filter { it.getString("name").contains(search.trim(), ignoreCase = true) }
            if (rows.isNotEmpty() && matches.isEmpty()) Text("No hay clientes con ese nombre.")
            matches.take(shown).forEach { row ->
                OutlinedButton(
                    onClick = {
                        selected = row
                        amount = ""
                        note = ""
                        payment = true
                        settle = false
                        method = null
                        run("Consultando saldo…") { refreshData() }
                    },
                    enabled = progress.isEmpty(),
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(row.getString("name")) }
            }
            if (matches.size > shown) OutlinedButton(onClick = { shown += 40 }) { Text("Ver más clientes") }
            OutlinedButton(onClick = { run("Actualizando…") { refreshData() } }, enabled = progress.isEmpty()) {
                Text("Actualizar")
            }
        } else {
            Text(item.getString("name"), style = MaterialTheme.typography.titleMedium)
            val balance = detail?.getLong("balanceCents")
            if (balance == null) {
                OutlinedButton(onClick = { run("Consultando saldo…") { refreshData() } }, enabled = progress.isEmpty()) {
                    Text("Consultar saldo")
                }
            } else {
                Text("Saldo pendiente " + money(balance))
                val idle = progress.isEmpty()
                FilterChip(selected = payment && !settle, onClick = { payment = true; settle = false }, enabled = idle,
                    label = { Text("Abono parcial") })
                FilterChip(selected = settle, onClick = { payment = true; settle = true },
                    enabled = idle && balance in 1..Int.MAX_VALUE.toLong(),
                    label = { Text("Liquidar saldo") })
                FilterChip(selected = !payment, onClick = { payment = false; settle = false }, enabled = idle,
                    label = { Text("Cargo manual") })
                if (payment && balance > 0) {
                    Text("Método de pago")
                    FilterChip(selected = method == "cash", onClick = { method = "cash" }, enabled = idle,
                        label = { Text("Efectivo") })
                    FilterChip(selected = method == "transfer", onClick = { method = "transfer" }, enabled = idle,
                        label = { Text("Transferencia") })
                    if (method == "cash") Text("El efectivo se registra en el turno abierto de Caja.")
                }
                if (payment && balance <= 0L) {
                    Text("El cliente no tiene saldo pendiente.")
                } else {
                    if (!settle) {
                        OutlinedTextField(
                            value = amount, onValueChange = { amount = it }, singleLine = true,
                            enabled = idle, label = { Text("Importe en pesos") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                            modifier = Modifier.fillMaxWidth().testTag("fiado-importe"),
                        )
                    } else {
                        Text("Importe a liquidar: " + money(balance))
                    }
                    OutlinedTextField(
                        value = note, onValueChange = { note = it.take(200) }, singleLine = true,
                        enabled = idle, label = { Text(if (payment) "Concepto (opcional)" else "Concepto") },
                        modifier = Modifier.fillMaxWidth(),
                    )
                    val cents = (if (settle) balance else parseCashCents(amount))
                        ?.takeIf { it in 1..Int.MAX_VALUE.toLong() && (!payment || it <= balance) }
                    val label = when {
                        settle -> "Confirmar liquidación"
                        payment -> "Registrar abono"
                        else -> "Registrar cargo"
                    }
                    Button(
                        enabled = idle && cents != null && (if (payment) method != null else note.isNotBlank()),
                        onClick = {
                            val body = JSONObject().put("amountCents", cents)
                                .put("kind", if (payment) "payment" else "charge")
                                .put("note", note.trim().ifBlank { if (settle) "Liquidación de saldo" else "Abono a fiado" })
                            if (payment) body.put("paymentMethod", method).put("settleBalance", settle)
                            record(body, "$path/${item.getString("id")}/entries")
                        },
                        modifier = Modifier.fillMaxWidth().testTag("fiado-confirmar"),
                    ) { Text(label) }
                }
            }
            OutlinedButton(onClick = { selected = null; detail = null; notice = "" }, enabled = progress.isEmpty()) {
                Text("Volver a la lista")
            }
        }
        if (progress.isNotEmpty()) {
            Text(progress)
            LinearProgressIndicator(Modifier.fillMaxWidth())
        }
        OutlinedButton(onClick = onClose, enabled = progress.isEmpty()) {
            Text(if (legacyEmployee) "Volver a mi turno" else "Volver")
        }
    }
}
