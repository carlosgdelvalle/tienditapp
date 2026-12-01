package mx.abarpay.mobile

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class LinkedInventoryTest {
    @Test fun unitsKeepExplicitZeroAndDisallowInvalidPrecision() {
        assertEquals(0, inventoryQuantity("0", "pieza"))
        assertEquals(1250, inventoryQuantity("1,250", "kg"))
        assertNull(inventoryQuantity("1.250", "pieza"))
        assertNull(inventoryQuantity("1.2501", "kg"))
        assertNull(inventoryQuantity("", "kg"))
        assertNull(inventoryQuantity("-2", "pieza"))
        assertNull(inventoryQuantity("2147483.648", "kg"))
    }

    @Test fun anUnknownOutcomeRestoresTheSameKeyPayloadAndRevision() {
        val product = LinkedProduct.from(JSONObject(
            """{"id":"29b4cc17-aecf-4a43-bb1d-e4e3cc67cfee","name":"Frijol","unit":"kg",
                "stockMilli":8000,"minimumMilli":2000,"stockRevision":7,"tracked":true,"priceCents":4000}""",
        ))
        val line = InventoryLine(product, quantity = "0", state = InventoryLineState.UNCONFIRMED)
        val restored = InventoryLine.from(JSONObject(line.json().toString()))
        assertEquals(line.key, restored.key)
        assertEquals(InventoryLineState.UNCONFIRMED, restored.state)
        assertEquals(7L, restored.payload().getLong("expectedRevision"))
        assertEquals(0, restored.payload().getInt("quantityMilli"))
        assertFalse(restored.ready)
        assertTrue(restored.copy(state = InventoryLineState.DRAFT).ready)
    }
}
