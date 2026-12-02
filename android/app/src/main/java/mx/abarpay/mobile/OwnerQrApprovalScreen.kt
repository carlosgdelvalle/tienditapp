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
    var pastedAccessLink by remember { mutableStateOf("") }
    var code by remember { mutableStateOf("") }
    var privateCode by remember { mutableStateOf("") }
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
            else -> "scanReady"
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
            "paste-access-link" -> { pastedAccessLink = ""; step = "scanReady" }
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
        if (step in setOf("confirm", "cash", "inventory") && stores.isEmpty()) {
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
        if (selected != null && actor != null) {
            LaunchedEffect(selected) {
                ownerAuth.rememberInventoryActor(apiBaseUrl, actor)
                cashStores.edit().putString("$apiBaseUrl:inventory:$actor:id", selected.tenantId)
                    .putString("$apiBaseUrl:inventory:$actor:name", selected.name).apply()
            }
            LinkedInventoryScreen(ownerAuth, apiBaseUrl, selected.tenantId, selected.name, actor, true, onClose)
            return
        }
    }

    fun reviewBrowserAccess(raw: String, invalidMessage: String) {
        val qr = runCatching { OwnerQrParser.parse(raw) }.getOrNull()
        if (qr?.intent != "browser_login") {
            error = invalidMessage
            return
        }
        error = ""
        rawQr = raw
        pastedAccessLink = ""
        selectedId = stores.singleOrNull()?.tenantId.orEmpty()
        step = "confirm"
    }

    if (step == "scanning") {
        ContinuousScannerScreen(
            onResult = { raw ->
                step = "scanReady"
                reviewBrowserAccess(raw, "Escanea el código de acceso de la consola de Abarpay.")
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
                            openStore()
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
                            openStore()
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
                Text("Escanea el código QR del navegador o pega el enlace de acceso.")
                Button(onClick = { error = ""; step = "scanning" },
                    modifier = Modifier.fillMaxWidth().testTag("owner-scan")) { Text("Escanear código QR") }
                OutlinedButton(onClick = { error = ""; step = "paste-access-link" },
                    enabled = idle, modifier = Modifier.fillMaxWidth()) { Text("Pegar enlace de acceso") }
            }
            "paste-access-link" -> {
                Text("Entrar sin cámara", style = MaterialTheme.typography.headlineSmall)
                Text("En la consola, muestra el QR y elige Entrar sin cámara para copiar el enlace.")
                OutlinedTextField(
                    value = pastedAccessLink,
                    onValueChange = { pastedAccessLink = it; error = "" },
                    label = { Text("Enlace de acceso") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Button(
                    onClick = {
                        reviewBrowserAccess(pastedAccessLink.trim(), "Pega un enlace de acceso vigente de la consola.")
                    },
                    enabled = idle && pastedAccessLink.isNotBlank(),
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Revisar código") }
            }
            "confirm" -> {
                val qr = remember(rawQr) { OwnerQrParser.parse(rawQr) }
                Text("¿Es el mismo código que ves en el navegador?", style = MaterialTheme.typography.headlineSmall)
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
                Text("Continúa en el navegador donde abriste la consola.")
            }
            "cash", "inventory" -> {
                Text(if (step == "inventory") "Elige la tienda para consultar Inventario." else "Elige la tienda donde vas a cobrar.", style = MaterialTheme.typography.headlineSmall)
                stores.forEach { store ->
                    Button(onClick = { selectedId = store.tenantId }, enabled = step != "inventory" || store.actorId != null) { Text(store.name) }
                }
                if (step == "inventory" && stores.isNotEmpty() && stores.none { it.actorId != null }) Text("Inventario no está disponible en este servidor.")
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
