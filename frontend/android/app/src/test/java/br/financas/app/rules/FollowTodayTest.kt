package br.financas.app.rules

import org.junit.Assert.assertEquals
import org.junit.Test

class FollowTodayTest {
    @Test
    fun theDefaultMonthMovesWhenTheMonthTurns() {
        assertEquals("2027-01", followToday("2026-12", before = "2026-12", now = "2027-01"))
    }

    @Test
    fun theMonthTheOwnerChoseStays() {
        assertEquals("2026-10", followToday("2026-10", before = "2026-12", now = "2027-01"))
    }
}
