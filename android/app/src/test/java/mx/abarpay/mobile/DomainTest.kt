package mx.abarpay.mobile

import org.junit.Assert.*
import org.junit.Test

class DomainTest {
    @Test fun onlyUnpaidPeySalesOfferCancellation() {
        val sale = Sale("s", 2000, 1)
        listOf("pending", "por_conciliar", "expired").forEach { assertTrue(sale.copy(status = it).canCancelPey) }
        listOf("paid_pey", "paid_cash", "credit", "canceled", "failed").forEach { assertFalse(sale.copy(status = it).canCancelPey) }
        assertFalse(sale.copy(paymentMethod = PAYMENT_CASH).canCancelPey)
    }

    @Test fun unlimitedStockIsLabelledAndNeverLow() {
        val unlimited = Product(18, "Tacos de pastor", "pieza", 1000, 0, unlimitedStock = true)
        assertEquals("Sin límite", unlimited.stockLabel)
        assertFalse(unlimited.isLowStock)
        assertTrue(unlimited.copy(unlimitedStock = false).isLowStock)
    }

    private val catalog = listOf(
        Product(1, "Coca-Cola 600 ml", "pieza", 1800, 24000),
        Product(4, "Huevo (kg)", "kg", 4500, 10000),
        Product(9, "Tortillas (kg)", "kg", 2600, 8000),
    )

    @Test fun quantitiesAreBoundedAndZeroRemovesLine() {
        val cart = changeQuantity(emptyList(), 1, 2000)
        assertEquals(listOf(CartLine(1, 2000)), cart)
        assertEquals(emptyList<CartLine>(), changeQuantity(cart, 1, -2000))
        assertEquals(listOf(CartLine(1, 500)), changeQuantity(cart, 1, -1500))
        assertTrue(runCatching { changeQuantity(cart, 1, 1_000_000) }.isFailure)
        assertTrue(runCatching { changeQuantity(cart, 1, -3000) }.isFailure)
    }

    @Test fun estimateUsesOnlyCatalogCents() {
        assertEquals(4501L, cartEstimate(listOf(CartLine(1, 2000), CartLine(9, 1000)),
            listOf(Product(1, "A", "pieza", 1800, 36), Product(9, "B", "kg", 901, 1))))
    }

    @Test fun milliQuantitiesRoundLineTotals() {
        assertEquals(1300L, lineTotalCents(2600, 500))
        assertEquals(3600L, lineTotalCents(1800, 2000))
        assertEquals(1125L, lineTotalCents(4500, 250))
        assertEquals(45L, lineTotalCents(1800, 25))
    }

    @Test fun quantityTextShowsKilosAndPieces() {
        assertEquals("0.5 kg", qtyText(500, "kg"))
        assertEquals("2 kg", qtyText(2000, "kg"))
        assertEquals("0.25 kg", qtyText(250, "kg"))
        assertEquals("2 pza", qtyText(2000, "pieza"))
        assertEquals("0 pza", qtyText(0, "pieza"))
    }

    @Test fun halfUnitLinesCanBeDecrementedToZero() {
        assertEquals(-500, decrementStep(500))
        assertEquals(-1000, decrementStep(1500))
        assertEquals(0, decrementStep(0))
        assertEquals(emptyList<CartLine>(), changeQuantity(listOf(CartLine(9, 500)), 9, decrementStep(500)))
    }

    @Test fun unknownProductCannotBePriced() {
        assertTrue(runCatching { cartEstimate(listOf(CartLine(99, 1000)), emptyList()) }.isFailure)
    }

    @Test fun httpsOnlyInReleaseAndEmulatorOnlyInDebug() {
        assertEquals("https://shop.example", normalizeServer(" https://shop.example/ ", false))
        assertEquals("http://10.0.2.2:8000", normalizeServer("http://10.0.2.2:8000", true))
        listOf("http://10.0.2.2:8000", "http://192.168.0.2:8000", "https://user:password@shop.example",
            "https://shop.example/api", "https://shop.example?token=value", "https://shop.example#secret").forEach {
            assertTrue(it, runCatching { normalizeServer(it, false) }.isFailure)
        }
        assertEquals("http://192.168.0.2:8000", normalizeServer("http://192.168.0.2:8000", true))
    }

