package br.financas.app.ui.investimentos

import br.financas.app.data.PortfolioAssetDto
import br.financas.app.data.TreasuryLotDto
import br.financas.app.rules.PortfolioAccount
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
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

    /** O banco pagou R$ 1.000,37 por um CDB que aqui vale R$ 1.000,00: quem decide e o servidor. */
    @Test
    fun onlyTheTesouroIsLimitedToTheAppsValue() {
        fun sheet(amount: String, lots: List<TreasuryLotDto>) = RedeemSheet(
            PortfolioAssetDto(id = "1", currentValue = BigDecimal("1000"), lots = lots), amount, "2026-10-01", PortfolioAccount.emptyCashLink(),
        )
        assertTrue(sheet("1.000,37", emptyList()).amountOk)
        assertFalse(sheet("0", emptyList()).amountOk)
        assertFalse(sheet("", emptyList()).amountOk)
        val tesouro = listOf(TreasuryLotDto(id = "l1"))
        assertFalse(sheet("1.000,37", tesouro).amountOk)
        assertTrue(sheet("1.000", tesouro).amountOk)
    }
}
