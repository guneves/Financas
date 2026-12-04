package br.financas.app.ui.planejar

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Quando a tela troca o vazio pelo "Não foi possível carregar." com "Tentar de novo". */
class ScreenLoadTest {

    @Test
    fun stillLoadingIsNotAFailure() {
        assertFalse(ScreenLoad<String>().failedEmpty)
    }

    @Test
    fun offlineWithoutACopyIsAFailure() {
        val load = ScreenLoad<String>().apply {
            loaded = true
            offline = true
            offlineText = "Sem conexão com o servidor."
        }
        assertTrue(load.failedEmpty)
        assertEquals("Sem conexão com o servidor.", load.failureText)
    }

    @Test
    fun aServerErrorWithoutDataIsAFailureAndItsTextWins() {
        val load = ScreenLoad<String>().apply {
            loaded = true
            error = "Sessão expirada."
            offlineText = "Sem conexão com o servidor."
        }
        assertTrue(load.failedEmpty)
        assertEquals("Sessão expirada.", load.failureText)
    }

    @Test
    fun aCopyOnScreenIsNeverAFailure() {
        // Sem conexao com a copia guardada: a tela mostra a copia e o aviso amarelo.
        val load = ScreenLoad<String>().apply {
            value = "copia"
            loaded = true
            offline = true
        }
        assertFalse(load.failedEmpty)
    }

    @Test
    fun anEmptyAnswerIsNotAFailure() {
        val load = ScreenLoad<List<String>>().apply {
            value = emptyList()
            loaded = true
        }
        assertFalse(load.failedEmpty)
    }

    @Test
    fun retryingGoesBackToTheSkeleton() {
        val load = ScreenLoad<String>().apply {
            loaded = true
            offline = true
            error = "x"
        }
        load.retrying()
        assertFalse(load.loaded)
        assertFalse(load.offline)
        assertEquals("", load.error)
        assertFalse(load.failedEmpty)
    }
}
