package br.financas.app.ui.components

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SegmentWidthsTest {
    @Test
    fun shortLabelsShareTheRowEqually() {
        // 6M, 1A, 2A, 3A, 5A: todos cabem na parte igual.
        assertEquals(listOf(159, 159, 159, 159, 159), segmentWidths(listOf(40, 40, 40, 40, 40), 795))
    }

    @Test
    fun aLongLabelGetsItsWidthAndTheRestIsShared() {
        // Variavel, Renda fixa, Tesouro Direto, Reserva: "Tesouro Direto" nao cabe em 1/4.
        val widths = segmentWidths(listOf(116, 151, 215, 117), 795)
        assertEquals(listOf(165, 200, 264, 166), widths)
        listOf(116, 151, 215, 117).forEachIndexed { index, natural -> assertTrue(widths[index] >= natural) }
    }

    @Test
    fun whenNothingFitsTheWidthsFollowTheLabels() {
        val widths = segmentWidths(listOf(116, 151, 215, 117), 500)
        assertEquals(500, widths.sum())
        assertTrue(widths[2] > widths[1] && widths[1] > widths[0])
    }

    @Test
    fun theWidthsAlwaysFillTheRow() {
        assertEquals(301, segmentWidths(listOf(10, 20, 30), 301).sum())
        assertEquals(0, segmentWidths(listOf(10, 20), -5).sum())
        assertEquals(emptyList<Int>(), segmentWidths(emptyList(), 100))
    }
}