    @Test fun cashInputParsesPesosToCents() {
        assertEquals(10000L, parseCashCents("100"))
        assertEquals(10050L, parseCashCents("100.5"))
        assertEquals(10050L, parseCashCents("100.50"))
        assertEquals(25000L, parseCashCents("$250"))
        assertEquals(123450L, parseCashCents("1,234.50"))
        assertEquals(2500L, parseCashCents("25,00"))
        assertNull(parseCashCents(""))
        assertNull(parseCashCents("abc"))
        assertNull(parseCashCents("10.999"))
    }

    @Test fun onlyServerStatusesCountAsSettled() {
        listOf("pending", "por_conciliar", "failed", "expired", "canceled").forEach {
            assertFalse(it, Sale("s1", 1800, 1, status = it).settled)
        }
        assertTrue(Sale("s1", 1800, 1800, status = "paid_cash").settled)
        assertTrue(Sale("s1", 1800, 1, status = "paid_pey").settled)
        assertTrue(Sale("s1", 1800, 1800, status = "credit").settled)
    }

    @Test fun transportAndServerErrorsCannotUnlockRetry() {
        listOf(408, 429, 500, 501, 502, 503, 504).forEach { assertFalse(it.toString(), definitelyRejected(it)) }
        listOf(400, 401, 403, 404, 409, 422).forEach { assertTrue(it.toString(), definitelyRejected(it)) }
    }

    @Test fun offlineCashKeepsLocalReceiptWithoutClaimingServerAck() {
        val pending = Sale(
            "sale_offline", 1800, 2000, status = "paid_cash", paymentMethod = PAYMENT_CASH,
            cashReceivedCents = 2000, changeCents = 200, offlineEventId = "01HXOFFLINE0000000000000001",
        )
        assertTrue(pending.settled)
        assertTrue(pending.pendingServerSync)
        assertTrue(canShareReceipt(pending))
        assertEquals("Efectivo · pendiente de sincronizar", saleStatusLabel(pending))
        assertEquals(
            "Efectivo · pendiente de sincronizar",
            receiptRows("Mi negocio", pending).first { it.label == "Estado" }.value,
        )
        assertEquals(pending, readSale(saleJson(pending)))

        val acknowledged = pending.copy(offlineEventId = null)
        assertFalse(acknowledged.pendingServerSync)
        assertEquals("Pagada en efectivo", saleStatusLabel(acknowledged))
        assertFalse(readSale(saleJson(acknowledged)).pendingServerSync)
    }

    @Test fun expiryOnlyHidesQrAndNeverConfirmsPayment() {
        val sale = Sale("s1", 1800, 1, paymentMethod = PAYMENT_PEY, expiresAt = 100.0)
        assertTrue(canDisplayQr(sale, 99.0, false))
        assertFalse(canDisplayQr(sale, 100.0, false))
        assertFalse(canDisplayQr(sale, 99.0, true))
        assertFalse(canDisplayQr(sale.copy(paymentMethod = PAYMENT_CASH), 99.0, false))
        assertFalse(sale.paid)
    }

    @Test fun demoParserUnderstandsEverydayPhrases() {
        val result = demoParse("dos cocas y medio kilo de tortillas", catalog)
        assertEquals(2, result.items.size)
        val coke = result.items.first { it.productId == 1 }
        assertEquals(2000, coke.qtyMilli)
        assertEquals(3600L, coke.lineTotalCents)
        val tortillas = result.items.first { it.productId == 9 }
        assertEquals(500, tortillas.qtyMilli)
        assertEquals(1300L, tortillas.lineTotalCents)
        assertTrue(result.unmatched.isEmpty())

        val grams = demoParse("250 gramos de huevo", catalog).items.single()
        assertEquals(250, grams.qtyMilli)
        assertEquals("kg", grams.unit)
    }

    @Test fun moneyRetainsCentavos() { assertTrue(money(1).contains("0.01")) }

