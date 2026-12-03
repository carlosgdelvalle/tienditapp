package mx.abarpay.mobile

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ReceiptLong
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Checklist
import androidx.compose.material.icons.outlined.ChevronRight
import androidx.compose.material.icons.outlined.Groups
import androidx.compose.material.icons.outlined.Inventory2
import androidx.compose.material.icons.outlined.Payments
import androidx.compose.material.icons.outlined.PointOfSale
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

@Composable
internal fun HomeScreen(
    s: ShopState,
    vm: ShopViewModel,
    startCheckout: () -> Unit,
    openCash: (() -> Unit)?,
    openInventory: (() -> Unit)?,
    openFiado: (() -> Unit)?,
    openSettings: () -> Unit,
) {
    val employee = s.employee
    val owner = employee?.isOwner != false
    val canSell = canUseTabs(employee, TAB_SELL)
    val storeName = s.profile?.name?.takeIf { it.isNotBlank() }
        ?: s.bootstrap?.store?.name?.takeIf { it.isNotBlank() }
        ?: COPY_HOME_TITLE
    val lowStock = s.bootstrap?.products.orEmpty().filter { it.isLowStock }
    var expenseOpen by rememberSaveable { mutableStateOf(false) }

    if (expenseOpen) {
        RegisterExpenseDialog(
            busy = s.busy,
            draft = s.expenseDraft,
            onVoice = vm::expenseVoice,
            onDismiss = { expenseOpen = false; vm.clearExpenseDraft() },
            onSave = { cents, note -> expenseOpen = false; vm.addExpense(cents, note) },
        )
    }

    LazyColumn(
        Modifier.fillMaxSize().background(Color.White),
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(
                        "Hola, " + (employee?.name ?: "dueño"),
                        style = MaterialTheme.typography.bodyMedium,
                        color = Muted,
                    )
                    Text(
                        if (owner || canSell) storeName else "Tus tareas de hoy",
                        Modifier.semantics { heading() },
                        style = MaterialTheme.typography.headlineMedium,
                        fontWeight = FontWeight.Bold,
                    )
                }
                if (owner) {
                    IconButton(
                        onClick = openSettings,
                        enabled = !s.busy,
                        modifier = Modifier.testTag("abrir-ajustes"),
                    ) { Icon(Icons.Outlined.Settings, "Ajustes y conexión", tint = Purple) }
                }
            }
        }
        if (canSell) {
            item {
                Action(
                    title = "Cobrar ahora",
                    icon = Icons.Outlined.PointOfSale,
                    subtitle = if (canChoosePaymentMethod(employee, PAYMENT_FIADO)) "Efectivo, CoDi o fiado"
                    else "Efectivo o CoDi",
                    primary = true,
                    modifier = Modifier.testTag("inicio-cobrar"),
                    enabled = !s.busy,
                    onClick = startCheckout,
                )
            }
        }
        if (owner) {
            ownerSections(s, vm, lowStock, openCash, openInventory, openFiado) { expenseOpen = true }
        } else {
            employeeSections(s, employee, lowStock) { expenseOpen = true }
        }
    }
}

private fun LazyListScope.ownerSections(
    s: ShopState,
    vm: ShopViewModel,
    lowStock: List<Product>,
    openCash: (() -> Unit)?,
    openInventory: (() -> Unit)?,
    openFiado: (() -> Unit)?,
    registerExpense: () -> Unit,
) {
    item { TodaySummary(s.report) }
    item {
        HomePanel {
            HomeAmount("Fiado por cobrar", s.report?.fiadoOutstandingCents, Modifier.testTag("card-fiado"))
        }
    }
    item {
        HomePanel("Herramientas") {
            HomeTool("Registrar gasto", Icons.AutoMirrored.Outlined.ReceiptLong, "registrar-gasto", s.busy, registerExpense)
            HomeTool("Tareas del día", Icons.Outlined.Checklist, "abrir-tareas", s.busy, vm::openTasks)
            HomeTool("Tu equipo", Icons.Outlined.Groups, "abrir-equipo", s.busy, vm::openTeam)
            HomeTool("Catálogo", Icons.Outlined.Inventory2, "abrir-catalogo", s.busy, vm::openCatalog)
            if (openInventory != null) {
                HomeTool("Inventario de la tienda", Icons.Outlined.Inventory2, "abrir-inventario-vinculado", s.busy, openInventory)
            }
            if (openFiado != null) {
                HomeTool("Fiado de la tienda", Icons.Outlined.Payments, "abrir-fiado-vinculado", s.busy, openFiado)
            }
            if (openCash != null) {
                HomeTool("Caja en efectivo de la tienda", Icons.Outlined.Payments, "abrir-caja-efectivo", s.busy, openCash)
            }
        }
    }
    item {
        val pending = pendingInvites(s.team)
        val recent = recentAdjustments(s.inventory)
        HomePanel("Actividad de la tienda") {
            if (lowStock.isEmpty() && pending == 0 && recent.isEmpty()) {
                MutedText("Sin novedades por ahora.")
            }
            if (lowStock.isNotEmpty()) {
                LowStockList(lowStock, limit = 3)
            }
            if (pending > 0) {
                HomeDetail(
                    title = "Invitaciones",
                    detail = if (pending == 1) "1 invitación pendiente de aceptar" else "$pending invitaciones pendientes",
                )
            }
            recent.forEach { item ->
                val who = item.lastUpdatedByName?.let { name ->
                    item.lastUpdatedByNickname?.takeIf { it.isNotBlank() }?.let { "$name · $it" } ?: name
                } ?: "Sin datos"
                HomeDetail(item.name, "Ajuste reciente · $who")
            }
        }
    }
    item { TextButton(onClick = vm::refresh, enabled = !s.busy) { Text("Actualizar información") } }
}

