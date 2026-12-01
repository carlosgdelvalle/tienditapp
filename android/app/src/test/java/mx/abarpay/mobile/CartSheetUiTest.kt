package mx.abarpay.mobile

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * v1.2.1 · carrito como hoja inferior: «Ver carrito» muestra líneas, subtotales y
 * controles grandes; «Seguir cobrando» cierra y «Cobrar» sigue abriendo la hoja de pago.
 */
class CartSheetUiTest : AppUiTest() {
    @Test fun cartSheetShowsLinesAndKeepsPaymentSheet() {
        openCheckout()
        addProduct(times = 2)
        compose.waitUntil(15_000) { model().ui.value.cart.any { it.productId == 1 && it.qtyMilli == 2000 } }

        compose.onNodeWithTag("ver-carrito").performClick()
        compose.onNodeWithTag("hoja-carrito").assertIsDisplayed()
        compose.onNodeWithText("Tu carrito").assertIsDisplayed()
        val inCartSheet = hasAnyAncestor(hasTestTag("hoja-carrito"))
        compose.onNode(hasContentDescription("En el carrito") and inCartSheet).assertExists()
        // Subtotal de la línea y total fijo, ambos dentro de la hoja.
        assertTrue(
            "La hoja debe mostrar el subtotal y el total",
            compose.onAllNodes(hasText("$36.00") and inCartSheet).fetchSemanticsNodes().size == 2,
        )

        compose.onNodeWithTag("carrito-menos-1").performClick()
        compose.waitUntil(15_000) {
            model().ui.value.cart.find { it.productId == 1 }?.qtyMilli == 1000
        }
        compose.onNodeWithTag("carrito-mas-1").performClick()
        compose.waitUntil(15_000) {
            model().ui.value.cart.find { it.productId == 1 }?.qtyMilli == 2000
        }
        compose.onNodeWithTag("quitar-1").performClick()
        compose.waitUntil(15_000) { model().ui.value.cart.isEmpty() }
        compose.onNodeWithText("Tu carrito está vacío.").assertExists()

        compose.onNodeWithTag("seguir-cobrando").performClick()
        compose.waitUntil(15_000) {
            compose.onAllNodesWithTag("hoja-carrito").fetchSemanticsNodes().isEmpty()
        }

        // La acción de la barra fija abre los métodos de pago.
        addProduct()
        compose.waitUntil(15_000) { model().ui.value.cart.isNotEmpty() }
        compose.onNodeWithTag("abrir-pago").performClick()
        compose.onNodeWithText("Cómo te pagan").assertExists()
        compose.onNodeWithTag("pago-efectivo").assertExists()
    }
}
