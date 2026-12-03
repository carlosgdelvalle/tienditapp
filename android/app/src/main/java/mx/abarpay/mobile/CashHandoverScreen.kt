package mx.abarpay.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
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
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.util.UUID

@Composable
internal fun CashHandoverScreen(
    auth: OwnerAuth,
    baseUrl: String,
    store: OwnerStore,
    actorId: String,
    journal: OfflineCashJournal,
    hasPendingSales: Boolean,
    onClose: () -> Unit,
) {
    val api = remember(auth, baseUrl) { EmployeeApi(baseUrl, auth) }
    val path = "/api/mobile/${store.tenantId}/till"
    val scope = rememberCoroutineScope()
    val connected = cashNetworkAvailable()
    var state by remember(path, actorId) { mutableStateOf<TillJournalState?>(null) }
    var working by remember { mutableStateOf(false) }
    var fresh by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }
    var opening by remember { mutableStateOf("") }
    var cashCount by remember { mutableStateOf("") }
    var direction by remember { mutableStateOf("in") }
    var tender by remember { mutableStateOf("cash") }
    var amountText by remember { mutableStateOf("") }
    var reason by remember { mutableStateOf("") }
    var addMovement by remember { mutableStateOf(false) }

    suspend fun save(next: TillJournalState) {
        journal.saveTill(actorId, next)
        state = next
    }

    suspend fun refresh() {
        fresh = false
        val result = api.request(path)
        save(checkNotNull(state).copy(shift = result.optJSONObject("shift")))
        fresh = true
    }

    fun run(block: suspend () -> Unit) {
        if (working) return
        message = ""
        working = true
        scope.launch {
            try {
                block()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: ApiFailure) {
                message = failure.message.orEmpty()
            } catch (_: Exception) {
                message = "No se pudo confirmar el registro. Vuelve a intentarlo."
            } finally {
                working = false
            }
        }
    }

    suspend fun send(attempt: JSONObject) {
        val endpoint = attempt.getString("endpoint")
        val result = try {
            api.request(path + endpoint, attempt.getJSONObject("body"), attempt.getString("key"))
        } catch (failure: ApiFailure) {
            if (failure.code in setOf(400, 403, 404, 409, 422)) {
                save(checkNotNull(state).copy(pending = null))
                fresh = false
            }
            throw failure
        }
        val before = checkNotNull(state)
        val nextShift = if (result.has("shift")) result.optJSONObject("shift") else before.shift
        val delivered = nextShift?.optString("status") == "delivered"
        save(before.copy(
            shift = nextShift.takeUnless { delivered },
            pending = null,
            countDraft = if (endpoint.endsWith("/count")) null else before.countDraft,
        ))
        message = when {
            delivered -> "Turno entregado. El dueño puede revisarlo en la consola."
            endpoint.endsWith("/count") -> "Conteo guardado. Confirma la entrega."
            endpoint.endsWith("/movements") -> "Movimiento registrado."
            else -> "Turno abierto."
        }
        if (endpoint.endsWith("/movements")) {
            addMovement = false
            amountText = ""
            reason = ""
        }
        if (endpoint == "/open") opening = ""
        if (endpoint.endsWith("/count")) cashCount = ""
        // An idempotent replay can describe an earlier state. Refresh before
        // enabling another write.
        fresh = false
        try {
            refresh()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            message += " Actualiza el turno para continuar."
        }
    }

    fun submit(endpoint: String, body: JSONObject) = run {
        val attempt = JSONObject().put("endpoint", endpoint).put("body", body).put("key", UUID.randomUUID().toString())
        save(checkNotNull(state).copy(pending = attempt))
        send(attempt)
    }

    LaunchedEffect(path, actorId) {
        try {
            state = journal.readTill(actorId)
            cashCount = state?.countDraft?.optString("amount").orEmpty()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            message = "No se pudo abrir el conteo guardado. Conserva el registro y contacta a Abarpay."
        }
    }
    LaunchedEffect(connected, state != null) {
        if (!connected) fresh = false
        else if (state != null) run { refresh() }
    }

    BackHandler { if (!working) onClose() }
    val shift = state?.shift
    val shiftId = shift?.optString("id")
    val pending = state?.pending
    val draftShift = state?.countDraft?.optString("shiftId")
    val draftMismatch = draftShift != null && draftShift != shiftId
    val enabled = connected && fresh && !working
    Column(
        Modifier.fillMaxSize().safeDrawingPadding().imePadding().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Entrega de caja", style = MaterialTheme.typography.headlineSmall)
        Text(store.name, style = MaterialTheme.typography.titleMedium)
        if (!connected) Text("Sin conexión. Puedes guardar el conteo de este turno en el celular.")
        if (hasPendingSales) Text("Vuelve a Cobrar y sincroniza las ventas pendientes antes de confirmar el conteo.")
        when {
            state == null -> Unit
            pending != null -> {
                Text("Hay un registro sin confirmar.")
                val endpoint = pending.optString("endpoint")
                val waitsForSales = hasPendingSales && (endpoint.endsWith("/count") || endpoint.endsWith("/deliver"))
                Button(onClick = { run { send(pending) } }, enabled = connected && !working && !waitsForSales) {
                    Text("Confirmar registro pendiente")
                }
            }
            draftMismatch -> {
                Text("Hay un conteo guardado de otro turno. Comprueba el turno antes de continuar.")
                OutlinedButton(onClick = {
                    run {
                        save(checkNotNull(state).copy(countDraft = null))
                        cashCount = ""
                    }
                }, enabled = !working) { Text("Descartar conteo anterior") }
            }
            shiftId == null -> {
                Text("Sin turno abierto")
                MoneyField(opening, { opening = it }, "Fondo inicial en pesos")
                val cents = tillAmount(opening)
                Button(onClick = { submit("/open", JSONObject().put("openingFloatCents", cents)) },
                    enabled = enabled && cents != null) { Text("Abrir turno") }
            }
            shift?.optString("status") == "counted" -> {
                Text("Conteo registrado")
                Button(onClick = { submit("/shifts/$shiftId/deliver", JSONObject()) },
                    enabled = enabled && !hasPendingSales) { Text("Entregar turno") }
            }
            else -> {
                Text("Turno abierto")
                OutlinedButton(onClick = { addMovement = !addMovement }, enabled = !working) {
                    Text(if (addMovement) "Volver al conteo" else "Registrar entrada o salida")
                }
                if (addMovement) {
                    Text("Tipo de movimiento")
                    for ((value, label) in listOf("in" to "Entrada", "out" to "Salida")) {
                        OutlinedButton(onClick = { direction = value }, enabled = !working) {
                            Text(if (direction == value) "Elegida: $label" else label)
                        }
                    }
                    Text("Medio")
                    for ((value, label) in listOf("cash" to "Efectivo", "transfer" to "Transferencia", "other" to "Otro medio")) {
                        OutlinedButton(onClick = { tender = value }, enabled = !working) {
                            Text(if (tender == value) "Elegido: $label" else label)
                        }
                    }
                    MoneyField(amountText, { amountText = it }, "Importe en pesos")
                    OutlinedTextField(value = reason, onValueChange = { reason = it.take(200) },
                        label = { Text("Motivo") }, modifier = Modifier.fillMaxWidth())
                    val cents = tillAmount(amountText)
                    Button(onClick = {
                        submit("/shifts/$shiftId/movements", JSONObject().put("direction", direction)
                            .put("tender", tender).put("amountCents", cents).put("reason", reason.trim()))
                    }, enabled = enabled && cents != null && cents > 0 && reason.isNotBlank()) { Text("Guardar movimiento") }
                } else {
                    Text("Cuenta el efectivo físico de la caja e ingresa el total.")
                    MoneyField(cashCount, { cashCount = it }, "Efectivo contado en pesos")
                    val cents = tillAmount(cashCount)
                    if (!connected || hasPendingSales) {
                        OutlinedButton(onClick = {
                            run {
                                save(checkNotNull(state).copy(countDraft = JSONObject().put("shiftId", shiftId).put("amount", cashCount)))
                                message = "Conteo guardado en este celular. Revísalo cuando puedas confirmar."
                            }
                        }, enabled = !working && cents != null) { Text("Guardar conteo en el celular") }
                    }
                    if (draftShift != null) Text("Verifica que el efectivo siga siendo el mismo antes de confirmar el conteo guardado.")
                    Button(onClick = { submit("/shifts/$shiftId/count", JSONObject().put("countedCents", cents)) },
                        enabled = enabled && !hasPendingSales && cents != null) { Text("Confirmar conteo") }
                }
            }
        }
        if (message.isNotBlank() || working) Text(if (working) "Guardando…" else message,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        if (connected && pending == null && state != null) {
            OutlinedButton(onClick = { run { refresh() } }, enabled = !working) { Text("Actualizar turno") }
        }
        OutlinedButton(onClick = onClose, enabled = !working, modifier = Modifier.testTag("leave-cash-handover")) {
            Text("Volver a Cobrar")
        }
    }
}

@Composable
private fun MoneyField(value: String, edit: (String) -> Unit, label: String) {
    OutlinedTextField(
        value = value, onValueChange = { edit(it.take(15)) }, label = { Text(label) },
        singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
        modifier = Modifier.fillMaxWidth(),
    )
}

private fun tillAmount(text: String): Long? =
    parseCashCents(text)?.takeIf { it in 0..Int.MAX_VALUE.toLong() }