@Composable
private fun TodaySummary(report: Report?) {
    HomePanel("Cobrado hoy", background = Lavender) {
        Text(
            report?.collectedCents?.let(::money) ?: "Sin datos disponibles",
            Modifier.testTag("card-cobrado"),
            style = if (report == null) MaterialTheme.typography.bodyMedium else MaterialTheme.typography.headlineLarge,
            fontWeight = FontWeight.Bold,
        )
        if (report != null) {
            HomeAmount("Efectivo", report.cashCents)
            HomeAmount("CoDi", report.peyCents)
            HorizontalDivider(color = SoftViolet)
            HomeAmount(
                label = "Ventas de hoy",
                cents = report.totalCents,
                modifier = Modifier.testTag("card-ventas"),
                detail = if (report.salesCount == 1) "1 venta" else "${report.salesCount} ventas",
            )
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun HomeAmount(label: String, cents: Long?, modifier: Modifier = Modifier, detail: String? = null) {
    FlowRow(
        modifier.fillMaxWidth().semantics(mergeDescendants = true) {},
        horizontalArrangement = Arrangement.spacedBy(12.dp, Alignment.Start),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Column(Modifier.weight(1f).align(Alignment.CenterVertically)) {
            Text(label, style = MaterialTheme.typography.bodyMedium)
            if (detail != null) MutedText(detail)
        }
        Text(
            cents?.let(::money) ?: "—",
            Modifier.align(Alignment.CenterVertically),
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.Bold,
        )
    }
}

@Composable
private fun HomePanel(
    title: String? = null,
    background: Color = Color.White,
    content: @Composable ColumnScope.() -> Unit,
) {
    Surface(
        Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(18.dp),
        border = BorderStroke(1.dp, SoftViolet),
        color = background,
        contentColor = Purple,
    ) {
        Column(
            Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (title != null) {
                Text(
                    title,
                    Modifier.semantics { heading() },
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                )
            }
            content()
        }
    }
}

@Composable
private fun HomeTool(label: String, icon: ImageVector, tag: String, busy: Boolean, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().testTag(tag),
        enabled = !busy,
        shape = RoundedCornerShape(12.dp),
        color = Lavender,
        contentColor = if (busy) Muted else Purple,
    ) {
        Row(
            Modifier.heightIn(min = 48.dp).padding(horizontal = 12.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Icon(icon, null, Modifier.size(20.dp))
            Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            Icon(Icons.Outlined.ChevronRight, null, Modifier.size(18.dp))
        }
    }
}

@Composable
private fun HomeDetail(title: String, detail: String) {
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
        MutedText(detail)
    }
}

@Composable
private fun LowStockList(products: List<Product>, limit: Int) {
    Column(Modifier.testTag("card-stock"), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            "$COPY_LOW_STOCK · ${products.size}",
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Bold,
            color = Amber,
        )
        products.take(limit).forEach { product ->
            HomeDetail(product.name, product.availableLabel)
        }
    }
}

private fun LazyListScope.employeeSections(
    s: ShopState,
    employee: Employee,
    lowStock: List<Product>,
    registerExpense: () -> Unit,
) {
    item {
        val tasks = tasksFor(s.tasks, employee)
        HomePanel(title = if (employee.canSell) "Tus tareas de hoy" else null) {
            if (tasks.isEmpty()) {
                MutedText("No tienes tareas asignadas para hoy.")
            }
            tasks.forEach { task ->
                Row(
                    Modifier.fillMaxWidth().testTag("tarea-empleado-" + task.id),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Icon(Icons.Outlined.CheckCircle, null, Modifier.size(18.dp), tint = Green)
                    Text(task.title, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                }
            }
        }
    }
    item { HomeTool("Registrar gasto", Icons.AutoMirrored.Outlined.ReceiptLong, "registrar-gasto", s.busy, registerExpense) }
    item {
        HomePanel {
            if (lowStock.isEmpty()) MutedText("Sin alertas de inventario.")
            else LowStockList(lowStock, limit = 6)
            if (lowStock.isNotEmpty() && employee.canInventory) {
                MutedText("Puedes contar existencias por voz desde Inventario.")
            }
        }
    }
    item {
        HomePanel("Tus permisos") {
            PermissionLine("Cobrar", employee.canSell)
            PermissionLine("Fiado", employee.canFiado)
            PermissionLine("Inventario", employee.canInventory)
            HorizontalDivider(color = Lavender)
            InfoRow("Reportes", "Solo el dueño")
        }
    }
}

@Composable
private fun PermissionLine(label: String, allowed: Boolean) {
    Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
        Text(
            if (allowed) "Sí" else "No",
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Bold,
            color = if (allowed) Green else Muted,
        )
    }
}
