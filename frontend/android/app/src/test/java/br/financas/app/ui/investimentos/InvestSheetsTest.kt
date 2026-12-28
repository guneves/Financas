package br.financas.app.ui.investimentos

import br.financas.app.data.PortfolioAssetDto
import br.financas.app.rules.PortfolioAccount
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.math.BigDecimal

/** Os sheets "Resgate parcial" e "Registrar evento": o valor em reais e o client_id das tentativas. */
class InvestSheetsTest {

    private fun redeem(amount: String) =
        RedeemSheet(PortfolioAssetDto(id = "1"), amount, "2026-10-01", PortfolioAccount.emptyCashLink())

    @Test
    fun theRedeemAmountIsInReais() {
        assertEquals(0, BigDecimal("1500").compareTo(redeem("1.500").typedAmount))
        assertEquals(0, BigDecimal("1500.5").compareTo(redeem("1.500,50").typedAmount))
        assertEquals(0, BigDecimal("1500.5").compareTo(redeem("1500.50").typedAmount))
        assertNull(redeem("").typedAmount)
        assertNull(redeem("abc").typedAmount)
    }

    @Test
    fun tryingAgainKeepsTheClientIdOfTheSheet() {
        val sheet = redeem("10")
        assertEquals(sheet.clientId, sheet.copy(amount = "20").clientId)
        assertNotEquals(sheet.clientId, redeem("10").clientId)
        val event = CorporateForm(assetId = "1", exDate = "2026-10-01")
        assertEquals(event.clientId, event.copy(ratioTo = "3").clientId)
        assertNotEquals(event.clientId, CorporateForm(assetId = "1", exDate = "2026-10-01").clientId)
    }
}
