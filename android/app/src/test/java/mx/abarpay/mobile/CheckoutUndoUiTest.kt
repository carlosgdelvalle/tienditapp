package mx.abarpay.mobile

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import org.junit.Test

/**
 * El aviso «Deshacer» quita la última unidad agregada desde Rápidos.
 */
class CheckoutUndoUiTest : AppUiTest() {
    @Test fun addingShowsUndoAndUndoRemovesLastUnit() {
        openCheckout()
        addProduct()
        compose.waitUntil(15_000) { model().ui.value.cart.any { it.productId == 1 && it.qtyMilli == 1000 } }

        compose.onNodeWithTag("rapido-product-1")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, "1 pza en el carrito"))
        compose.onNodeWithTag("rapido-cantidad-1", useUnmergedTree = true).assertTextContains("1 pza")
        compose.onNodeWithTag("aviso-deshacer").assertIsDisplayed()
        compose.onNodeWithTag("deshacer-agregado").assertIsDisplayed()
        capture("09-cobrar-agregado")

        compose.onNodeWithTag("deshacer-agregado").performClick()
        compose.waitUntil(15_000) { model().ui.value.cart.isEmpty() }
        compose.onNodeWithTag("aviso-deshacer").assertDoesNotExist()
        compose.onNodeWithTag("rapido-product-1")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, "sin agregar"))
    }
}
