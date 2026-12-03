package mx.abarpay.mobile

import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import mx.abarpay.mobile.persistence.KeyProvider
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.UUID
import java.util.concurrent.TimeUnit
import javax.crypto.KeyGenerator

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h844dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class LinkedFiadoScreenTest {
    @get:Rule val compose = createComposeRule()

    @Test fun cashRetrySurvivesReopeningAndSettlementUsesRemainingBalance() {
        MockWebServer().use { server ->
            val base = server.url("/").toString().trimEnd('/')
            val actor = UUID.randomUUID().toString()
            val app = RuntimeEnvironment.getApplication()
            val secret = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
            val keyProvider = object : KeyProvider {
                override fun getOrCreate() = secret
            }
            val auth = object : OwnerAuth {
                override suspend fun accessToken() = "synthetic-token"
                override suspend fun startEnrollment(phone: String, inviteToken: String?): String = error("Already enrolled")
                override suspend fun verifyEnrollment(challengeId: String, code: String) = Unit
            }
            val version = mutableIntStateOf(0)
            val api = EmployeeApi(base, auth)
            val directory = """{"items":[{"id":"cliente","name":"Cliente SIMULADO"}]}"""
            fun reply(json: String, status: Int = 200) {
                server.enqueue(MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(json))
            }
            fun nextRequest() = checkNotNull(server.takeRequest(5, TimeUnit.SECONDS))
            reply(directory)
            compose.setContent {
                key(version.intValue) {
                    val journal = LinkedWorkspaceJournal(app, base, "negocio", actor, "fiado", keyProvider)
                    LinkedFiadoScreen(api, base, "negocio", "Negocio SIMULADO", actor, {}, journalOverride = journal)
                }
            }
            awaitText("Cliente SIMULADO")
            assertEquals("/api/mobile/negocio/fiado/customers", nextRequest().path)
            reply("""{"balanceCents":10000}""")
            click("Cliente SIMULADO")
            awaitText("Saldo pendiente " + money(10000))
            nextRequest()

            click("Efectivo")
            compose.onNodeWithTag("fiado-importe").performScrollTo().performTextInput("25")
            reply("""{"detail":"Respuesta no confirmada"}""", 503)
            click("Registrar abono")
            awaitText("Confirmar registro pendiente")
            val first = nextRequest()
            val body = first.body.readUtf8()
            assertEquals("cash", JSONObject(body).getString("paymentMethod"))
            assertEquals(2500, JSONObject(body).getInt("amountCents"))

            compose.runOnIdle { version.intValue++ }
            awaitText("Confirmar registro pendiente")
            reply("""{"id":"abono"}""")
            server.enqueue(MockResponse().setBody(directory).setBodyDelay(250, TimeUnit.MILLISECONDS))
            click("Confirmar registro pendiente")
            awaitText("Abono registrado.")
            val replay = nextRequest()
            assertEquals(first.getHeader("Idempotency-Key"), replay.getHeader("Idempotency-Key"))
            assertEquals(body, replay.body.readUtf8())
            assertEquals("/api/mobile/negocio/fiado/customers", nextRequest().path)
            awaitText("Cliente SIMULADO")

            reply("""{"balanceCents":7500}""")
            click("Cliente SIMULADO")
            awaitText("Saldo pendiente " + money(7500))
            nextRequest()
            click("Liquidar saldo")
            click("Transferencia")
            compose.onNodeWithText("Importe a liquidar: " + money(7500)).performScrollTo().assertIsDisplayed()
            reply("""{"id":"liquidacion"}""")
            reply("""{"balanceCents":0}""")
            click("Confirmar liquidación")
            awaitText("Saldo liquidado.")
            awaitText("El cliente no tiene saldo pendiente.")
            val settled = nextRequest()
            assertNotEquals(first.getHeader("Idempotency-Key"), settled.getHeader("Idempotency-Key"))
            val settlement = JSONObject(settled.body.readUtf8())
            assertEquals(7500, settlement.getInt("amountCents"))
            assertEquals("transfer", settlement.getString("paymentMethod"))
            assertEquals(true, settlement.getBoolean("settleBalance"))
        }
    }

    @Test fun chargeAboveLimitRequestsApprovalAndKeepsTheBalance() {
        MockWebServer().use { server ->
            val base = server.url("/").toString().trimEnd('/')
            val actor = UUID.randomUUID().toString()
            val app = RuntimeEnvironment.getApplication()
            val secret = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
            val keyProvider = object : KeyProvider {
                override fun getOrCreate() = secret
            }
            val auth = object : OwnerAuth {
                override suspend fun accessToken() = "synthetic-token"
                override suspend fun startEnrollment(phone: String, inviteToken: String?): String = error("Already enrolled")
                override suspend fun verifyEnrollment(challengeId: String, code: String) = Unit
            }
            fun reply(json: String) = server.enqueue(MockResponse().setBody(json))
            fun nextRequest() = checkNotNull(server.takeRequest(5, TimeUnit.SECONDS))
            reply("""{"items":[{"id":"cliente","name":"Cliente SIMULADO"}]}""")
            val journal = LinkedWorkspaceJournal(app, base, "negocio", actor, "fiado", keyProvider)
            val api = EmployeeApi(base, auth)
            compose.setContent {
                LinkedFiadoScreen(api, base, "negocio", "Negocio SIMULADO", actor, {},
                    journalOverride = journal)
            }
            awaitText("Cliente SIMULADO")
            nextRequest()
            reply("""{"balanceCents":4000,"creditLimitCents":5000,"dueDays":7,"overrideRequests":[]}""")
            click("Cliente SIMULADO")
            awaitText("Límite de fiado " + money(5000))
            nextRequest()
            click("Cargo manual")
            awaitText("Plazo habitual: 7 días")
            compose.onNodeWithTag("fiado-importe").performScrollTo().performTextInput("25")
            compose.onNode(hasText("Concepto") and hasSetTextAction()).performScrollTo().performTextInput("Cargo QA")
            reply("""{"id":"solicitud"}""")
            reply("""{"balanceCents":4000,"creditLimitCents":5000,"dueDays":7,"overrideRequests":[{"id":"solicitud"}]}""")
            click("Solicitar autorización")
            awaitText("Solicitud enviada. El cargo queda pendiente hasta que el dueño lo autorice.")
            awaitText("1 cargo pendiente de autorización")
            awaitText("Saldo pendiente " + money(4000))
            val submitted = nextRequest()
            assertEquals("/api/mobile/negocio/fiado/customers/cliente/override-requests", submitted.path)
            val body = JSONObject(submitted.body.readUtf8())
            assertEquals(2500, body.getInt("amountCents"))
            assertEquals("Cargo QA", body.getString("note"))
        }
    }

    private fun click(text: String) = compose.onNodeWithText(text).performScrollTo().performClick()

    private fun awaitText(text: String) {
        compose.waitUntil(conditionDescription = "visible text: $text", timeoutMillis = 5_000) {
            compose.onAllNodes(hasText(text)).fetchSemanticsNodes().isNotEmpty()
        }
    }
}
