package mx.abarpay.mobile

import androidx.compose.ui.test.*
import org.junit.Test

class OwnerHomeUiTest : AppUiTest() {
    @Test fun ownerHomeSeparatesCollectedAndOwedAndOpensCheckoutDirectly() {
        loginOwner()
        compose.onNodeWithText("Cobrado hoy").assertIsDisplayed()
        compose.onNodeWithTag("card-cobrado").assertTextEquals("$0.00")
        compose.onNodeWithText("Efectivo").assertExists()
        compose.onNodeWithText("CoDi").assertExists()
        compose.onNodeWithTag("card-ventas").assertTextContains("0 ventas")
        scrollToTag("card-fiado").assertTextContains("$35.00")
        scrollToTag("card-stock").assertExists()
        compose.onNodeWithText("Cobros PEY por conciliar").assertDoesNotExist()

        scrollToTag("inicio-cobrar").performClick()
        compose.onNodeWithText("Buscar producto").assertIsDisplayed()
        compose.onNodeWithTag("tab-Inicio").performClick()
        scrollToTag("abrir-ajustes").performClick()
        compose.onNodeWithText("Ajustes").assertExists()
        compose.onNodeWithText("Tu negocio").assertExists()
    }
}
