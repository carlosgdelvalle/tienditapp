package mx.abarpay.mobile

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollToNode
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h844dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class OfflineCashCopyUiTest {
    @get:Rule val compose = createComposeRule()

    @Test fun pendingCashCopyNeverClaimsServerAcknowledgment() {
        val app = RuntimeEnvironment.getApplication()
        app.getSharedPreferences("development_session", 0).edit().clear().commit()
        val vm = ShopViewModel(app)
        val sale = Sale(
            id = "sale_offline",
            totalCents = 1800,
            chargedCents = 2000,
            status = "paid_cash",
            paymentMethod = PAYMENT_CASH,
            cashReceivedCents = 2000,
            changeCents = 200,
            offlineEventId = "01HXOFFLINE0000000000000001",
        )
        compose.setContent {
            SaleScreen(ShopState(simulated = false, sale = sale), vm)
        }

        compose.onNodeWithText("Venta guardada en el teléfono").assertIsDisplayed()
        scrollTo("Efectivo · pendiente de sincronizar").assertIsDisplayed()
        scrollTo("Cobro registrado en este teléfono. Pendiente de sincronizar con el servidor. No se consultó PEY.")
            .assertIsDisplayed()
        compose.onNodeWithText("Cobro final registrado por el servidor", substring = true).assertDoesNotExist()
        scrollTo("Compartir comprobante").assertIsDisplayed()
        scrollTo("Nuevo cobro").assertIsDisplayed()
    }

    private fun scrollTo(text: String) = compose.onNode(hasScrollToIndexAction())
        .performScrollToNode(hasText(text))
        .let { compose.onNodeWithText(text) }
}
