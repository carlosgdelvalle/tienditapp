package mx.abarpay.mobile

import androidx.compose.ui.test.*
import org.junit.Test

/** Inicio muestra el nombre del negocio y conserva los términos de inventario y fiado. */
class CopyV3UiTest : AppUiTest() {
    @Test fun homeAndInventoryUseGenericBusinessCopy() {
        loginOwner()
        compose.onNodeWithText("Mi negocio").assertExists()
        compose.onNodeWithText("Tu tiendita").assertDoesNotExist()
        scrollToTag("card-stock")
        compose.onNodeWithText("Inventario bajo", substring = true).assertExists()
        compose.onNodeWithText("Stock bajo").assertDoesNotExist()
        // «Fiado» se conserva tal cual.
        compose.onNodeWithTag("tab-Fiado").assertExists()
        scrollToTag("card-fiado").assertTextContains("Fiado por cobrar")
        // Badges de existencias con «disponibles».
        compose.onNodeWithTag("tab-Inventario").performClick()
        compose.waitUntil(15_000) { !model().ui.value.busy }
        scrollToText("24 unidades disponibles")
        compose.onNodeWithText("24 unidades disponibles").assertExists()
        compose.onNodeWithText("Inventario bajo").assertDoesNotExist()
    }
}
