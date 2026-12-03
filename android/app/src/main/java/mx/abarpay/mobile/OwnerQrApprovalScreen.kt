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
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

@Composable
fun OwnerQrApprovalScreen(
    ownerAuth: OwnerAuth,
    apiBaseUrl: String,
    onClose: () -> Unit,
    startInCash: Boolean = false,
    startInInventory: Boolean = false,
    startInFiado: Boolean = false,
    employeeInvitation: String? = null,
    onEmployeeJoined: () -> Unit = {},
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val employeeApi = remember(apiBaseUrl, ownerAuth) { EmployeeApi(apiBaseUrl, ownerAuth) }
    val connected = cashNetworkAvailable()
    val cashStores = remember(context) { context.getSharedPreferences("abarpay_cash_store", android.content.Context.MODE_PRIVATE) }
    val cachedStore = remember(apiBaseUrl) {
        val id = cashStores.getString("$apiBaseUrl:id", null)
        val name = cashStores.getString("$apiBaseUrl:name", null)
        if (id != null && name != null && OfflineCashJournal(context, apiBaseUrl, id).hasSavedState) {
            OwnerStore(id, name)
        } else null
    }
    val inventoryStore = remember(apiBaseUrl, ownerAuth) {
        val actor = ownerAuth.inventoryActor(apiBaseUrl)
        val id = cashStores.getString("$apiBaseUrl:inventory:$actor:id", null)
        val name = cashStores.getString("$apiBaseUrl:inventory:$actor:name", null)
        if (id != null && name != null && actor != null) OwnerStore(id, name, actor) else null
    }
    var step by rememberSaveable {
        mutableStateOf(when {
            employeeInvitation != null -> "invitation"
            startInCash && !connected && cachedStore != null -> "cash"
            startInInventory && !connected && inventoryStore != null -> "inventory"
            else -> "ready"
        })
    }
    var invitedName by rememberSaveable { mutableStateOf("") }
    var preview by remember { mutableStateOf<JSONObject?>(null) }
    var phone by rememberSaveable { mutableStateOf("") }
    var challengeId by rememberSaveable { mutableStateOf("") }
    var resendAt by rememberSaveable { mutableStateOf(0L) }
    var signupName by rememberSaveable { mutableStateOf("") }
    var signupStore by rememberSaveable { mutableStateOf("") }
    var rawQr by rememberSaveable { mutableStateOf("") }
    var code by remember { mutableStateOf("") }
    var privateCode by remember { mutableStateOf("") }
    var enrollmentRecovery by remember { mutableStateOf("") }
    var recoveryProof by remember { mutableStateOf("") }
    var transferRequest by rememberSaveable { mutableStateOf("") }
    var assistedTransfer by rememberSaveable { mutableStateOf(false) }
    var privateEnrollment by remember { mutableStateOf(false) }
    LaunchedEffect(ownerAuth, connected, employeeInvitation) {
        if (connected && employeeInvitation == null) {
            try {
                privateEnrollment = ownerAuth.privateEnrollmentAvailable()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                privateEnrollment = false
            }
        }
    }
    var resendSeconds by remember { mutableStateOf(0) }
    var error by remember { mutableStateOf("") }
    var working by remember { mutableStateOf("") }
    var stores by remember {
        mutableStateOf(when {
            startInCash && !connected && cachedStore != null -> listOf(cachedStore)
            startInInventory && !connected && inventoryStore != null -> listOf(inventoryStore)
            else -> emptyList()
        })
    }
    var selectedId by rememberSaveable { mutableStateOf("") }

    suspend fun ownerApi(): OwnerQrApi {
        val token = ownerAuth.accessToken()
            ?: throw IllegalStateException("Vuelve a entrar con tu celular.")
        return OwnerQrApi(apiBaseUrl, token)
    }

    suspend fun openStore() {
        val token = ownerAuth.accessToken()
        if (token == null) {
            step = if (privateEnrollment && employeeInvitation == null) "private" else "phone"
            return
        }
        if (employeeInvitation != null) {
            // A dropped response can be retried with the same verified phone and link.
            step = "join-confirm"
            employeeApi.accept(employeeInvitation, invitedName.trim())
            onEmployeeJoined()
            return
        }
        stores = withContext(Dispatchers.IO) { OwnerQrApi(apiBaseUrl, token).ownerStores() }
        step = when {
            stores.isEmpty() -> "signup"
            startInCash -> "cash"
            startInInventory -> "inventory"
            startInFiado -> "fiado"
            else -> "scanReady"
        }
    }

    suspend fun afterEnrollment() {
        enrollmentRecovery = ownerAuth.takeEnrollmentRecoveryCode().orEmpty()
        if (enrollmentRecovery.isNotEmpty() && employeeInvitation == null) {
            step = "save-recovery"
        } else {
            enrollmentRecovery = ""
            openStore()
        }
    }

    fun runAction(message: String, action: suspend () -> Unit) {
        if (working.isNotEmpty()) return
        error = ""
        working = message
        scope.launch {
            try {
                action()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: ApiFailure) {
                error = failure.message.orEmpty()
            } catch (_: Exception) {
                error = "No se pudo completar. Revisa tu conexión e intenta de nuevo."
            } finally {
                working = ""
            }
        }
    }

    fun sendCode() = runAction("Enviando SMS…") {
        challengeId = ownerAuth.startEnrollment(phone, employeeInvitation)
        code = ""
        resendAt = android.os.SystemClock.elapsedRealtime() + 30_000
        step = "code"
    }

    fun loadInvitation() = runAction("Cargando invitación…") {
        preview = employeeApi.invitation(checkNotNull(employeeInvitation))
    }

    fun goBack() {
        if (working.isNotEmpty()) return
        error = ""
        when (step) {
            "code" -> { code = ""; step = "phone" }
            "private" -> { privateCode = ""; step = "ready" }
            "phone" -> if (employeeInvitation != null) step = "invitation" else onClose()
            "confirm", "scanning" -> { rawQr = ""; step = "scanReady" }
            "approve-transfer" -> { transferRequest = ""; step = "scanReady" }
            "new-transfer", "pending-transfer" -> { recoveryProof = ""; step = "ready" }
            "save-recovery" -> { enrollmentRecovery = ""; onClose() }
            else -> onClose()
        }
    }

    LaunchedEffect(resendAt) {
        do {
            resendSeconds = ((resendAt - android.os.SystemClock.elapsedRealtime() + 999) / 1000)
                .toInt().coerceAtLeast(0)
            if (resendSeconds > 0) delay(500)
        } while (resendSeconds > 0)
    }

    LaunchedEffect(employeeInvitation) {
        if (employeeInvitation != null && step == "invitation") loadInvitation()
    }

    // An activity recreation can restore the confirmation but not the cached membership.
    LaunchedEffect(step) {
        if (step in setOf("confirm", "cash", "inventory", "fiado") && stores.isEmpty()) {
            runAction("Cargando tu tienda…") {
                val api = ownerApi()
                stores = withContext(Dispatchers.IO) { api.ownerStores() }
            }
        }
    }

    if (step == "cash") {
        val selected = stores.singleOrNull() ?: stores.find { it.tenantId == selectedId }
        if (selected != null) {
            LaunchedEffect(selected) {
                selected.actorId?.let { ownerAuth.rememberInventoryActor(apiBaseUrl, it) }
                cashStores.edit().putString("$apiBaseUrl:id", selected.tenantId)
                    .putString("$apiBaseUrl:name", selected.name).apply()
            }
            OwnerCashScreen(ownerAuth, apiBaseUrl, selected, onClose)
            return
        }
    }

    if (step == "inventory") {
        val selected = stores.singleOrNull() ?: stores.find { it.tenantId == selectedId }
        val actor = selected?.actorId
        if (selected != null && actor != null && !selected.syncOnly) {
            LaunchedEffect(selected) {
                ownerAuth.rememberInventoryActor(apiBaseUrl, actor)
                cashStores.edit().putString("$apiBaseUrl:inventory:$actor:id", selected.tenantId)
                    .putString("$apiBaseUrl:inventory:$actor:name", selected.name).apply()
            }
            LinkedInventoryScreen(ownerAuth, apiBaseUrl, selected.tenantId, selected.name, actor, true, onClose)
            return
        }
    }

    if (step == "fiado") {
        val selected = stores.singleOrNull() ?: stores.find { it.tenantId == selectedId }
        val actor = selected?.actorId
        if (selected != null && actor != null && !selected.syncOnly) {
            LinkedFiadoScreen(employeeApi, apiBaseUrl, selected.tenantId, selected.name, actor, onClose)
            return
        }
    }

    if (step == "scanning") {
        ContinuousScannerScreen(
            onResult = { raw ->
                val qr = runCatching { OwnerQrParser.parse(raw) }.getOrNull()
                if (qr == null || qr.intent != "browser_login") {
                    step = "scanReady"
                    error = "Escanea el código de acceso de la consola de Abarpay."
                } else {
                    rawQr = raw
                    selectedId = stores.singleOrNull()?.tenantId.orEmpty()
                    step = "confirm"
                }
            },
            onClose = { step = "scanReady" },
        )
        return
    }

    BackHandler(onBack = ::goBack)
    val idle = working.isEmpty()
    Column(
        modifier = Modifier.fillMaxSize().safeDrawingPadding().imePadding().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        when (step) {
            "invitation" -> {
                Text("Invitación al equipo", style = MaterialTheme.typography.headlineSmall)
                val offer = preview
                if (offer != null) {
                    Text("Únete a " + offer.optString("tenantName"))
                    val permissions = buildList {
                        if (offer.optBoolean("canSell")) add("cobrar en efectivo")
                        if (offer.optBoolean("canFiado")) add("registrar fiado")
                        if (offer.optBoolean("canInventory")) add("ajustar inventario")
                    }
                    if (permissions.isNotEmpty()) Text("Podrás " + permissions.joinToString(", ") + ".")
                    else Text("El dueño puede asignarte permisos después de que entres.")
                    if (!offer.optBoolean("private")) OutlinedTextField(
                        value = invitedName, onValueChange = { invitedName = it.take(120) },
                        label = { Text("Tu nombre") }, singleLine = true, enabled = idle,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Button(
                        onClick = {
                            runAction("Validando tu acceso…") {
                                if (offer.optBoolean("private")) {
                                    ownerAuth.redeemPrivateEnrollment(checkNotNull(employeeInvitation), employee = true)
                                    onEmployeeJoined()
                                } else openStore()
                            }
                        },
                        enabled = idle && (offer.optBoolean("private") || invitedName.isNotBlank()),
                        modifier = Modifier.fillMaxWidth().testTag("employee-accept"),
                    ) { Text("Aceptar invitación") }
                } else if (idle) {
                    Button(onClick = ::loadInvitation) { Text("Volver a cargar") }
                }
            }
            "join-confirm" -> {
                Text("Confirma tu ingreso", style = MaterialTheme.typography.headlineSmall)
                Text("Si la respuesta se interrumpió, consulta la misma invitación con tu celular vinculado.")
                Button(
                    onClick = { runAction("Confirmando tu ingreso…") { openStore() } },
                    enabled = idle,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Confirmar ingreso") }
            }
            "phone" -> {
                Text("¿Cuál es tu número de celular?", style = MaterialTheme.typography.headlineSmall)
                Text(if (employeeInvitation == null) "Te enviaremos un código por SMS para vincular este celular."
                    else "Escribe el número al que te invitó la tienda. Te enviaremos un código por SMS.")
                OutlinedTextField(
                    value = phone,
                    onValueChange = { phone = it.filter { c -> c in '0'..'9' }.take(10) },
                    label = { Text("Número de celular") },
                    prefix = { Text("+52 ") },
                    singleLine = true,
                    enabled = idle,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    modifier = Modifier.fillMaxWidth().testTag("owner-phone"),
                )
                Button(onClick = ::sendCode, enabled = idle && phone.length == 10,
                    modifier = Modifier.fillMaxWidth().testTag("owner-send-code")) { Text("Enviar código") }
            }
            "code" -> {
                Text("Escribe el código del SMS", style = MaterialTheme.typography.headlineSmall)
                Text("Lo enviamos a +52 $phone. Puedes salir a revisar tus mensajes y volver aquí.")
                OutlinedTextField(
                    value = code,
                    onValueChange = { code = it.filter { c -> c in '0'..'9' }.take(6) },
                    label = { Text("Código de 6 dígitos") },
                    singleLine = true,
                    enabled = idle,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth().testTag("owner-code"),
                )
                Button(
                    onClick = {
                        runAction("Verificando tu celular…") {
                            ownerAuth.verifyEnrollment(challengeId, code)
                            code = ""
                            afterEnrollment()
                        }
                    },
                    enabled = idle && code.length == 6,
                    modifier = Modifier.fillMaxWidth().testTag("owner-verify"),
                ) { Text("Verificar mi celular") }
                TextButton(onClick = ::sendCode, enabled = idle && resendSeconds == 0) {
                    Text(if (resendSeconds > 0) "Puedes reenviar en ${resendSeconds} s" else "Reenviar código")
                }
            }
            "private" -> {
                Text("Vincula este celular", style = MaterialTheme.typography.headlineSmall)
                Text("Usa el código privado que recibiste para abrir tu tienda.")
                OutlinedTextField(
                    value = privateCode,
                    onValueChange = { privateCode = it.trim().take(43) },
                    label = { Text("Código privado") },
                    visualTransformation = PasswordVisualTransformation(),
                    singleLine = true,
                    enabled = idle,
                    modifier = Modifier.fillMaxWidth().testTag("private-owner-code"),
                )
                Button(
                    onClick = {
                        runAction("Vinculando celular…") {
                            ownerAuth.redeemPrivateEnrollment(privateCode)
                            privateCode = ""
                            afterEnrollment()
                        }
                    },
                    enabled = idle && privateCode.length == 43,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Vincular celular") }
            }
            "signup" -> {
                Text("Configura tu tienda", style = MaterialTheme.typography.headlineSmall)
                OutlinedTextField(
                    value = signupName, onValueChange = { signupName = it },
                    label = { Text("Tu nombre") }, singleLine = true, enabled = idle,
                    modifier = Modifier.fillMaxWidth().testTag("owner-signup-name"),
                )
                OutlinedTextField(
                    value = signupStore, onValueChange = { signupStore = it },
                    label = { Text("Nombre de tu negocio") }, singleLine = true, enabled = idle,
                    modifier = Modifier.fillMaxWidth().testTag("owner-signup-store"),
                )
                Button(
                    onClick = {
                        runAction("Creando tu tienda…") {
                            val api = ownerApi()
                            withContext(Dispatchers.IO) { api.signup(signupName.trim(), signupStore.trim()) }
                            openStore()
                        }
                    },
                    enabled = idle && signupName.isNotBlank() && signupStore.isNotBlank(),
                    modifier = Modifier.fillMaxWidth().testTag("owner-signup-submit"),
                ) { Text("Crear mi tienda") }
            }
            "scanReady" -> {
                if (privateEnrollment) {
                    Button(onClick = { step = "cash" }, enabled = idle,
                        modifier = Modifier.fillMaxWidth()) { Text("Cobrar") }
                }
                Text("Abre la consola", style = MaterialTheme.typography.headlineSmall)
                Text("Abre Abarpay en tu computadora y escanea el código que aparece ahí.")
                Button(onClick = { error = ""; step = "scanning" },
                    modifier = Modifier.fillMaxWidth().testTag("owner-scan")) { Text("Escanear código QR") }
                OutlinedButton(onClick = {
                    error = ""
                    transferRequest = ""
                    selectedId = stores.singleOrNull()?.tenantId.orEmpty()
                    step = "approve-transfer"
                }, enabled = idle, modifier = Modifier.fillMaxWidth()) { Text("Cambiar mi celular") }
            }
            "save-recovery" -> {
                Text("Guarda tu código de recuperación", style = MaterialTheme.typography.headlineSmall)
                Text("Guárdalo fuera de este celular, por ejemplo en un gestor de contraseñas. Solo lo verás al vincularte. Si pierdes el celular, pégalo únicamente en la app Abarpay.")
                SelectionContainer { Text(enrollmentRecovery) }
                Button(onClick = {
                    runAction("Abriendo tu negocio…") { openStore(); enrollmentRecovery = "" }
                }, enabled = idle) { Text("Ya guardé el código") }
            }
            "new-transfer" -> {
                Text("Vincular mi celular nuevo", style = MaterialTheme.typography.headlineSmall)
                if (assistedTransfer) {
                    Text("Pega el código que guardaste al vincular por primera vez. Abarpay revisará tu solicitud entre dos personas.")
                    OutlinedTextField(value = recoveryProof, onValueChange = { recoveryProof = it.trim().take(43) },
                        label = { Text("Código de recuperación") }, singleLine = true,
                        visualTransformation = PasswordVisualTransformation(), enabled = idle,
                        modifier = Modifier.fillMaxWidth())
                } else {
                    Text("Ten a la mano el celular vinculado para aprobar el cambio.")
                }
                Button(onClick = {
                    runAction("Iniciando la solicitud…") {
                        transferRequest = ownerAuth.startTransfer(recoveryProof.takeIf { assistedTransfer })
                        recoveryProof = ""
                        step = "pending-transfer"
                    }
                }, enabled = idle && (!assistedTransfer || recoveryProof.length == 43)) { Text("Generar folio") }
                if (ownerAuth.pendingTransfer() != null) {
                    TextButton(onClick = { ownerAuth.clearPendingTransfer(); error = "" },
                        enabled = idle) { Text("Descartar folio anterior") }
                }
            }
            "pending-transfer" -> {
                Text("Solicitud de cambio de celular", style = MaterialTheme.typography.headlineSmall)
                Text(if (assistedTransfer) "Entrega solo este folio a Abarpay. Guarda tu código de recuperación en privado."
                     else "En el celular anterior, entra a Consola, toca Cambiar mi celular y pega este folio.")
                SelectionContainer { Text(transferRequest) }
                Button(onClick = {
                    runAction("Vinculando este celular…") {
                        ownerAuth.redeemTransfer(transferRequest)
                        transferRequest = ""
                        openStore()
                    }
                }, enabled = idle) { Text("Ya aprobaron mi solicitud") }
            }
            "approve-transfer" -> {
                Text("Aprueba el cambio de celular", style = MaterialTheme.typography.headlineSmall)
                Text("Sincroniza las ventas pendientes antes de continuar. Pega el folio que ves en tu celular nuevo. Al vincularlo, perderás el acceso en este celular y se cerrarán tus sesiones web.")
                OutlinedTextField(value = transferRequest, onValueChange = { transferRequest = it.trim().take(36) },
                    label = { Text("Folio del celular nuevo") }, singleLine = true, enabled = idle,
                    modifier = Modifier.fillMaxWidth())
                if (stores.size > 1) stores.forEach { store ->
                    OutlinedButton(onClick = { selectedId = store.tenantId }, enabled = idle) {
                        Text(if (selectedId == store.tenantId) "Elegido: ${store.name}" else store.name)
                    }
                }
                val validFolio = transferRequest.matches(Regex("[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"))
                Button(onClick = {
                    runAction("Aprobando el cambio…") {
                        ownerAuth.approveTransfer(transferRequest, selectedId)
                        transferRequest = ""
                        step = "transfer-approved"
                    }
                }, enabled = idle && selectedId.isNotEmpty() && validFolio) { Text("Aprobar cambio") }
            }
            "transfer-approved" -> {
                Text("Cambio aprobado", style = MaterialTheme.typography.headlineSmall)
                Text("En el celular nuevo, toca Ya aprobaron mi solicitud para terminar el cambio.")
            }
            "confirm" -> {
                val qr = remember(rawQr) { OwnerQrParser.parse(rawQr) }
                Text("¿Es el mismo código que ves en tu computadora?", style = MaterialTheme.typography.headlineSmall)
                Text(qr.code, style = MaterialTheme.typography.displayMedium)
                if (stores.size > 1) {
                    Text("Elige la tienda que quieres abrir.")
                    stores.forEach { store ->
                        OutlinedButton(onClick = { selectedId = store.tenantId }, enabled = idle) {
                            Text(if (store.tenantId == selectedId) "Elegida: ${store.name}" else store.name)
                        }
                    }
                }
                val selected = stores.singleOrNull() ?: stores.find { it.tenantId == selectedId }
                if (selected != null) Text("Tienda: ${selected.name}")
                Button(
                    onClick = {
                        runAction("Aprobando el acceso…") {
                            if (selected != null) {
                                approveOwnerChallenge(context, ownerApi(), qr, selected.tenantId)
                                rawQr = ""
                                step = "done"
                            }
                        }
                    },
                    enabled = idle && selected != null,
                    modifier = Modifier.fillMaxWidth().testTag("owner-approve"),
                ) { Text("Sí, abrir la consola") }
            }
            "done" -> {
                Text("Acceso aprobado", style = MaterialTheme.typography.headlineSmall)
                Text("Continúa en tu computadora.")
            }
            "cash", "inventory", "fiado" -> {
                val tool = if (step == "inventory") "Inventario" else "Fiado"
                Text(if (step == "cash") "Elige la tienda donde vas a cobrar." else "Elige la tienda para abrir $tool.",
                    style = MaterialTheme.typography.headlineSmall)
                stores.forEach { store ->
                    Button(onClick = { selectedId = store.tenantId }, enabled = step == "cash" || (!store.syncOnly && store.actorId != null)) { Text(store.name) }
                }
                if (step != "cash" && stores.isNotEmpty() && stores.none { !it.syncOnly && it.actorId != null }) Text("$tool no está disponible en este servidor.")
                if (stores.isEmpty() && idle) {
                    OutlinedButton(onClick = { runAction("Cargando tu tienda…") { openStore() } }) {
                        Text("Volver a cargar")
                    }
                }
            }
            else -> {
                Text("Entra a tu tienda", style = MaterialTheme.typography.headlineSmall)
                Button(onClick = { runAction("Abriendo tu tienda…") { openStore() } }, enabled = idle,
                    modifier = Modifier.fillMaxWidth().testTag("owner-start")) { Text("Entrar a mi tienda") }
                if (employeeInvitation == null && connected) {
                    OutlinedButton(onClick = {
                        error = ""; assistedTransfer = false; step = "new-transfer"
                    }, enabled = idle) { Text("Tengo un celular nuevo") }
                    OutlinedButton(onClick = {
                        error = ""; assistedTransfer = true; step = "new-transfer"
                    }, enabled = idle) { Text("Perdí mi celular") }
                    ownerAuth.pendingTransfer()?.let { pending ->
                        TextButton(onClick = {
                            transferRequest = pending
                            assistedTransfer = ownerAuth.pendingTransferIsAssisted()
                            error = ""
                            step = "pending-transfer"
                        }, enabled = idle) { Text("Continuar cambio de celular") }
                    }
                }
                if (startInCash && cachedStore != null) {
                    OutlinedButton(onClick = {
                        stores = listOf(cachedStore)
                        step = "cash"
                    }, enabled = idle) { Text("Abrir caja guardada") }
                }
                if (startInInventory && inventoryStore != null) {
                    OutlinedButton(onClick = {
                        stores = listOf(inventoryStore)
                        step = "inventory"
                    }, enabled = idle) { Text("Abrir inventario guardado") }
                }
            }
        }

        if (!idle) {
            Text(working)
            LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
        }
        if (error.isNotBlank()) Text(error, color = MaterialTheme.colorScheme.error)
        OutlinedButton(onClick = ::goBack, enabled = idle, modifier = Modifier.fillMaxWidth()) {
            Text(when (step) {
                "code" -> "Cambiar número"
                "confirm" -> "Cancelar"
                "done" -> "Cerrar"
                else -> "Volver"
            })
        }
    }
}
