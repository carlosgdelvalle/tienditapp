package mx.abarpay.mobile

import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.click
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.longClick
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performTouchInput
import org.junit.Assert.assertTrue
import org.junit.Test

class QuickTilesUiTest : AppUiTest() {
    @Test fun tapAddsAndHoldingRemovesOneWithoutAddingAtZero() {
        openCheckout()
        val tile = compose.onNodeWithTag("rapido-product-1")
        val count = compose.onNodeWithTag("rapido-cantidad-1", useUnmergedTree = true)

        tile.performTouchInput { longClick() }
        count.assertDoesNotExist()
        compose.onNodeWithTag("abrir-pago").assertIsNotEnabled()
        assertTrue(model().ui.value.cart.isEmpty())

        repeat(2) { tile.performTouchInput { click() } }
        count.assertTextContains("2 pza")
        tile.performTouchInput { longClick() }
        count.assertTextContains("1 pza")
        compose.onNode(hasText("$18.00") and !hasClickAction()).assertExists()

        tile.performTouchInput { longClick() }
        count.assertDoesNotExist()
        compose.onNodeWithTag("abrir-pago").assertIsNotEnabled()
        assertTrue(model().ui.value.cart.isEmpty())
    }
}
