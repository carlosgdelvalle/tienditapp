package mx.abarpay.mobile

import android.graphics.Bitmap
import android.graphics.Canvas
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import java.io.File
import org.junit.Rule
import org.junit.Test
import org.junit.After
import org.junit.rules.ExternalResource
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h844dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MobileFlowTest {
    companion object {
        // Robolectric reuses the first Application for the activities of every
        // method in this class, even when getApplication() returns a new one.
        private var sharedSessionApp: android.app.Application? = null
    }
    @Test fun peyCanBeCanceledWithConfirmation() {
        val vm = androidx.lifecycle.ViewModelProvider(compose.activity)[ShopViewModel::class.java]
        compose.runOnIdle { vm.useSimulation() }
        compose.waitUntil { vm.ui.value.bootstrap != null && !vm.ui.value.busy }
        compose.runOnIdle { vm.select(vm.ui.value.bootstrap!!.employees.first()) }
        compose.openDemoCheckout()
        addCokes(1)
        compose.onNodeWithTag("abrir-pago").performClick()
        compose.onNodeWithTag("pago-pey").performClick()
        compose.onNodeWithText("Generar QR PEY").performScrollTo().performClick()
        scrollTo("Cancelar cobro").performClick()
        compose.onNodeWithText("¿Cancelar este cobro?").assertIsDisplayed()
        screenshot("pey-cancel-confirmacion")
        compose.onNodeWithText("Seguir esperando").performClick()
        scrollTo("Cancelar cobro").performClick()
        compose.onNodeWithText("Sí, cancelar cobro").performClick()
        scrollTo("Venta cancelada").assertIsDisplayed()
        screenshot("pey-cancelada")
        scrollTo("Volver al carrito").performClick()
        compose.onNodeWithTag("abrir-pago").assertExists()
    }

    @get:Rule(order = 0) val cleanSession = object : ExternalResource() {
        override fun before() {
            val app = sharedSessionApp
                ?: RuntimeEnvironment.getApplication().also { sharedSessionApp = it }
            app.getSharedPreferences("development_session", 0).edit().clear().commit()
            // Los flujos v1 sin red arrancan con el onboarding del dueño ya hecho.
            app.getSharedPreferences("abarpay_owner", 0).edit().clear()
                .putBoolean("onboarded_owner", true)
                .commit()
        }
    }
    @get:Rule(order = 1) val compose = createAndroidComposeRule<MainActivity>()

    /** Robolectric conserva la aplicación de la primera actividad entre métodos. */
    @After fun clearActivitySession() {
        compose.activity.getSharedPreferences("development_session", 0).edit().clear().commit()
    }

    private fun scrollTo(text: String): SemanticsNodeInteraction {
        compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText(text))
        return compose.onNodeWithText(text)
    }

    private fun screenshot(name: String) {
        val decor = compose.activity.window.decorView
        val bitmap = Bitmap.createBitmap(decor.width, decor.height, Bitmap.Config.ARGB_8888)
        compose.runOnIdle { decor.draw(Canvas(bitmap)) }
        val file = File("build/qa-screenshots/$name.png")
        checkNotNull(file.parentFile).mkdirs()
        file.outputStream().use { check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)) }
    }

    private fun login() {
        compose.onNodeWithText("SIMULADO · Sin dinero real").assertIsDisplayed()
        screenshot("01-login-simulado")
        scrollTo("Entrar en simulación").performClick()
    }

    private fun addCokes(times: Int) {
        repeat(times) {
            compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasTestTag("rapido-product-1"))
            compose.onNodeWithContentDescription("Agregar Coca-Cola 600 ml").performClick()
        }
    }

    @Test fun ownerCashSaleShowsChangeAndReportsIt() {
        login()
        compose.onNodeWithText("Hola, Doña Rosa").assertIsDisplayed()
        screenshot("02-inicio")
        compose.openDemoCheckout()
        addCokes(2)
        screenshot("03-carrito")
        compose.onNodeWithTag("abrir-pago").performClick()
        compose.onNodeWithTag("efectivo-recibido").performTextInput("100")
        compose.onNodeWithText("Cambio: $64.00").assertExists()
        compose.onNodeWithText("Cobrar en efectivo").performScrollTo().performClick()
        scrollTo("Cobro en efectivo registrado").assertIsDisplayed()
        screenshot("04-cobro-efectivo")
        scrollTo("Cambio: $64.00").assertIsDisplayed()
        scrollTo("Nuevo cobro").performClick()
        compose.onNodeWithTag("tab-Reportes").performClick()
        scrollTo("Cobrado: $36.00").assertIsDisplayed()
    }

    @Test fun peyQrOnlySucceedsAfterServerConfirmation() {
        login()
        compose.openDemoCheckout()
        addCokes(1)
        compose.onNodeWithTag("abrir-pago").performClick()
        compose.onNodeWithTag("pago-pey").performClick()
        compose.onNodeWithText("Generar QR PEY").performScrollTo().performClick()
        scrollTo("CoDi pendiente de pago").assertIsDisplayed()
        compose.onNodeWithTag("compartir-comprobante").assertDoesNotExist()
        screenshot("05-pey-pendiente")
        scrollTo("SIMULADO · Este símbolo no sirve para pagar").assertIsDisplayed()
        scrollTo("Simular confirmación · sin dinero").performClick()
        compose.onNodeWithText("Pago CoDi confirmado").assertIsDisplayed()
        scrollTo("Compartir comprobante").assertIsDisplayed()
        screenshot("06-pey-confirmado")
    }

    @Test fun fiadoSaleAddsChargeAndAbonoReducesBalance() {
        login()
        compose.openDemoCheckout()
        addCokes(1)
        compose.onNodeWithTag("abrir-pago").performClick()
        compose.onNodeWithTag("pago-fiado").performClick()
        compose.onNodeWithText("Doña Mari (ejemplo) · $35.00").performScrollTo().performClick()
        compose.onNodeWithText("Cobrar a fiado").performScrollTo().performClick()
        scrollTo("Fiado registrado").assertIsDisplayed()
        scrollTo("Saldo después de la venta").assertIsDisplayed()
        scrollTo("Nuevo cobro").performClick()
        compose.onNodeWithTag("tab-Fiado").performClick()
        compose.onNodeWithText("Doña Mari (ejemplo)").performClick()
        scrollTo("Saldo pendiente").assertIsDisplayed()
        screenshot("07-fiado-detalle")
        compose.onNodeWithTag("abono-monto").performScrollTo().performTextInput("3")
        scrollTo("Registrar abono").performClick()
        compose.onNodeWithText("Abono registrado. Saldo: $50.00.").assertIsDisplayed()
    }

    @Test fun employeeCanAdjustInventoryByOneUnit() {
        compose.onNodeWithText("Soy empleado").performClick()
        scrollTo("Entrar en simulación").performClick()
        compose.onNodeWithText("Hola, Lupita").assertIsDisplayed()
        compose.onNodeWithTag("tab-Inventario").performClick()
        scrollTo("24 unidades disponibles").assertIsDisplayed()
        screenshot("08-inventario")
        compose.onNodeWithContentDescription("Sumar una unidad de Coca-Cola 600 ml").performScrollTo().performClick()
        scrollTo("25 unidades disponibles").assertIsDisplayed()
    }

    @Test fun voiceAndBarcodeEntriesAreExposedWithoutCloudDependencies() {
        login()
        compose.openDemoCheckout()
        scrollTo("Dictar").assertIsDisplayed()
        scrollTo("Escanear código").assertIsDisplayed()
        scrollTo("Escribir venta o código").performClick()
        scrollTo("O escribe el código").assertIsDisplayed()
    }
}
