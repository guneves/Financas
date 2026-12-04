package br.financas.app.ui.components

import org.junit.Assert.assertEquals
import org.junit.Test

class TextLogicTest {
    @Test
    fun singularOnlyForOne() {
        assertEquals("one", TextLogic.pickPlural(1, "one", "other"))
        assertEquals("one", TextLogic.pickPlural(-1, "one", "other"))
        // Em portugues do Brasil, "0 contas" (o <plurals> do Android diria "0 conta").
        assertEquals("other", TextLogic.pickPlural(0, "one", "other"))
        assertEquals("other", TextLogic.pickPlural(2, "one", "other"))
        assertEquals("other", TextLogic.pickPlural(16, "one", "other"))
    }

    @Test
    fun theFontScaleIsCapped() {
        // Fonte do sistema a 1,3x: o rotulo de 11 sp aparece como 11 x 1,15, nao 11 x 1,3.
        val sp = TextLogic.cappedSp(11f, 1.3f, 1.15f)
        assertEquals(11f * 1.15f, sp * 1.3f, 0.001f)
    }

    @Test
    fun belowTheCapTheSizeIsUntouched() {
        assertEquals(11f, TextLogic.cappedSp(11f, 1f, 1.15f), 0.0001f)
        assertEquals(11f, TextLogic.cappedSp(11f, 0.85f, 1.15f), 0.0001f)
        assertEquals(11f, TextLogic.cappedSp(11f, 0f, 1.15f), 0.0001f)
    }
}
