package mx.abarpay.mobile

import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.outlined.ChevronRight
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.PersonAdd
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.text.Normalizer

private enum class CustomerFilter(val label: String) {
    ALL("Todos"), OPEN("Con saldo"), SETTLED("Al corriente"),
}

private enum class MovementFilter(val label: String, val kind: String? = null) {
    ALL("Todos"), CHARGES("Cargos", "charge"), PAYMENTS("Abonos", "payment"),
}

private fun String.fiadoSearchKey(): String =
    Normalizer.normalize(trim().lowercase(), Normalizer.Form.NFD).replace(Regex("\\p{M}+"), "")

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun FiadoScreen(s: ShopState, vm: ShopViewModel) {
    var query by rememberSaveable { mutableStateOf("") }
    var filter by rememberSaveable { mutableStateOf(CustomerFilter.ALL) }
    var adding by rememberSaveable { mutableStateOf(false) }
    val listState = rememberLazyListState()
    val detail = s.customerDetail
    if (detail != null) {
        key(detail.customer.id) { CustomerDetailScreen(s, vm, detail) }
        return
    }

    val directory = remember(s.customers) {
        s.customers.map { it to it.name.fiadoSearchKey() }
            .sortedWith(compareBy<Pair<Customer, String>> { it.second }.thenBy { it.first.id })
    }
    val withBalance = remember(s.customers) { s.customers.count { it.balanceCents > 0 } }
    val customers = remember(directory, query, filter) {
        val nameQuery = query.fiadoSearchKey()
        val digits = query.filter(Char::isDigit)
        val phoneQuery = digits.isNotEmpty() && query.all { it.isDigit() || it in "+-(). " }
        directory.mapNotNull { (customer, name) ->
            val matches = name.contains(nameQuery) ||
                (phoneQuery && customer.phone?.filter(Char::isDigit)?.contains(digits) == true)
            val open = customer.balanceCents > 0
            customer.takeIf {
                matches && (filter == CustomerFilter.ALL || (filter == CustomerFilter.OPEN) == open)
            }
        }
    }
    if (adding) {
        AddCustomerDialog(
            onDismiss = { adding = false },
            onConfirm = { name, phone ->
                adding = false
                vm.addCustomer(name, phone)
            },
        )
    }

    LazyColumn(
        Modifier.fillMaxSize().background(Color.White),
        state = listState,
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item(key = "title") { Title("Fiado") }
        item(key = "summary") {
            Surface(
                modifier = Modifier.fillMaxWidth(),
                color = Lavender,
                contentColor = Purple,
                shape = RoundedCornerShape(18.dp),
            ) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    SectionLabel("Resumen de clientes")
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(24.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        FiadoCount(withBalance, "Con saldo")
                        FiadoCount(s.customers.size - withBalance, "Al corriente")
                    }
                }
            }
        }
        item(key = "search") {
            OutlinedTextField(
                query, { query = it },
                Modifier.fillMaxWidth().testTag("fiado-buscar"),
                label = { Text("Buscar por nombre o teléfono") },
                leadingIcon = { Icon(Icons.Outlined.Search, null) },
                trailingIcon = if (query.isNotEmpty()) {
                    { IconButton(onClick = { query = "" }) { Icon(Icons.Outlined.Close, "Limpiar búsqueda") } }
                } else null,
                singleLine = true,
                shape = RoundedCornerShape(16.dp),
            )
        }
        item(key = "filters") {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.selectableGroup()) {
                CustomerFilter.entries.forEach { option ->
                    FilterChip(
                        selected = filter == option,
                        onClick = { filter = option },
                        label = { Text(option.label) },
                        modifier = Modifier.testTag("fiado-filtro-${option.name}"),
                    )
                }
            }
        }
        item(key = "actions") {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                TextButton(onClick = { adding = true }, enabled = !s.busy) {
                    Icon(Icons.Outlined.PersonAdd, null, Modifier.size(20.dp))
                    Spacer(Modifier.width(8.dp))
                    Text("Agregar cliente")
                }
                TextButton(onClick = vm::refresh, enabled = !s.busy) { Text("Actualizar clientes") }
            }
        }
        if (customers.isEmpty()) {
            item(key = "empty") {
                MutedText(if (s.customers.isEmpty()) "No hay clientes registrados." else "No hay clientes con esta búsqueda o filtro.")
            }
        } else {
            item(key = "results") {
                MutedText(if (customers.size == 1) "1 cliente" else "${customers.size} clientes")
            }
        }
        items(customers, key = { it.id }) { customer ->
            Surface(
                onClick = { vm.openCustomer(customer.id) },
                enabled = !s.busy,
                modifier = Modifier.fillMaxWidth().testTag("fiado-cliente-${customer.id}"),
                shape = RoundedCornerShape(14.dp),
                color = Color.White,
                contentColor = Purple,
                border = BorderStroke(1.dp, SoftViolet),
            ) {
                Row(
                    Modifier.heightIn(min = 56.dp).padding(horizontal = 14.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(customer.name, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                        MutedText(if (customer.balanceCents > 0) "Con saldo" else "Al corriente")
                    }
                    Icon(Icons.Outlined.ChevronRight, null, Modifier.size(20.dp))
                }
            }
        }
    }
}

