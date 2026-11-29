package mx.abarpay.mobile

import android.os.Looper
import mx.abarpay.mobile.persistence.KeyProvider
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class CheckoutResponseRegressionTest {
    private val app get() = RuntimeEnvironment.getApplication()
    private val prefs get() = app.getSharedPreferences("development_session", 0)

    @Before fun setUp() {
        assertTrue(prefs.edit().clear().commit())
        assertTrue(
            app.getSharedPreferences("abarpay_owner", 0).edit()
                .putBoolean("onboarded_owner", true)
                .putInt("employee_id", 1)
                .commit()
        )
    }

    private fun keyProvider() = object : KeyProvider {
        private val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        override fun getOrCreate(): SecretKey = key
    }

    private fun bootstrapBody() = """{"store":{"id":"tiendita-esquina","name":"SIMULADO"},
        "products":[{"id":1,"name":"Producto SIMULADO","unit":"pieza","priceCents":1800,"stockMilli":1000}],
        "employees":[{"id":1,"name":"Dueña","role":"owner","canSell":true,"active":true}]}"""

    private fun dispatcher(sales: (RecordedRequest) -> MockResponse, bootstraps: AtomicInteger? = null) =
        object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val response = MockResponse().setHeader("Content-Type", "application/json")
                return when (request.path) {
                    "/api/bootstrap" -> {
                        if (bootstraps == null || bootstraps.incrementAndGet() == 1) {
                            response.setBody(bootstrapBody())
                        } else {
                            response.setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                        }
                    }
                    "/api/sales" -> sales(request)
                    else -> response.setResponseCode(404).setBody("""{"detail":"Sin datos de prueba"}""")
                }
            }
        }

    @Test fun sparsePey502NeverUsesTheCartEstimateAfterRestart() {
        val keys = keyProvider()
        MockWebServer().use { server ->
            server.dispatcher = dispatcher(sales = {
                MockResponse().setHeader("Content-Type", "application/json").setResponseCode(502).setBody(
                    """{"saleId":"sale_sparse","status":"failed","error":"pey_not_configured"}"""
                )
            })
            assertTrue(prefs.edit().putString("server", server.url("/").toString().trimEnd('/')).commit())
            val coordinator = SaleCoordinator(app, keys)
            val vm = ShopViewModel(app, coordinator)
            idleUntil { vm.ui.value.employee != null && !vm.ui.value.busy }
            vm.quantity(1, 1000)
            vm.payPey()
            idleUntil { !vm.ui.value.busy && vm.ui.value.sale?.status == "failed" }

            val sale = requireNotNull(vm.ui.value.sale)
            assertEquals("sale_sparse", sale.id)
            assertEquals(0L, sale.totalCents)
            assertEquals(0L, sale.chargedCents)
            assertEquals("No disponible", moneyOrUnavailable(sale.chargedCents))
            assertFalse(vm.ui.value.uncertain)
            assertFalse(prefs.getBoolean("creating", false))
            val stored = readSale(JSONObject(requireNotNull(prefs.getString("sale", null))))
            assertEquals(0L, stored.totalCents)
            assertEquals(0L, stored.chargedCents)
            coordinator.close()

            val restoredCoordinator = SaleCoordinator(app, keys)
            val restored = ShopViewModel(app, restoredCoordinator)
            idleUntil { restored.ui.value.employee != null && !restored.ui.value.busy }
            assertEquals(0L, restored.ui.value.sale?.totalCents)
            assertEquals(0L, restored.ui.value.sale?.chargedCents)
            assertEquals("No disponible", moneyOrUnavailable(restored.ui.value.sale!!.chargedCents))
            restoredCoordinator.close()
        }
    }

    @Test fun knownOfflinePeyAndFiadoAreNotDispatched() {
        val salesRequests = AtomicInteger()
        val bootstraps = AtomicInteger()
        MockWebServer().use { server ->
            server.dispatcher = dispatcher(
                sales = {
                    salesRequests.incrementAndGet()
                    MockResponse().setResponseCode(500)
                },
                bootstraps = bootstraps,
            )
            assertTrue(prefs.edit().putString("server", server.url("/").toString().trimEnd('/')).commit())
            val coordinator = SaleCoordinator(app, keyProvider())
            val vm = ShopViewModel(app, coordinator)
            idleUntil { vm.ui.value.employee != null && !vm.ui.value.busy }
            vm.quantity(1, 1000)

            vm.refresh()
            idleUntil { !vm.ui.value.busy && !vm.ui.value.online }
            vm.payPey()
            idleUntil { !vm.ui.value.busy && vm.ui.value.message != null }
            assertFalse(vm.ui.value.uncertain)
            assertFalse(prefs.getBoolean("creating", false))
            assertNull(vm.ui.value.sale)

            vm.selectCustomer(Customer(1, "Cliente SIMULADO"))
            vm.payFiado()
            idleUntil { !vm.ui.value.busy && vm.ui.value.message != null }
            assertFalse(vm.ui.value.uncertain)
            assertFalse(prefs.getBoolean("creating", false))
            assertNull(vm.ui.value.sale)
            assertEquals(0, salesRequests.get())
            coordinator.close()
        }
    }

    @Test fun uncertainPeyTransportStillStaysProtected() {
        MockWebServer().use { server ->
            server.dispatcher = dispatcher(sales = {
                MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
            })
            assertTrue(prefs.edit().putString("server", server.url("/").toString().trimEnd('/')).commit())
            val coordinator = SaleCoordinator(app, keyProvider())
            val vm = ShopViewModel(app, coordinator)
            idleUntil { vm.ui.value.employee != null && !vm.ui.value.busy }
            vm.quantity(1, 1000)
            vm.payPey()
            idleUntil { !vm.ui.value.busy && !vm.ui.value.online }

            assertTrue(vm.ui.value.uncertain)
            assertTrue(prefs.getBoolean("creating", false))
            assertNull(vm.ui.value.sale)
            coordinator.close()
        }
    }

    private fun idleUntil(condition: () -> Boolean) {
        repeat(400) {
            shadowOf(Looper.getMainLooper()).idle()
            if (condition()) return
            Thread.sleep(15)
        }
        error("No llegó el estado esperado")
    }
}