    @Test fun statusAndMethodLabelsAreSpanish() {
        assertEquals("Efectivo", methodLabel(PAYMENT_CASH))
        assertEquals("PEY / CoDi", methodLabel(PAYMENT_PEY))
        assertEquals("Fiado", methodLabel(PAYMENT_FIADO))
        assertEquals("Pagada con PEY", statusLabel("paid_pey"))
        assertEquals("A crédito (fiado)", statusLabel("credit"))
    }

    // ------------------------------------------------------------------
    // Contrato v2: permisos, onboarding, enlaces de invitación e inventario
    // ------------------------------------------------------------------

    @Test fun tabsFollowRoleAndPermissions() {
        assertEquals(listOf("Inicio", "Cobrar", "Fiado", "Inventario", "Reportes"), tabsFor("owner", true, true))
        assertEquals(listOf("Inicio", "Cobrar", "Fiado", "Inventario"), tabsFor("employee", true, true))
        assertEquals(listOf("Inicio", "Fiado"), tabsFor("employee", false, false))
        assertTrue(canUseTabs(null, "Reportes"))
        assertFalse(canUseTabs(Employee(2, "Lupita", "employee"), "Reportes"))
        assertFalse(canUseTabs(Employee(5, "Beto", "employee", canSell = false), "Cobrar"))
        assertTrue(canUseTabs(Employee(2, "Lupita", "employee", canInventory = true), "Inventario"))
        // El dueño siempre puede inventario aunque su bandera venga en false (regla del contrato v2).
        assertTrue(canUseTabs(Employee(1, "Rosa", "owner", canInventory = false), "Inventario"))
        assertTrue(canUseInventory(Employee(1, "Rosa", "owner", canInventory = false)))
    }

    @Test fun fiadoChipNeedsPermission() {
        assertTrue(canChoosePaymentMethod(null, PAYMENT_FIADO))
        assertTrue(canChoosePaymentMethod(Employee(1, "Rosa", "owner"), PAYMENT_FIADO))
        assertTrue(canChoosePaymentMethod(Employee(2, "Lupita", "employee", canFiado = true), PAYMENT_FIADO))
        assertFalse(canChoosePaymentMethod(Employee(5, "Beto", "employee", canFiado = false), PAYMENT_FIADO))
        assertTrue(canChoosePaymentMethod(Employee(5, "Beto", "employee", canFiado = false), PAYMENT_CASH))
        assertFalse(canUseInventory(Employee(5, "Beto", "employee", canInventory = false)))
        assertTrue(canUseInventory(Employee(2, "Lupita", "employee", canInventory = true)))
        assertFalse(canUseReports(Employee(2, "Lupita", "employee")))
        assertTrue(canUseReports(Employee(1, "Rosa", "owner")))
    }

    @Test fun inviteLinksFromBothSchemesAreParsed() {
        assertEquals("abc123", extractInviteToken("abarpay://empleado/abc123"))
        assertEquals("abc123", extractInviteToken("https://abarpay-api.onrender.com/invite/abc123"))
        assertEquals("abc123", extractInviteToken(" https://abarpay-api.onrender.com/invite/abc123/ "))
        assertNull(extractInviteToken(null))
        assertNull(extractInviteToken(""))
        assertNull(extractInviteToken("abarpay://otro/abc123"))
        assertNull(extractInviteToken("https://abarpay-api.onrender.com/otra/abc123"))
        assertNull(extractInviteToken("abarpay://empleado/"))
        assertNull(extractInviteToken("abarpay://empleado/no vale"))
    }

    @Test fun onboardingNeedsOwnerStoreAndType() {
        assertTrue(onboardingReady("Doña Rosa", "Tiendita", "Tiendita"))
        assertFalse(onboardingReady("", "Tiendita", "Tiendita"))
        assertFalse(onboardingReady("Rosa", "  ", "Tiendita"))
        assertFalse(onboardingReady("Rosa", "Tiendita", ""))
        assertEquals(4, OWNER_GOALS.size)
        // Contrato v3: la lista de tipos se amplía y usa etiquetas largas.
        assertEquals(
            listOf(
                "Tiendita/Abarrotes", "Miscelánea", "Tortillería", "Taquería", "Comida corrida",
                "Peluquería/Barbería", "Estética de uñas", "Fondita", "Otro",
            ),
            BUSINESS_TYPE_LABELS,
        )
    }

