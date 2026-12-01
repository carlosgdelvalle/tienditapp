package mx.abarpay.mobile

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performScrollToKey
import androidx.compose.ui.test.performTextInput
import org.junit.Test

/**
 * Cantidad visible en Rápidos y cantidades predefinidas en el catálogo.
 */
class ProductRowAccentUiTest : AppUiTest() {
    @Test fun quickTileShowsQuantityAndCatalogKeepsPresets() {
        openCheckout()
        compose.onNodeWithTag("rapido-product-1")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, "sin agregar"))

        addProduct()
        compose.waitUntil(15_000) { model().ui.value.cart.any { it.productId == 1 && it.qtyMilli == 1000 } }
        compose.onNodeWithTag("rapido-product-1")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, "1 pza en el carrito"))
        compose.onNodeWithTag("rapido-cantidad-1", useUnmergedTree = true).assertTextContains("1 pza")

        addProduct(times = 1)
        compose.waitUntil(15_000) { model().ui.value.cart.any { it.productId == 1 && it.qtyMilli == 2000 } }
        compose.onNodeWithTag("rapido-cantidad-1", useUnmergedTree = true).assertTextContains("2 pza")
        capture("10-fila-acentuada")

        // La búsqueda muestra resultados en filas, con los presets del catálogo.
        scrollToText("Buscar producto").performTextInput("Huevo")
        compose.onNode(hasScrollToIndexAction()).performScrollToKey("product-4")
        compose.onNodeWithTag("preset-4-2000").assertExists()
    }
}
