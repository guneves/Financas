package br.financas.app.ui.components

import br.financas.app.core.formatCurrency
import br.financas.app.core.formatSignedCurrency
import org.junit.Assert.assertEquals
import org.junit.Test
import java.math.BigDecimal

class PrivacyTextTest {
    private val masked = "R$ ••••••"

    @Test
    fun theMaskIsTheWebOne() {
        // MASKED_CURRENCY de lib/privacy.js.
        assertEquals(masked, PrivacyText.MASKED)
    }

    @Test
    fun moneyShowsOrMasks() {
        val value = BigDecimal("1234.56")
        assertEquals(formatCurrency(value), PrivacyText.money(value, hidden = false))
        assertEquals(masked, PrivacyText.money(value, hidden = true))
        assertEquals(masked, PrivacyText.money(null, hidden = true))
    }

    @Test
    fun signedShowsOrMasksWithoutTheSign() {
        val value = BigDecimal("80")
        assertEquals(formatSignedCurrency(value, -1), PrivacyText.signed(value, hidden = false, sign = -1))
        assertEquals(masked, PrivacyText.signed(value, hidden = true, sign = -1))
        assertEquals(masked, PrivacyText.signed(BigDecimal("-3"), hidden = true))
    }

    @Test
    fun maskAmountsHidesEveryValueInASentence() {
        val text = "Recebido ${formatCurrency(BigDecimal("1500"))} de ${formatCurrency(BigDecimal("20000.5"))} esperados"
        assertEquals("Recebido $masked de $masked esperados", PrivacyText.maskAmounts(text, hidden = true))
        assertEquals(text, PrivacyText.maskAmounts(text, hidden = false))
    }

    @Test
    fun maskAmountsTakesTheSignAndBothSpaces() {
        val negative = formatCurrency(BigDecimal("-12.3")) // "−R$ 12,30"
        assertEquals("Saldo $masked.", PrivacyText.maskAmounts("Saldo $negative.", hidden = true))
        assertEquals("a $masked b", PrivacyText.maskAmounts("a +R$ 1.000.000,00 b", hidden = true))
        assertEquals("a $masked b", PrivacyText.maskAmounts("a -R$5 b", hidden = true))
    }

    @Test
    fun maskAmountsLeavesTheRestAlone() {
        // Sem numero ("R$ —"), percentuais e datas ficam.
        val text = "Investir R$ — · Gastar 30% · até 05/11/2026"
        assertEquals(text, PrivacyText.maskAmounts(text, hidden = true))
    }
}
