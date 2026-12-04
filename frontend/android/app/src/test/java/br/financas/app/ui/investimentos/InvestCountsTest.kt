package br.financas.app.ui.investimentos

import br.financas.app.rules.ReturnsRules
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Os contadores sem "(s)", a agenda de Proventos recolhida nos 3 proximos e os cartoes de
 * Rentabilidade so com os indices que tem dado.
 */
class InvestCountsTest {

    @Test
    fun umNoSingularZeroEMaisNoPlural() {
        assertEquals("1 ativo", InvestCounts.assets(1))
        assertEquals("14 ativos", InvestCounts.assets(14))
        assertEquals("0 registros", InvestCounts.records(0))
        assertEquals("1 registro", InvestCounts.records(1))
        assertEquals("39 registros", InvestCounts.records(39))
        assertEquals("1 evento", InvestCounts.events(1))
        assertEquals("105 eventos", InvestCounts.events(105))
        assertEquals("1 venda ou resgate com resultado", InvestCounts.realized(1))
        assertEquals("3 vendas e resgates com resultado", InvestCounts.realized(3))
    }

    @Test
    fun frasesComOContador() {
        assertEquals("1 evento · bruto R$ 10,00", InvestCounts.proceedsNetHint(1, "R$ 10,00"))
        assertEquals("4 eventos · 12m R$ 5,00 · YOC 1,20%", InvestCounts.byAssetLine(4, "R$ 5,00", "1,20%"))
        assertTrue(InvestCounts.operationsQueued(1).startsWith("1 operação guardada neste aparelho"))
        assertTrue(InvestCounts.operationsQueued(2).startsWith("2 operações guardadas neste aparelho"))
        assertTrue(InvestCounts.proceedsQueued(1).startsWith("1 provento guardado neste aparelho"))
        assertTrue(InvestCounts.proceedsQueued(5).startsWith("5 proventos guardados neste aparelho"))
        listOf(0, 1, 2, 11).forEach { n ->
            listOf(
                InvestCounts.assets(n), InvestCounts.records(n), InvestCounts.events(n), InvestCounts.realized(n),
                InvestCounts.operationsQueued(n), InvestCounts.proceedsQueued(n),
            ).forEach { assertFalse(it, it.contains("(")) }
        }
    }

    @Test
    fun agendaMostraTresEAbreOResto() {
        val events = (1..11).toList()
        assertEquals(listOf(1, 2, 3), ProceedsCalendar.visible(events, expanded = false))
        assertEquals(events, ProceedsCalendar.visible(events, expanded = true))
        assertTrue(ProceedsCalendar.canExpand(11))
        assertTrue(ProceedsCalendar.canExpand(4))
        assertFalse(ProceedsCalendar.canExpand(3))
        assertFalse(ProceedsCalendar.canExpand(0))
        assertEquals(listOf(1, 2), ProceedsCalendar.visible(listOf(1, 2), expanded = false))
    }

    @Test
    fun cartoesSoDosIndicesComDado() {
        fun item(code: String, available: Boolean) = ReturnsRules.Comparison(code, code, available, available)
        val cards = ReturnsFootnotes.cards(
            listOf(item("CDI", true), item("IPCA", true), item("IBOV", true), item("IFIX", false), item("IDIV", false)),
        )
        assertEquals(listOf("CDI", "IPCA", "IBOV"), cards.map { it.code })
        assertEquals(emptyList<String>(), ReturnsFootnotes.cards(listOf(item("CDI", false))).map { it.code })
    }
}
