package br.financas.app.ui.extrato

import br.financas.app.data.StatementTotalsDto
import br.financas.app.data.TransactionDto
import br.financas.app.data.TransactionPageDto
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.math.BigDecimal

/** As paginas do Extrato: a releitura, a copia guardada e a pagina seguinte que chega fora de hora. */
class StatementPagesTest {

    private val all = emptyMap<String, String>()
    private val food = mapOf("q" to "mercado")

    private fun page(vararg ids: String, cursor: String? = null, income: String = "0") = TransactionPageDto(
        items = ids.map { TransactionDto(id = it, type = "EXPENSE", amount = BigDecimal.ONE, date = "2026-10-01") },
        nextCursor = cursor,
        count = 9,
        totals = StatementTotalsDto(income = BigDecimal(income)),
    )

    private fun StatementPages.ids() = rows?.map { it.id }

    @Test
    fun theNextPageGoesAfterTheRowsWithoutRepeatingAnId() {
        val pages = StatementPages()
        pages.first(all, page("a", "b", cursor = "c1"))
        val asked = pages.next()!!
        assertEquals("c1", asked.cursor)
        pages.append(asked, page("b", "c"))
        assertEquals(listOf("a", "b", "c"), pages.ids())
        assertFalse(pages.hasMore)
        assertNull(pages.next())
    }

    @Test
    fun aDeepPageAskedDuringARefreshNeverSkipsThePagesInBetween() {
        val pages = StatementPages()
        pages.first(all, page("p1", cursor = "c1"))
        pages.append(pages.next()!!, page("p2", cursor = "c2"))
        // A releitura comeca, a rolagem pede a pagina 3 e a primeira pagina chega antes dela.
        pages.reading()
        val third = pages.next()!!
        assertEquals("c2", third.cursor)
        pages.first(all, page("p1", cursor = "c1"))
        pages.append(third, page("p3"))
        assertEquals(listOf("p1"), pages.ids())
        assertEquals("c1", pages.next()!!.cursor)
    }

    @Test
    fun theStoredCopyDoesNotBringBackARowDeletedOnScreen() {
        val pages = StatementPages()
        pages.first(all, page("a", "b"))
        pages.change { rows -> rows.filter { it.id != "a" } }
        pages.reading()
        pages.cached(all, page("a", "b"))
        assertEquals(listOf("b"), pages.ids())
    }

    @Test
    fun aRefusedDeleteTakesTheStoredCopyBack() {
        val pages = StatementPages()
        pages.first(all, page("a", "b"))
        pages.change { rows -> rows.filter { it.id != "a" } }
        pages.distrust()
        pages.reading()
        pages.cached(all, page("a", "b"))
        assertEquals(listOf("a", "b"), pages.ids())
    }

    @Test
    fun theStoredCopyOfAnotherFilterReplacesTheRows() {
        val pages = StatementPages()
        pages.first(all, page("a", "b"))
        pages.cached(food, page("b"))
        assertEquals(listOf("b"), pages.ids())
    }

    @Test
    fun theNextPageUsesTheFilterOfTheRowsOnScreen() {
        val pages = StatementPages()
        pages.first(all, page("a", cursor = "c1"))
        assertEquals(all, pages.next()!!.params)
        pages.first(food, page("b", cursor = "c9"))
        assertEquals(food, pages.next()!!.params)
    }

    @Test
    fun offlineWithoutACopyTheRowsOfTheOtherFilterLeaveWithTheirTotals() {
        val pages = StatementPages()
        pages.first(all, page("a", "b", cursor = "c1", income = "100"))
        pages.missing(food)
        assertEquals(emptyList<String>(), pages.ids())
        assertEquals(0, pages.totals.income.signum())
        assertEquals(0, pages.count)
        assertFalse(pages.hasMore)
        // De volta ao filtro de antes, a copia dele entra.
        pages.cached(all, page("a", "b"))
        assertEquals(listOf("a", "b"), pages.ids())
    }

    @Test
    fun offlineTheRowsOfTheSameFilterStay() {
        val pages = StatementPages()
        pages.first(all, page("a", cursor = "c1"))
        pages.missing(all)
        assertEquals(listOf("a"), pages.ids())
        assertTrue(pages.hasMore)
    }
}
