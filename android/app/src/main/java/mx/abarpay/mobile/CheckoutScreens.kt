package mx.abarpay.mobile

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.speech.RecognizerIntent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ReceiptLong
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay

@OptIn(ExperimentalFoundationApi::class, ExperimentalLayoutApi::class)
@Composable
internal fun CheckoutScreen(s: ShopState, vm: ShopViewModel, scan: () -> Unit) {
    var text by rememberSaveable { mutableStateOf("") }
    var code by rememberSaveable { mutableStateOf("") }
    var search by rememberSaveable { mutableStateOf("") }
    var quickOnly by rememberSaveable { mutableStateOf(false) }
    var textOpen by rememberSaveable { mutableStateOf(false) }
    var cashInput by rememberSaveable { mutableStateOf("") }
    var customerOpen by rememberSaveable { mutableStateOf(false) }
    var quantityProductId by rememberSaveable { mutableStateOf<Int?>(null) }
    var paySheetOpen by rememberSaveable { mutableStateOf(false) }
    var cartSheetOpen by rememberSaveable { mutableStateOf(false) }
    var category by rememberSaveable { mutableStateOf<String?>(null) }
    var undo by remember { mutableStateOf<UndoAdd?>(null) }
    var flash by remember { mutableStateOf<FlashAdd?>(null) }
    var undoToken by remember { mutableIntStateOf(0) }
    val listState = rememberLazyListState()
    val feedback = rememberCartFeedback()

    val voice = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val spoken = result.data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()
        if (result.resultCode == Activity.RESULT_OK && !spoken.isNullOrBlank()) {
            text = spoken
            vm.parse(spoken)
        }
    }
    fun dictate() {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "es-MX")
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "es-MX")
            putExtra(RecognizerIntent.EXTRA_PROMPT, "Dicta la venta: dos cocas y medio kilo de tortillas")
        }
        try {
            voice.launch(intent)
        } catch (_: ActivityNotFoundException) {
            vm.message("Este teléfono no tiene reconocimiento de voz. Escribe la venta.")
        }
    }

    LaunchedEffect(s.cart.isEmpty()) {
        if (s.cart.isEmpty()) {
            cashInput = ""
            undo = null
            flash = null
        }
    }
    // El aviso «Deshacer» vive ~4 s: quita la última unidad agregada.
    LaunchedEffect(undo) {
        val pending = undo ?: return@LaunchedEffect
        delay(4_000)
        if (undo == pending) undo = null
    }
    // La fila recién agregada parpadea con el acento ~800 ms.
    LaunchedEffect(flash) {
        if (flash == null) return@LaunchedEffect
        delay(800)
        flash = null
    }

    val products = s.bootstrap?.products.orEmpty()
    val matched = products.filter {
        (search.isBlank() || it.name.contains(search, ignoreCase = true)) && (!quickOnly || it.quick)
    }
    val categories = products.map { productCategory(it) }.distinct().sortedBy { it.lowercase() }
    val visible = matched.filter { category == null || productCategory(it) == category }
    val showQuickGrid = search.isBlank() || quickOnly
    val quickVisible = if (showQuickGrid) visible.filter { it.quick } else emptyList()
    val screenWidth = LocalConfiguration.current.screenWidthDp
    val quickColumns = when {
        screenWidth < 280 -> 1
        screenWidth < 360 || LocalDensity.current.fontScale >= 1.5f -> 2
        else -> 3
    }
    val byCategory = visible.filterNot { showQuickGrid && it.quick }
        .groupBy { productCategory(it) }
        .toSortedMap(compareBy<String> { if (it == "Otro") 1 else 0 }.thenBy { it.lowercase() })
    val total = runCatching { cartEstimate(s.cart, products) }.getOrDefault(0)
    val itemCount = s.cart.sumOf { maxOf(1, it.qtyMilli / 1000) }
    val cartLines = s.cart.mapNotNull { line ->
        products.firstOrNull { it.id == line.productId }?.let { product -> product to line }
    }

    fun showAdded(product: Product, deltaMilli: Int) {
        if (deltaMilli <= 0) return
        undoToken += 1
        undo = UndoAdd(product.id, deltaMilli, undoToken)
        flash = FlashAdd(product.id, undoToken)
    }

    fun addProduct(product: Product) {
        feedback.added()
        val delta = quantityStep(product.unit)
        vm.quantity(product.id, delta)
        showAdded(product, delta)
    }

    fun removeProduct(product: Product, qtyMilli: Int) {
        feedback.removed()
        undo = null
        vm.quantity(product.id, decrementStep(qtyMilli, quantityStep(product.unit)))
    }

    fun setProductQty(product: Product, currentMilli: Int, targetMilli: Int) {
        val delta = targetMilli - currentMilli
        if (delta == 0) return
        if (delta > 0) feedback.added() else feedback.removed()
        vm.quantity(product.id, delta)
        if (delta > 0) showAdded(product, delta)
    }

    val catalogRow: @Composable (Product) -> Unit = { product ->
        val qty = s.cart.find { it.productId == product.id }?.qtyMilli ?: 0
        CatalogProductRow(
            product = product,
            qtyMilli = qty,
            flashing = flash?.productId == product.id,
            busy = s.busy,
            onAdd = { addProduct(product) },
            onRemove = { removeProduct(product, qty) },
            onOpenQuantity = { quantityProductId = product.id },
            onSetPreset = { target -> setProductQty(product, qty, target) },
        )
    }

    if (customerOpen) {
        AddCustomerDialog(
            onDismiss = { customerOpen = false },
            onConfirm = { name, phone ->
                customerOpen = false
                vm.addCustomer(name, phone)
            },
        )
    }
    s.linkCode?.let { linkCode ->
        LinkDialog(
            code = linkCode,
            products = products,
            onDismiss = vm::cancelLink,
            onPick = { vm.link(it) },
        )
    }
    quantityProductId?.let { productId ->
        val product = products.firstOrNull { it.id == productId }
        if (product != null) {
            val current = s.cart.find { it.productId == productId }?.qtyMilli ?: 0
            QuantityDialog(
                product = product,
                currentMilli = current,
                onDismiss = { quantityProductId = null },
                onSet = { target -> setProductQty(product, current, target) },
            )
        }
    }

    Column(Modifier.fillMaxSize()) {
        LazyColumn(
            state = listState,
            modifier = Modifier.weight(1f),
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            item { Title("Cobrar") }
            item {
                OutlinedTextField(
                    search, { search = it },
                    Modifier.fillMaxWidth(),
                    label = { Text("Buscar producto") },
                    leadingIcon = { Icon(Icons.Outlined.Search, null) },
                    singleLine = true,
                    shape = RoundedCornerShape(14.dp),
                )
            }
            item {
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    FilledTonalButton(
                        onClick = scan,
                        enabled = !s.busy,
                        modifier = Modifier.weight(1f).heightIn(min = 56.dp),
                        shape = RoundedCornerShape(16.dp),
                    ) {
                        Icon(Icons.Outlined.QrCodeScanner, null)
                        Spacer(Modifier.width(6.dp))
                        Text("Escanear código", textAlign = TextAlign.Center)
                    }
                    OutlinedButton(
                        onClick = { dictate() },
                        enabled = !s.busy,
                        modifier = Modifier.weight(1f).heightIn(min = 56.dp),
                    ) {
                        Icon(Icons.Outlined.Mic, null)
                        Spacer(Modifier.width(6.dp))
                        Text("Dictar")
                    }
                }
            }
            item {
                TextButton(
                    onClick = { textOpen = !textOpen },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Icon(Icons.Outlined.Keyboard, null, Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(if (textOpen) "Ocultar venta por texto" else "Escribir venta o código")
                }
            }
            if (textOpen) {
                item {
                    OutlinedTextField(
                        text, { text = it },
                        Modifier.fillMaxWidth(),
                        label = { Text("Escribe la venta") },
                        placeholder = { Text("Ej. dos cocas y medio kilo de tortillas") },
                        enabled = !s.busy,
                        shape = RoundedCornerShape(16.dp),
                    )
                }
                item {
                    Button(
                        onClick = { vm.parse(text) },
                        enabled = text.isNotBlank() && !s.busy,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 50.dp),
                        shape = RoundedCornerShape(16.dp),
                    ) { Text("Agregar desde texto") }
                }
                item {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(
                            code, { code = it },
                            Modifier.weight(1f),
                            label = { Text("O escribe el código") },
                            singleLine = true,
                            enabled = !s.busy,
                        )
                        TextButton(onClick = { vm.lookup(code) }, enabled = code.isNotBlank() && !s.busy) {
                            Text("Buscar")
                        }
                    }
                }
            }
            item {
                Row(
                    Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    FilterChip(
                        selected = quickOnly,
                        onClick = { quickOnly = !quickOnly },
                        label = { Text("Rápidos") },
                        leadingIcon = if (quickOnly) {
                            { Icon(Icons.Outlined.Check, null, Modifier.size(16.dp)) }
                        } else null,
                    )
                    FilterChip(
                        selected = category == null,
                        onClick = { category = null },
                        label = { Text("Todas") },
                        modifier = Modifier.testTag("cat-Todas"),
                    )
                    categories.forEach { name ->
                        FilterChip(
                            selected = category == name,
                            onClick = { category = if (category == name) null else name },
                            label = { Text(categoryEmoji(name) + " " + name) },
                            modifier = Modifier.testTag("cat-" + name),
                        )
                    }
                }
            }
            if (visible.isEmpty()) {
                item { Text("No encontramos productos con ese nombre.") }
            } else {
                if (quickVisible.isNotEmpty()) {
                    stickyHeader(key = "seccion-Rápidos") { CatalogSectionHeader("Rápidos", "⚡") }
                    item {
                        Text(
                            "Toca para agregar. Mantén pulsado para quitar.",
                            style = MaterialTheme.typography.bodySmall,
                            color = Muted,
                        )
                    }
                    items(quickVisible.chunked(quickColumns), key = { row -> "rapidos-${row.first().id}" }) { row ->
                        Row(
                            Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            row.forEach { product ->
                                val qty = s.cart.find { it.productId == product.id }?.qtyMilli ?: 0
                                val chooseQuantity = product.unit == "kg" || product.unit == "minuto"
                                QuickProductTile(
                                    product = product,
                                    qtyMilli = qty,
                                    chooseQuantity = chooseQuantity,
                                    busy = s.busy,
                                    modifier = Modifier.weight(1f).fillMaxHeight(),
                                    onTap = {
                                        if (chooseQuantity) quantityProductId = product.id else addProduct(product)
                                    },
                                    onHold = { if (qty > 0) removeProduct(product, qty) },
                                )
                            }
                            repeat(quickColumns - row.size) { Spacer(Modifier.weight(1f)) }
                        }
                    }
                }
                if (!quickOnly) {
                    byCategory.forEach { (name, group) ->
                        stickyHeader(key = "seccion-" + name) { CatalogSectionHeader(name, categoryEmoji(name)) }
                        items(group, key = { "product-" + it.id }) { product -> catalogRow(product) }
                    }
                }
            }
        }
        undo?.let { pending ->
            UndoAddBar(
                productName = products.firstOrNull { it.id == pending.productId }?.name,
                onUndo = {
                    val current = s.cart.find { it.productId == pending.productId }?.qtyMilli ?: 0
                    undo = null
                    if (current > 0) {
                        feedback.removed()
                        vm.quantity(pending.productId, -minOf(current, pending.deltaMilli))
                    }
                },
            )
        }
        CartActionBar(
            itemCount = itemCount,
            total = total,
            onVerCarrito = { if (s.cart.isNotEmpty()) cartSheetOpen = true },
            onCobrar = { if (s.cart.isNotEmpty()) paySheetOpen = true },
        )
    }
    if (cartSheetOpen) {
        CartSheet(
            lines = cartLines,
            itemCount = itemCount,
            total = total,
            busy = s.busy,
            onDismiss = { cartSheetOpen = false },
            onDelta = { product, delta ->
                if (delta > 0) feedback.added() else feedback.removed()
                vm.quantity(product.id, delta)
            },
            onRemoveLine = { product, qty ->
                feedback.removed()
                vm.quantity(product.id, -qty)
            },
        )
    }
    if (paySheetOpen) {
        PaymentSheet(
            s = s,
            vm = vm,
            total = total,
            cashInput = cashInput,
            onCashInput = { cashInput = it },
            onNewCustomer = { customerOpen = true },
            onDismiss = { paySheetOpen = false },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
private fun PaymentSheet(
    s: ShopState,
    vm: ShopViewModel,
    total: Long,
    cashInput: String,
    onCashInput: (String) -> Unit,
    onNewCustomer: () -> Unit,
    onDismiss: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val canPay = s.cart.isNotEmpty() && !s.busy && s.sale == null &&
        (s.simulated || s.online || s.paymentMethod == PAYMENT_CASH) &&
        (s.paymentMethod != PAYMENT_FIADO || s.customer != null)
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState) {
        Column(
            Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Surface(
                color = Purple,
                contentColor = Color.White,
                shape = RoundedCornerShape(18.dp),
            ) {
                Column(Modifier.fillMaxWidth().padding(16.dp)) {
                    Text("Cómo te pagan", style = MaterialTheme.typography.titleLarge)
                    Text("Total de la venta", style = MaterialTheme.typography.bodyMedium)
                    Text(money(total), style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold)
                    if (s.simulated) {
                        Text("SIMULADO · Sin dinero real", fontWeight = FontWeight.SemiBold)
                    } else if (s.bootstrap?.demoMode == true) {
                        Text("Modo demo: se cobra $0.01 MXN con CoDi", fontWeight = FontWeight.SemiBold)
                    }
                }
            }
            val canUseCoDi = s.online
            val canUseFiado = canChoosePaymentMethod(s.employee, PAYMENT_FIADO)
            Column(
                modifier = Modifier.selectableGroup(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                PaymentMethodRow(
                    "Efectivo", "Calcula el cambio", Icons.Outlined.Payments, PAYMENT_CASH, "pago-efectivo",
                    selected = s.paymentMethod, enabled = !s.busy, onSelect = vm::setPaymentMethod,
                )
                PaymentMethodRow(
                    "CoDi",
                    if (canUseCoDi) "Muestra el QR y espera confirmación" else "Requiere conexión",
                    Icons.Outlined.QrCode2, PAYMENT_PEY, "pago-pey",
                    selected = s.paymentMethod, enabled = !s.busy && canUseCoDi, onSelect = vm::setPaymentMethod,
                )
                PaymentMethodRow(
                    "Fiado",
                    when {
                        !canUseFiado -> "Requiere permiso para fiar"
                        !s.simulated && !s.online -> "Requiere conexión"
                        else -> "Registra el saldo del cliente"
                    },
                    Icons.Outlined.AccountBalanceWallet, PAYMENT_FIADO, "pago-fiado",
                    selected = s.paymentMethod, enabled = !s.busy && canUseFiado && (s.simulated || s.online),
                    onSelect = vm::setPaymentMethod,
                )
            }
            when (s.paymentMethod) {
                PAYMENT_CASH -> {
                    OutlinedTextField(
                        cashInput, onCashInput,
                        Modifier.fillMaxWidth().testTag("efectivo-recibido"),
                        label = { Text("Efectivo recibido (MXN)") },
                        placeholder = { Text("Ej. 100.00") },
                        singleLine = true,
                        enabled = !s.busy,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                    )
                    val quickBills = remember(total) {
                        listOf(total, 2000, 5000, 10000, 20000)
                            .filter { it >= total && it > 0 }
                            .distinct()
                    }
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        quickBills.forEach { cents ->
                            OutlinedButton(
                                onClick = { onCashInput("${cents / 100}.${(cents % 100).toString().padStart(2, '0')}") },
                                enabled = !s.busy,
                                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
                            ) { Text(money(cents)) }
                        }
                    }
                    val received = parseCashCents(cashInput)
                    if (received != null) {
                        val diff = received - total
                        Text(
                            if (diff >= 0) "Cambio: " + money(diff) else "Faltan " + money(-diff),
                            color = if (diff >= 0) Green else Amber,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                }
                PAYMENT_FIADO -> {
                    Text("Cliente del fiado", fontWeight = FontWeight.SemiBold)
                    Row(
                        Modifier.horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        s.customers.forEach { customer ->
                            FilterChip(
                                selected = s.customer?.id == customer.id,
                                onClick = { vm.selectCustomer(customer) },
                                enabled = !s.busy,
                                label = { Text("${customer.name} · ${money(customer.balanceCents)}") },
                            )
                        }
                        AssistChip(
                            onClick = onNewCustomer,
                            enabled = !s.busy,
                            label = { Text("Nuevo cliente") },
                            leadingIcon = { Icon(Icons.Outlined.PersonAdd, null, Modifier.size(16.dp)) },
                        )
                    }
                }
                else -> Text(
                    "Genera el QR CoDi. Solo el servidor puede confirmar el pago.",
                    color = Muted,
                    fontSize = 12.sp,
                )
            }
            val cashCents = parseCashCents(cashInput)
            Button(
                onClick = {
                    when (s.paymentMethod) {
                        PAYMENT_CASH -> cashCents?.let { vm.payCash(it) }
                        PAYMENT_PEY -> vm.payPey()
                        else -> vm.payFiado()
                    }
                    onDismiss()
                },
                enabled = canPay && (s.paymentMethod != PAYMENT_CASH || (cashCents != null && cashCents >= total)),
                modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
                shape = RoundedCornerShape(16.dp),
            ) {
                Text(
                    when (s.paymentMethod) {
                        PAYMENT_CASH -> "Cobrar en efectivo"
                        PAYMENT_PEY -> "Generar QR PEY"
                        else -> "Cobrar a fiado"
                    },
                    fontSize = 17.sp,
                    textAlign = TextAlign.Center,
                )
            }
        }
    }
}

@Composable
private fun PaymentMethodRow(
    title: String,
    description: String,
    icon: ImageVector,
    method: String,
    tag: String,
    selected: String,
    enabled: Boolean,
    onSelect: (String) -> Unit,
) {
    val active = method == selected
    val colors = MaterialTheme.colorScheme
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = if (active) colors.primaryContainer else colors.surface,
        contentColor = if (active) colors.onPrimaryContainer else colors.onSurface,
        border = BorderStroke(1.dp, if (active) colors.primary else colors.outlineVariant),
    ) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 64.dp).testTag(tag)
                .selectable(active, enabled, role = Role.RadioButton, onClick = { onSelect(method) })
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Icon(icon, null, tint = if (enabled) colors.primary else colors.onSurfaceVariant)
            Column(Modifier.weight(1f)) {
                Text(title, fontWeight = FontWeight.Bold)
                Text(description, style = MaterialTheme.typography.bodySmall)
            }
            RadioButton(selected = active, onClick = null, enabled = enabled)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun QuantityDialog(
    product: Product,
    currentMilli: Int,
    onDismiss: () -> Unit,
    onSet: (Int) -> Unit,
) {
    // Presets por unidad (contrato v3): 1/2/3 en servicios, 250 g a 2 kg, 30/60/90 min.
    val step = quantityStep(product.unit)
    val presets = quantityPresets(product.unit)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(product.name) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("Cantidad actual: " + qtyText(currentMilli, product.unit), fontWeight = FontWeight.SemiBold)
                presets?.let { values ->
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        values.forEach { target ->
                            OutlinedButton(
                                onClick = { onSet(target) },
                                enabled = target != currentMilli,
                                modifier = Modifier.testTag("cantidad-preset-" + target),
                            ) { Text(quantityPresetLabel(target, product.unit)) }
                        }
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    OutlinedButton(
                        onClick = { onSet((currentMilli - step).coerceAtLeast(0)) },
                        enabled = currentMilli > 0,
                        modifier = Modifier.testTag("cantidad-menos"),
                    ) { Text("−" + quantityPresetLabel(step, product.unit)) }
                    OutlinedButton(
                        onClick = { onSet(currentMilli + step) },
                        modifier = Modifier.testTag("cantidad-mas"),
                    ) { Text("+" + quantityPresetLabel(step, product.unit)) }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Listo") } },
    )
}

@Composable
internal fun AddCustomerDialog(onDismiss: () -> Unit, onConfirm: (String, String) -> Unit) {
    var name by rememberSaveable { mutableStateOf("") }
    var phone by rememberSaveable { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Nuevo cliente de fiado") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("Se guarda en el servidor. No pidas datos sensibles.", fontSize = 12.sp, color = Muted)
                OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Nombre") })
                OutlinedTextField(
                    phone, { phone = it },
                    singleLine = true,
                    label = { Text("Teléfono (opcional)") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                )
            }
        },
        confirmButton = {
            TextButton(onClick = { onConfirm(name, phone) }, enabled = name.isNotBlank()) {
                Text("Agregar cliente")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancelar") } },
    )
}

@Composable
private fun LinkDialog(code: String, products: List<Product>, onDismiss: () -> Unit, onPick: (Int) -> Unit) {
    var query by rememberSaveable { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Código sin enlazar") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("El código $code no está en el catálogo. Elige el producto para enlazarlo.")
                OutlinedTextField(query, { query = it }, singleLine = true, label = { Text("Buscar producto") })
                LazyColumn(Modifier.heightIn(max = 280.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    items(products.filter { it.name.contains(query, ignoreCase = true) }, key = { it.id }) { product ->
                        TextButton(onClick = { onPick(product.id) }, modifier = Modifier.fillMaxWidth()) {
                            Text(product.name)
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Cancelar") } },
    )
}

@Composable
internal fun SaleScreen(s: ShopState, vm: ShopViewModel) {
    val sale = s.sale ?: return
    var confirmCancel by remember(sale.id) { mutableStateOf(false) }
    var reportOpen by remember(sale.id) { mutableStateOf(false) }
    var receiptOpen by remember(sale.id) { mutableStateOf(false) }
    if (reportOpen) {
        var note by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { if (!s.busy) reportOpen = false },
            title = { Text("Reportar problema") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    MutedText(
                        "Cuéntanos qué pasó con este cobro PEY. El ticket queda en el servidor para que el dueño lo revise.",
                        12,
                    )
                    // Ancho fijo: fillMaxWidth directo en el diálogo dispara un ciclo de
                    // medida en Robolectric y las pruebas Compose nunca quedan ociosas.
                    OutlinedTextField(
                        note, { note = it },
                        Modifier.width(240.dp).testTag("ticket-nota"),
                        label = { Text("Nota (opcional)") },
                        enabled = !s.busy,
                        maxLines = 3,
                        shape = RoundedCornerShape(16.dp),
                    )
                }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        reportOpen = false
                        vm.reportTicket(sale.id, note)
                    },
                    enabled = !s.busy,
                    modifier = Modifier.testTag("crear-ticket"),
                ) { Text("Crear ticket") }
            },
            dismissButton = { TextButton(onClick = { reportOpen = false }) { Text("Cancelar") } },
        )
    }
    if (receiptOpen) {
        val context = LocalContext.current
        val storeName = s.bootstrap?.store?.name ?: s.profile?.name ?: "Mi negocio"
        AlertDialog(
            onDismissRequest = { receiptOpen = false },
            title = { Text(receiptHeadline(sale)) },
            text = {
                Column(
                    Modifier.width(260.dp).verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    if (s.simulated) MutedText("SIMULADO · Sin dinero real")
                    receiptRows(storeName, sale).forEach { row -> ReceiptInfoRow(row.label, row.value) }
                    MutedText("Comparte la imagen o el PDF del comprobante.", 12)
                }
            },
            confirmButton = {
                Column(Modifier.width(220.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = {
                            receiptOpen = false
                            shareReceipt(context, sale, storeName, pdf = false)?.let(vm::message)
                        },
                        enabled = !s.busy,
                        modifier = Modifier.fillMaxWidth().testTag("compartir-imagen"),
                    ) { Text("Compartir imagen", textAlign = TextAlign.Center) }
                    OutlinedButton(
                        onClick = {
                            receiptOpen = false
                            shareReceipt(context, sale, storeName, pdf = true)?.let(vm::message)
                        },
                        enabled = !s.busy,
                        modifier = Modifier.fillMaxWidth().testTag("compartir-pdf"),
                    ) { Text("Compartir PDF", textAlign = TextAlign.Center) }
                    TextButton(
                        onClick = { receiptOpen = false },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Cerrar") }
                }
            },
        )
    }
    if (confirmCancel && sale.canCancelPey) {
        AlertDialog(
            onDismissRequest = { if (!s.busy) confirmCancel = false },
            title = { Text("¿Cancelar este cobro?") },
            text = { Text("Cancela solo si el cliente no ha pagado. No se devuelve dinero. Un pago posterior se revisará por separado.") },
            confirmButton = {
                TextButton(onClick = { confirmCancel = false; vm.cancelPeySale() }, enabled = !s.busy) {
                    Text("Sí, cancelar cobro")
                }
            },
            dismissButton = { TextButton(onClick = { confirmCancel = false }) { Text("Seguir esperando") } },
        )
    }
    val settled = sale.settled
    var now by remember { mutableDoubleStateOf(System.currentTimeMillis() / 1000.0) }
    LaunchedEffect(sale.id, settled) {
        while (!settled) {
            now = System.currentTimeMillis() / 1000.0
            delay(1_000)
        }
    }
    val qr = rememberQrBitmap(sale.qrImage)
    val receiptList = rememberLazyListState()
    LaunchedEffect(sale.id, sale.status) {
        if (sale.status == "paid_pey") receiptList.scrollToItem(0)
    }

    LazyColumn(
        state = receiptList,
        contentPadding = PaddingValues(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        item {
            val colors = MaterialTheme.colorScheme
            val accent = when {
                sale.status == "paid_pey" || (sale.status == "paid_cash" && !sale.pendingServerSync) -> Green
                sale.pendingServerSync || sale.status in setOf("pending", "por_conciliar", "expired") -> Amber
                sale.status == "failed" -> colors.error
                else -> colors.primary
            }
            val icon = when {
                sale.status == "paid_pey" || (sale.status == "paid_cash" && !sale.pendingServerSync) -> Icons.Outlined.CheckCircle
                sale.pendingServerSync || sale.status in setOf("pending", "por_conciliar", "expired") -> Icons.Outlined.Schedule
                sale.status == "failed" || sale.status == "canceled" -> Icons.Outlined.Info
                else -> Icons.AutoMirrored.Outlined.ReceiptLong
            }
            Surface(
                modifier = Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite },
                shape = RoundedCornerShape(18.dp),
                color = accent.copy(alpha = .09f).compositeOver(Color.White),
                contentColor = colors.onSurface,
                border = BorderStroke(1.dp, colors.outlineVariant),
            ) {
                Column(
                    Modifier.padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Icon(icon, null, Modifier.size(32.dp), tint = accent)
                    Text(saleHeadline(sale), style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
                    if (sale.paymentMethod == PAYMENT_PEY && sale.status == "pending") {
                        Text("Espera la confirmación antes de entregar la compra.", style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
        }
        item {
            Panel {
                val displayCents = if (sale.paymentMethod == PAYMENT_PEY) sale.chargedCents else sale.totalCents
                Text(
                    when {
                        settled && sale.paymentMethod == PAYMENT_PEY -> "Monto recibido"
                        sale.status == "credit" -> "Importe fiado"
                        settled -> "Total cobrado"
                        sale.paymentMethod == PAYMENT_PEY -> "Monto a cobrar"
                        else -> "Total de la venta"
                    },
                    Modifier.fillMaxWidth(),
                    textAlign = TextAlign.Center,
                )
                Text(
                    moneyOrUnavailable(displayCents),
                    Modifier.fillMaxWidth(),
                    fontSize = 40.sp,
                    fontWeight = FontWeight.Bold,
                    textAlign = TextAlign.Center,
                )
                HorizontalDivider()
                ReceiptInfoRow("Forma de pago", methodLabel(sale.paymentMethod))
                ReceiptInfoRow("Estado", saleStatusLabel(sale))
                if (sale.paymentMethod == PAYMENT_PEY && sale.chargedCents > 0 && sale.chargedCents != sale.totalCents) {
                    Text(
                        if (s.simulated) "Monto simulado: ${money(sale.chargedCents)} MXN"
                        else "Modo demo: se cobra ${money(sale.chargedCents)} MXN",
                        fontWeight = FontWeight.Bold,
                        color = Amber,
                        fontSize = 13.sp,
                    )
                    Text("Total de productos: ${money(sale.totalCents)}", fontSize = 12.sp, color = Muted)
                }
                Text("Venta: ${sale.id}", fontSize = 11.sp, color = Muted)
                sale.qrId?.let { Text("QR PEY: $it", fontSize = 11.sp, color = Muted) }
                sale.txId?.let { Text("Folio PEY: $it", fontSize = 11.sp, color = Muted) }
                sale.note?.let { Text(it, fontSize = 13.sp) }
            }
        }
        if (sale.paymentMethod == PAYMENT_CASH) {
            item {
                Panel {
                    Text("Efectivo", fontWeight = FontWeight.Bold)
                    val received = sale.cashReceivedCents ?: sale.totalCents
                    val change = sale.changeCents ?: (received - sale.totalCents)
                    ReceiptInfoRow("Recibido", money(received))
                    Text(
                        "Cambio: ${money(change)}",
                        fontSize = 26.sp,
                        fontWeight = FontWeight.Bold,
                        color = Green,
                    )
                    MutedText(
                        when {
                            s.simulated -> "Venta de práctica guardada. No hubo pago real."
                            sale.pendingServerSync -> "Cobro registrado en este teléfono. Pendiente de sincronizar con el servidor. No se consultó PEY."
                            else -> "Cobro final registrado por el servidor. No se consultó PEY."
                        },
                        12,
                    )
                }
            }
        }
        if (sale.paymentMethod == PAYMENT_FIADO) {
            item {
                Panel {
                    Text("Crédito del cliente", fontWeight = FontWeight.Bold)
                    ReceiptInfoRow("Cliente", sale.customerName ?: "Cliente #${sale.customerId ?: 0}")
                    ReceiptInfoRow(
                        "Saldo después de la venta",
                        sale.customerBalanceCents?.let { money(it) } ?: "Consultando en el servidor…",
                        strong = true,
                    )
                    MutedText("La venta quedó a crédito. Registra abonos desde la pestaña Fiado.", 12)
                }
            }
        }
        if (sale.paymentMethod == PAYMENT_PEY) {
            if (!settled && sale.status != "canceled") {
                item {
                    Panel {
                        if (s.simulated) {
                            Icon(
                                Icons.Outlined.QrCode2, null,
                                Modifier.size(112.dp).align(Alignment.CenterHorizontally),
                                tint = Violet,
                            )
                            Text(
                                "SIMULADO · Este símbolo no sirve para pagar",
                                Modifier.fillMaxWidth(),
                                textAlign = TextAlign.Center,
                            )
                        } else if (canDisplayQr(sale, now, s.qrHidden) && qr != null) {
                            Image(qr, "QR CoDi de esta venta", Modifier.fillMaxWidth().aspectRatio(1f).padding(10.dp))
                        } else {
                            Text(
                                if (s.qrHidden) "QR oculto en este teléfono."
                                else "QR no disponible o vencido. Conserva esta venta; no generes otro cobro.",
                            )
                        }
                        Text("Monto a cobrar", Modifier.fillMaxWidth(), textAlign = TextAlign.Center)
                        Text(
                            moneyOrUnavailable(sale.chargedCents),
                            Modifier.fillMaxWidth(),
                            fontSize = 40.sp,
                            fontWeight = FontWeight.Bold,
                            textAlign = TextAlign.Center,
                        )
                    }
                }
            }
            item {
                Text(
                    when (sale.status) {
                        "paid_pey" -> if (s.simulated) "Confirmación simulada. No hubo pago."
                        else "Pago confirmado por el servidor con PEY."
                        "por_conciliar" -> "El pago está por conciliar. Consultaremos de nuevo; no vuelvas a cobrar."
                        "failed" -> "PEY rechazó el cobro. No se generó un pago."
                        "canceled" -> "La venta fue cancelada."
                        "expired" -> "Cobro vencido. Un pago tardío todavía puede llegar; conservamos la referencia."
                        else -> "Esperando confirmación del servidor…"
                    },
                    color = Muted,
                    fontSize = 13.sp,
                )
            }
            if (canReportTicket(sale)) {
                item {
                    OutlinedButton(
                        onClick = { reportOpen = true },
                        enabled = !s.busy,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp).testTag("reportar-problema"),
                    ) { Text("Reportar problema") }
                }
            }
        }
        if (canShareReceipt(sale)) {
            item {
                OutlinedButton(
                    onClick = { receiptOpen = true },
                    enabled = !s.busy,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp).testTag("compartir-comprobante"),
                ) {
                    Icon(Icons.Outlined.Share, null, Modifier.size(18.dp))
                    Spacer(Modifier.width(8.dp))
                    Text("Compartir comprobante")
                }
            }
        }
        item {
            if (sale.canCancelPey) {
                OutlinedButton(
                    onClick = { confirmCancel = true }, enabled = !s.busy,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp),
                ) { Text("Cancelar cobro") }
            }
        }
        item {
            if (settled) {
                Button(
                    onClick = vm::newSale,
                    enabled = !s.busy,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
                    shape = RoundedCornerShape(16.dp),
                ) { Text("Nuevo cobro") }
            } else if (sale.failed || sale.status == "canceled" || sale.status == "expired") {
                Button(
                    onClick = vm::dismissSale,
                    enabled = !s.busy,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
                    shape = RoundedCornerShape(16.dp),
                ) { Text(if (sale.status == "expired") "Nuevo cobro" else "Volver al carrito") }
            } else {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    OutlinedButton(
                        onClick = vm::checkNow,
                        enabled = !s.busy,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp),
                    ) { Text("Consultar estado") }
                    if (s.simulated) {
                        Button(onClick = vm::simulatePayment, modifier = Modifier.fillMaxWidth()) {
                            Text("Simular confirmación · sin dinero")
                        }
                    } else if (!s.qrHidden) {
                        TextButton(onClick = vm::hideQr, enabled = !s.busy, modifier = Modifier.fillMaxWidth()) {
                            Text("Dejar de mostrar QR")
                        }
                    }
                    MutedText("El QR y una captura del cliente no prueban el pago. Solo el servidor puede confirmarlo.", 12)
                }
            }
        }
    }
}

@Composable
private fun ReceiptInfoRow(label: String, value: String, strong: Boolean = false) {
    if (LocalDensity.current.fontScale < 1.5f) {
        InfoRow(label, value, strong)
    } else {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(label, color = Muted, fontSize = 14.sp)
            Text(value, fontSize = 14.sp, fontWeight = if (strong) FontWeight.Bold else FontWeight.SemiBold)
        }
    }
}

private fun saleHeadline(sale: Sale): String = when (sale.status) {
    "paid_cash" -> if (sale.pendingServerSync) "Venta guardada en el teléfono" else "Cobro en efectivo registrado"
    "paid_pey" -> "Pago CoDi confirmado"
    "pending" -> "CoDi pendiente de pago"
    "expired" -> "Cobro CoDi vencido"
    "credit" -> "Fiado registrado"
    "failed" -> "El pago no se completó"
    "canceled" -> "Venta cancelada"
    "por_conciliar" -> "Pago por conciliar"
    else -> "Cobro con PEY"
}
