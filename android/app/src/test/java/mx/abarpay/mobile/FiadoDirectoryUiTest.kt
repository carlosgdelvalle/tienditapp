package mx.abarpay.mobile

import androidx.compose.ui.test.*
import org.junit.Test

class FiadoDirectoryUiTest : AppUiTest() {
    @Test fun searchesWithoutExposingIndividualBalancesAndKeepsFilters() {
        loginOwner()
        compose.onNodeWithTag("tab-Fiado").performClick()
        compose.waitUntil(15_000) { !model().ui.value.busy }
        scrollToTag("fiado-cliente-1").assertTextContains("Con saldo")
        compose.onNodeWithText("$35.00").assertDoesNotExist()
        compose.onNodeWithText("555-000-0001").assertDoesNotExist()
        scrollToTag("fiado-filtro-OPEN").performClick()
        compose.onNodeWithTag("fiado-cliente-2").assertDoesNotExist()
        scrollToTag("fiado-buscar").performTextInput("dona mari")
        scrollToTag("fiado-cliente-1").performClick()
        scrollToText("Saldo pendiente")
        compose.onNodeWithText("$35.00").assertExists()
        compose.onNodeWithText("Preparar recordatorio").assertDoesNotExist()

        scrollToText("Volver a fiado").performClick()
        scrollToTag("fiado-buscar").assertTextContains("dona mari")
        scrollToTag("fiado-filtro-OPEN").assertIsSelected()
        compose.onNodeWithText("$35.00").assertDoesNotExist()
    }
}
