package br.financas.app.ui.planejar

import br.financas.app.core.NBSP
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PlanejarLogicTest {

    @Test
    fun echoShowsTheTypedNumberInReais() {
        assertEquals("R$${NBSP}20.000.000,00", PlanejarLogic.typedMoneyEcho("20000000"))
        assertEquals("R$${NBSP}1.500,50", PlanejarLogic.typedMoneyEcho("1500,5"))
        assertEquals("R$${NBSP}1.234,56", PlanejarLogic.typedMoneyEcho("1234.56"))
        assertEquals("R$${NBSP}3.000,00", PlanejarLogic.typedMoneyEcho("3.000"))
        // Mesmo um valor pequeno ganha o eco: o formatado tem casas que o digitado nao tem.
        assertEquals("R$${NBSP}5,00", PlanejarLogic.typedMoneyEcho("5"))
    }

    @Test
    fun echoIsHiddenWhenThereIsNothingNewToShow() {
        assertNull(PlanejarLogic.typedMoneyEcho(null))
        assertNull(PlanejarLogic.typedMoneyEcho(""))
        assertNull(PlanejarLogic.typedMoneyEcho("   "))
        assertNull(PlanejarLogic.typedMoneyEcho("12a"))
        assertNull(PlanejarLogic.typedMoneyEcho("1.2.3"))
        assertNull(PlanejarLogic.typedMoneyEcho("1.500,00"))
        assertNull(PlanejarLogic.typedMoneyEcho("R$ 1.500,00"))
        assertNull(PlanejarLogic.typedMoneyEcho("R$${NBSP}20.000.000,00"))
        assertNull(PlanejarLogic.typedMoneyEcho("0,00"))
    }
}
