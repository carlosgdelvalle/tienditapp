package mx.abarpay.mobile

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@Composable
internal fun EmployeeTasks(api: EmployeeApi, tenantId: String, accessRevision: Int) {
    val scope = rememberCoroutineScope()
    var tasks by remember(api) { mutableStateOf<List<EmployeeTask>?>(null) }
    var loading by remember(api) { mutableStateOf(false) }
    var working by remember(api) { mutableStateOf<String?>(null) }
    var error by remember(api) { mutableStateOf("") }
    var feedback by remember(api) { mutableStateOf("") }
    var refresh by remember(api) { mutableStateOf(0) }
    var showCompleted by remember(api) { mutableStateOf(false) }

    LaunchedEffect(api, accessRevision, refresh) {
        if (working != null) return@LaunchedEffect
        loading = true
        error = ""
        try {
            tasks = api.tasks(tenantId)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            error = (failure as? ApiFailure)?.message ?: "No se pudieron consultar tus tareas."
        } finally {
            loading = false
        }
    }

    Text("Mis tareas", style = MaterialTheme.typography.titleMedium)
    val pending = tasks.orEmpty().filter { it.status == "open" || it.status == "overdue" }
    val completed = tasks.orEmpty().filter { it.status == "completed" }
    if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (tasks != null && pending.isEmpty() && error.isBlank()) Text("No tienes tareas pendientes.")
    pending.forEach { task ->
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(task.title, style = MaterialTheme.typography.titleSmall)
            task.dueDate?.let {
                val date = it.split("-").asReversed().joinToString("/")
                Text(if (task.status == "overdue") "Vencida · $date" else "Fecha límite · $date")
            }
            OutlinedButton(onClick = {
                working = task.id
                error = ""
                feedback = ""
                scope.launch {
                    try {
                        val saved = api.completeTask(tenantId, task.id)
                        tasks = listOf(saved) + tasks.orEmpty().filterNot { it.id == saved.id }
                        feedback = "Tarea completada: " + task.title
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (failure: Exception) {
                        error = (failure as? ApiFailure)?.message ?: "No se pudo confirmar la tarea. Intenta de nuevo."
                    } finally {
                        working = null
                    }
                }
            }, enabled = !loading && working == null, modifier = Modifier.semantics {
                contentDescription = if (working == task.id) "Confirmando " + task.title
                else "Marcar como completada: " + task.title
            }) {
                Text(if (working == task.id) "Confirmando…" else "Marcar como completada")
            }
        }
    }
    if (feedback.isNotBlank()) Text(feedback, Modifier.semantics { liveRegion = LiveRegionMode.Polite })
    if (error.isNotBlank()) {
        Text(error, Modifier.semantics { liveRegion = LiveRegionMode.Polite }, color = MaterialTheme.colorScheme.error)
        OutlinedButton(onClick = { refresh += 1 }) { Text("Volver a consultar tareas") }
    }
    if (completed.isNotEmpty()) {
        OutlinedButton(onClick = { showCompleted = !showCompleted }) {
            Text(if (showCompleted) "Ocultar tareas completadas" else "Ver tareas completadas")
        }
        if (showCompleted) completed.forEach { Text(it.title) }
    }
}
