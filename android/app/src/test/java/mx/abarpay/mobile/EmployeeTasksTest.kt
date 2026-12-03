package mx.abarpay.mobile

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.Density
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h844dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class EmployeeTasksTest {
    @get:Rule val compose = createComposeRule()

    @Test fun overdueTaskCanBeRetriedAndCompletedAtDoubleTextSize() {
        MockWebServer().use { server ->
            fun reply(json: String, status: Int = 200) {
                server.enqueue(MockResponse().setResponseCode(status).setBody(json))
            }
            fun nextRequest() = checkNotNull(server.takeRequest(5, TimeUnit.SECONDS))
            val auth = object : OwnerAuth {
                override suspend fun accessToken() = "synthetic-token"
                override suspend fun startEnrollment(phone: String, inviteToken: String?): String = error("Already enrolled")
                override suspend fun verifyEnrollment(challengeId: String, code: String) = Unit
            }
            val api = EmployeeApi(server.url("/").toString(), auth)
            val task = """{"id":"conteo","title":"Revisar exhibidor","dueDate":"2026-12-02","status":"overdue"}"""
            reply("""{"items":[$task]}""")
            compose.setContent {
                val density = LocalDensity.current
                CompositionLocalProvider(LocalDensity provides Density(density.density, 2f)) {
                    EmployeeLayout { EmployeeTasks(api, "negocio", 0) }
                }
            }
            awaitText("Vencida · 02/12/2026")
            assertEquals("/api/employee/negocio/tasks?include_completed=true", nextRequest().path)

            reply("""{"detail":"Respuesta no confirmada. Intenta de nuevo."}""", 503)
            click("Marcar como completada")
            awaitText("Respuesta no confirmada. Intenta de nuevo.")
            val attempt = nextRequest()
            assertEquals("POST", attempt.method)
            assertEquals("/api/employee/negocio/tasks/conteo/complete", attempt.path)
            compose.onNodeWithText("Marcar como completada").performScrollTo().assertIsDisplayed()

            reply(task.replace("overdue", "completed"))
            click("Marcar como completada")
            awaitText("Tarea completada: Revisar exhibidor")
            assertEquals(attempt.path, nextRequest().path)
            compose.onNodeWithText("Marcar como completada").assertDoesNotExist()
            awaitText("No tienes tareas pendientes.")
            click("Ver tareas completadas")
            compose.onNodeWithText("Revisar exhibidor").performScrollTo().assertIsDisplayed()
        }
    }

    private fun awaitText(text: String) {
        compose.waitUntil(5_000) { compose.onAllNodes(hasText(text)).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun click(text: String) = compose.onNodeWithText(text).performScrollTo().performClick()
}