    @Test fun quantityInputRoundTripsBetweenMilliAndText() {
        assertEquals(12000, parseQtyMilli("12"))
        assertEquals(1500, parseQtyMilli("1.5"))
        assertEquals(250, parseQtyMilli("0.25"))
        assertNull(parseQtyMilli("abc"))
        assertNull(parseQtyMilli("-4"))
        assertEquals("12", qtyInputText(12000))
        assertEquals("1.5", qtyInputText(1500))
        assertEquals("0.25", qtyInputText(250))
    }

    @Test fun voiceSummaryMarksMissingQuantity() {
        val result = VoiceResult(listOf(VoiceLine(1, "Coca-Cola 600 ml", 12000), VoiceLine(2, "Pan", null)))
        assertEquals("Coca-Cola 600 ml: 12 pza, Pan: falta la cantidad", voiceSummary(result.items))
        assertEquals("Coca-Cola 600 ml: 12 pza", voiceLineLabel(result.items.first()))
        assertEquals("Pan: falta la cantidad", voiceLineLabel(VoiceLine(2, "Pan", null)))
    }

    @Test fun recentAdjustmentsAreSortedAndLimited() {
        val snapshot = InventorySnapshot(
            listOf(
                InventoryItem(1, "A", stockMilli = 1000, lastUpdatedAt = 10.0, lastUpdatedByName = "Rosa"),
                InventoryItem(2, "B", stockMilli = 1000, lastUpdatedAt = 30.0, lastUpdatedByName = "Lupita"),
                InventoryItem(3, "C", stockMilli = 1000, lastUpdatedAt = null),
                InventoryItem(4, "D", stockMilli = 1000, lastUpdatedAt = 20.0),
            ),
        )
        assertEquals(listOf(2, 4, 1), recentAdjustments(snapshot).map { it.productId })
        assertEquals(listOf(2), recentAdjustments(snapshot, limit = 1).map { it.productId })
        assertTrue(recentAdjustments(null).isEmpty())
    }

    @Test fun pendingInvitesOnlyCountInactiveEmployees() {
        val team = listOf(
            Employee(1, "Rosa", "owner", canInventory = true),
            Employee(2, "Lupita", "employee"),
            Employee(4, "Invitada", "employee", active = false),
        )
        assertEquals(1, pendingInvites(team))
        assertEquals(0, pendingInvites(null))
    }

    @Test fun employeeDisplayNameIncludesNickname() {
        assertEquals("Lupita · Lupis", Employee(2, "Lupita", "employee", nickname = "Lupis").displayName)
        assertEquals("Lupita", Employee(2, "Lupita", "employee", nickname = "  ").displayName)
    }

    // ------------------------------------------------------------------
    // Contrato v2 · tickets de soporte (cobros no confirmados)
    // ------------------------------------------------------------------

    @Test fun ticketIsOnlyOfferedForUnconfirmedPeySales() {
        val porConciliar = Sale("s1", 1800, 1, status = "por_conciliar", paymentMethod = PAYMENT_PEY)
        assertTrue(canReportTicket(porConciliar))
        // Expired y canceled siguen siendo estados normales, sin acción.
        listOf("pending", "expired", "canceled", "failed", "paid_pey", "paid_cash", "credit").forEach {
            assertFalse(it, canReportTicket(porConciliar.copy(status = it)))
        }
        assertFalse(canReportTicket(porConciliar.copy(paymentMethod = PAYMENT_CASH)))
        assertFalse(canReportTicket(porConciliar.copy(chargedCents = 1800, status = "paid_pey")))
    }

    @Test fun ticketMessagesNameTheFolioAndWhetherItWasAlreadyOpen() {
        val created = SupportTicket(id = "tkt_ab12", saleId = "s1", saleStatus = "por_conciliar")
        assertEquals("Ticket #tkt_ab12 creado", ticketMessage(created))
        assertEquals("Ya existe el ticket #tkt_ab12", ticketMessage(created.copy(alreadyOpen = true)))
        assertTrue(created.open)
        assertFalse(created.copy(status = "resolved").open)
        assertNull(SupportTicket().saleId)
        assertEquals("open", SupportTicket().status)
    }
}
