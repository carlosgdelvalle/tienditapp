package mx.abarpay.mobile

import androidx.compose.ui.test.*
import org.junit.Test

class FiadoReminderUiTest : AppUiTest() {
    @Test fun ownerPreviewsAnOptInReminderWithoutIncludingTheBalance() {
        loginOwner()
        compose.onNodeWithTag("tab-Fiado").performClick()
        compose.waitUntil(15_000) { !model().ui.value.busy }
        scrollToTag("fiado-cliente-1").performClick()
        compose.waitUntil(15_000) { model().ui.value.customerDetail != null && !model().ui.value.busy }
        compose.onNodeWithText("Preparar recordatorio").assertDoesNotExist()
        compose.runOnIdle { model().updateFiadoContact(1, "+525550000001", true) }
        compose.waitUntil(15_000) {
            model().ui.value.customerDetail?.customer?.remindersConsent == true && !model().ui.value.busy
        }
        scrollToText("Preparar recordatorio").performClick()
        compose.onNodeWithText("Revisar recordatorio").assertExists()
        val inPreview = hasAnyAncestor(isDialog())
        compose.onNode(hasText("+525550000001") and inPreview).assertIsDisplayed()
        val message = compose.onNodeWithText("recordarte tu cuenta", substring = true)
        message.assertIsDisplayed()
        message.assert(!hasText("$35.00", substring = true))
        compose.onNodeWithText("Simular recordatorio").performClick()
        compose.onNodeWithText("Recordatorio SIMULADO. No se envió ningún mensaje.").assertExists()
    }
}
