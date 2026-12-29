package br.financas.app.ui.nav

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShellNavTest {
    @Test
    fun everyPageBelongsToOneSectionAndTheLoginToNone() {
        assertNull(ShellNav.sectionOf(NativeRoutes.LOGIN))
        assertNull(ShellNav.sectionOf(null))
        assertEquals(ShellNav.Section.HOME, ShellNav.sectionOf(NativeRoutes.HOME))
        for (route in listOf(NativeRoutes.EXTRATO, NativeRoutes.CARTOES, NativeRoutes.A_RECEBER)) {
            assertEquals(route, ShellNav.Section.LANCAMENTOS, ShellNav.sectionOf(route))
        }
        for (route in listOf(NativeRoutes.ORCAMENTO, NativeRoutes.RECORRENTES, NativeRoutes.METAS)) {
            assertEquals(route, ShellNav.Section.PLANEJAR, ShellNav.sectionOf(route))
        }
        for (route in NativeRoutes.INVESTMENTS) assertEquals(route, ShellNav.Section.INVESTIR, ShellNav.sectionOf(route))
        assertEquals(ShellNav.Section.AJUSTES, ShellNav.sectionOf(NativeRoutes.AJUSTES))
        // Toda pagina do NavHost tem secao (a barra sempre acende uma).
        for (route in NativeRoutes.ALL) assertTrue(route, ShellNav.sectionOf(route) != null)
    }

    @Test
    fun eachSectionOpensOnItsFirstTab() {
        assertEquals(
            listOf(NativeRoutes.HOME, NativeRoutes.EXTRATO, NativeRoutes.ORCAMENTO, NativeRoutes.POSICAO, NativeRoutes.AJUSTES),
            ShellNav.Section.entries.map { it.root },
        )
    }

    @Test
    fun theNewEntryButtonAndBack() {
        assertTrue(ShellNav.showsNewEntry(NativeRoutes.HOME))
        assertTrue(ShellNav.showsNewEntry(NativeRoutes.PROVENTOS))
        assertTrue(ShellNav.showsNewEntry(NativeRoutes.AJUSTES))
        assertEquals(ShellNav.Section.LANCAMENTOS, ShellNav.NEW_ENTRY_AFTER)
        // O "+" no centro: tantas abas antes dele quanto depois.
        val before = ShellNav.BAR.indexOf(ShellNav.NEW_ENTRY_AFTER) + 1
        assertEquals(before, ShellNav.BAR.size - before)
        assertFalse(ShellNav.showsNewEntry(NativeRoutes.LOGIN))
        assertFalse(ShellNav.backGoesHome(NativeRoutes.HOME))
        assertFalse(ShellNav.backGoesHome(NativeRoutes.LOGIN))
        assertTrue(ShellNav.backGoesHome(NativeRoutes.EXTRATO))
    }

    @Test
    fun ajustesLeavesTheBottomBarForTheGearAtTheTop() {
        assertFalse(ShellNav.Section.AJUSTES in ShellNav.BAR)
        assertEquals(
            listOf(ShellNav.Section.HOME, ShellNav.Section.LANCAMENTOS, ShellNav.Section.PLANEJAR, ShellNav.Section.INVESTIR),
            ShellNav.BAR,
        )
        assertTrue(ShellNav.showsSettings(NativeRoutes.HOME))
        assertTrue(ShellNav.showsSettings(NativeRoutes.EXTRATO))
        assertFalse(ShellNav.showsSettings(NativeRoutes.AJUSTES))
        assertFalse(ShellNav.showsSettings(NativeRoutes.LOGIN))
    }

    @Test
    fun `tocar a aba da propria secao numa pagina de dentro volta a entrada`() {
        assertTrue(ShellNav.reopensRoot(ShellNav.Section.INVESTIR, ShellNav.Section.INVESTIR, NativeRoutes.PROVENTOS))
        assertFalse(ShellNav.reopensRoot(ShellNav.Section.INVESTIR, ShellNav.Section.INVESTIR, NativeRoutes.POSICAO))
        assertFalse(ShellNav.reopensRoot(ShellNav.Section.INVESTIR, ShellNav.Section.HOME, NativeRoutes.HOME))
    }

    /** Uma pagina nova que ficasse fora da lista levaria os dados de um usuario ao login do outro. */
    @Test
    fun signingOutForgetsEverySavedPage() {
        val routes = NativeRoutes::class.java.declaredFields
            .filter { it.type == String::class.java }
            .map { it.isAccessible = true; it.get(null) as String }
        assertTrue(routes.toString(), routes.containsAll(listOf(NativeRoutes.LOGIN, NativeRoutes.IR)))
        assertEquals((routes - NativeRoutes.LOGIN - NativeRoutes.HOME).toSet(), NativeRoutes.SAVED.toSet())
    }
}