@Composable
private fun FiadoCount(count: Int, label: String) {
    Column {
        Text(count.toString(), style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
        Text(label, style = MaterialTheme.typography.bodyMedium)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CustomerDetailScreen(s: ShopState, vm: ShopViewModel, detail: CustomerDetail) {
    val context = LocalContext.current
    val customer = detail.customer
    val canManage = s.employee?.isOwner == true && customer.remindersConsent != null
    val phone = fiadoSmsNumber(customer.phone)
    val canRemind = canManage && customer.balanceCents > 0 && customer.remindersConsent == true && phone != null
    var editingContact by rememberSaveable { mutableStateOf(false) }
    var previewReminder by rememberSaveable { mutableStateOf(false) }
    var movementFilter by rememberSaveable { mutableStateOf(MovementFilter.ALL) }
    var amount by rememberSaveable { mutableStateOf("") }
    var note by rememberSaveable { mutableStateOf("") }
    // Tras registrar un abono el saldo cambia: limpiamos el monto para no repetirlo.
    var seenBalance by remember { mutableStateOf<Long?>(null) }
    LaunchedEffect(detail.customer.balanceCents) {
        if (seenBalance != null && seenBalance != detail.customer.balanceCents) {
            amount = ""
            note = ""
        }
        seenBalance = detail.customer.balanceCents
    }
    val cents = parseCashCents(amount)
    val balance = detail.customer.balanceCents
    val canAbonar = canRegisterAbono(s.employee)
    val presets = fiadoAbonoPresets(balance)
    val history = remember(s.fiadoEntries, movementFilter) {
        s.fiadoEntries.filter { movementFilter.kind == null || it.kind == movementFilter.kind }
            .sortedByDescending { it.createdAt }
    }
    if (editingContact && canManage) {
        FiadoContactDialog(customer, onDismiss = { editingContact = false }) { newPhone, consent ->
            editingContact = false
            vm.updateFiadoContact(customer.id, newPhone, consent)
        }
    }
    if (previewReminder && canRemind) {
        val store = s.profile?.name?.ifBlank { null } ?: s.bootstrap?.store?.name.orEmpty()
        val sender = store.ifBlank { "la tienda" }
        val message = "Hola, ${customer.name}. Te escribimos de $sender para recordarte tu cuenta de fiado. " +
            "Si ya hiciste un abono o quieres acordar una fecha de pago, por favor avísanos. Gracias."
        val simulation = s.simulated || s.bootstrap?.demoMode == true
        AlertDialog(
            onDismissRequest = { previewReminder = false },
            title = { Text("Revisar recordatorio") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(phone)
                    Text(message)
                }
            },
            dismissButton = { TextButton(onClick = { previewReminder = false }) { Text("Cancelar") } },
            confirmButton = {
                TextButton(
                    enabled = !s.busy && s.online,
                    onClick = {
                        previewReminder = false
                        vm.prepareFiadoReminder(customer.id, phone) { recipient ->
                            val intent = Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:$recipient"))
                                .putExtra("sms_body", message)
                            try {
                                context.startActivity(intent)
                            } catch (_: ActivityNotFoundException) {
                                vm.message("No hay una app de SMS disponible.")
                            }
                        }
                    },
                ) { Text(if (simulation) "Simular recordatorio" else "Abrir SMS") }
            },
        )
    }
    LazyColumn(
        Modifier.fillMaxSize().background(Color.White),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            TextButton(onClick = vm::closeCustomer) {
                Icon(Icons.AutoMirrored.Outlined.ArrowBack, null, Modifier.size(18.dp))
                Spacer(Modifier.width(8.dp))
                Text("Volver a fiado")
            }
        }
        item { Title(detail.customer.name) }
        item {
            Panel {
                Text("Saldo pendiente")
                Text(
                    money(balance),
                    fontSize = 36.sp,
                    fontWeight = FontWeight.Bold,
                    color = if (balance > 0) Amber else Green,
                )
            }
        }
        if (canManage) {
            item {
                Panel {
                    SectionLabel("Contacto")
                    customer.phone?.takeIf { it.isNotBlank() }?.let { Text(it) }
                    MutedText(when {
                        phone == null -> "Agrega un teléfono para preparar recordatorios."
                        customer.remindersConsent != true -> "Registra el permiso del cliente para enviar recordatorios."
                        else -> "Recordatorios autorizados"
                    })
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(onClick = { editingContact = true }, enabled = !s.busy && s.online) {
                            Text("Editar contacto")
                        }
                        if (canRemind) {
                            Button(onClick = { previewReminder = true }, enabled = !s.busy && s.online) {
                                Text("Preparar recordatorio")
                            }
                        }
                    }
                }
            }
        }
        if (!canAbonar) {
            // El detalle del cliente sí es visible; los controles de abono no.
            item { Notice("Tu perfil no puede registrar abonos", true) }
        } else if (balance > 0) {
            item { SectionLabel("Abono") }
            item {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    if (balance > 0) {
                        Button(
                            onClick = { amount = cashInputText(balance) },
                            enabled = !s.busy,
                            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag("abono-liquidar"),
                            shape = RoundedCornerShape(16.dp),
                        ) { Text("Liquidar saldo") }
                    }
                    if (presets.isNotEmpty()) {
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            presets.forEach { preset ->
                                OutlinedButton(
                                    onClick = { amount = cashInputText(preset) },
                                    enabled = !s.busy,
                                    modifier = Modifier.testTag("abono-preset-" + preset / 100),
                                    shape = RoundedCornerShape(16.dp),
                                ) { Text("Abonar $" + preset / 100) }
                            }
                        }
                    }
                    if (balance > 0) {
                        MutedText("Toca un atajo o escribe el monto; confirma con «Registrar abono».", 12)
                    }
                }
            }
            item {
                OutlinedTextField(
                    amount, { amount = it },
                    Modifier.fillMaxWidth().testTag("abono-monto"),
                    label = { Text("Monto en pesos") },
                    placeholder = { Text("Ej. 50.00") },
                    singleLine = true,
                    enabled = !s.busy,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                    shape = RoundedCornerShape(16.dp),
                )
            }
            item {
                OutlinedTextField(
                    note, { note = it },
                    Modifier.fillMaxWidth(),
                    label = { Text("Nota (opcional)") },
                    singleLine = true,
                    enabled = !s.busy,
                    shape = RoundedCornerShape(16.dp),
                )
            }
            item {
                Button(
                    onClick = { cents?.let { vm.abono(it, note) } },
                    enabled = cents != null && cents in 1..balance && !s.busy,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp).testTag("abono-registrar"),
                    shape = RoundedCornerShape(16.dp),
                ) { Text("Registrar abono") }
            }
        }
        item { SectionLabel("Historial") }
        if (s.fiadoEntries.isNotEmpty()) {
            item {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.selectableGroup()) {
                    MovementFilter.entries.forEach { option ->
                        FilterChip(
                            selected = option == movementFilter,
                            onClick = { movementFilter = option },
                            label = { Text(option.label) },
                        )
                    }
                }
            }
        }
        if (history.isEmpty()) {
            item { MutedText(if (s.fiadoEntries.isEmpty()) "Sin movimientos todavía." else "Sin movimientos de este tipo.") }
        }
        items(history, key = { it.id }) { entry -> FiadoEntryRow(entry) }
    }
}

@Composable
private fun FiadoContactDialog(customer: Customer, onDismiss: () -> Unit, onSave: (String?, Boolean) -> Unit) {
    var phone by rememberSaveable { mutableStateOf(customer.phone.orEmpty()) }
    var consent by rememberSaveable { mutableStateOf(customer.remindersConsent == true) }
    val number = fiadoSmsNumber(phone)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Editar contacto") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    phone,
                    onValueChange = {
                        if (fiadoSmsNumber(it) != number) consent = false
                        phone = it
                    },
                    label = { Text("Teléfono") },
                    supportingText = { Text("10 dígitos en México o número con código de país.") },
                    isError = phone.isNotBlank() && number == null,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    singleLine = true,
                )
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp)
                        .testTag("fiado-consentimiento")
                        .toggleable(consent, enabled = number != null, onValueChange = { consent = it }),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Checkbox(checked = consent, onCheckedChange = null, enabled = number != null)
                    Text("El cliente autorizó recordatorios por SMS", Modifier.weight(1f))
                }
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancelar") } },
        confirmButton = {
            TextButton(
                onClick = { onSave(number, number != null && consent) },
                enabled = phone.isBlank() || number != null,
            ) { Text("Guardar contacto") }
        },
    )
}

/** Fila del historial v3.2: cargo o abono con signo, nota, empleado y fecha. */
@Composable
private fun FiadoEntryRow(entry: FiadoEntry) {
    val payment = entry.kind == "payment"
    Panel(Modifier.testTag("fiado-entry")) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(fiadoKindLabel(entry.kind), fontWeight = FontWeight.SemiBold)
                entry.note?.takeIf { it.isNotBlank() }?.let { Text(it, color = Muted, fontSize = 12.sp) }
                val meta = listOfNotNull(
                    entry.employeeName?.takeIf { it.isNotBlank() },
                    fiadoDateText(entry.createdAt).takeIf { it.isNotBlank() },
                ).joinToString(" · ")
                if (meta.isNotBlank()) Text(meta, color = Muted, fontSize = 11.sp)
            }
            Text(
                fiadoSignedAmount(entry),
                fontWeight = FontWeight.Bold,
                color = if (payment) Green else Purple,
            )
        }
    }
}
