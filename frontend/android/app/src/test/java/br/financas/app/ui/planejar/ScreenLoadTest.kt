package br.financas.app.ui.planejar

import br.financas.app.data.ApiException
import br.financas.app.data.Load
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Quando a tela troca o vazio pelo "Não foi possível carregar." com "Tentar de novo". */
@OptIn(ExperimentalCoroutinesApi::class)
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

    private val texts = LoadTexts(offline = { "guardado às $it" }, noCopy = { "sem conexão" }, expired = { "expirou" }, failed = { "falhou" })
    private val network = ApiException.Network(null)

    private fun fresh(value: String): Load<String> = Load.Fresh(value, 1L)

    private suspend fun ScreenLoad<String>.answer(query: Any?, vararg loads: Load<String>) = collect(texts, flowOf(*loads), query)

    /** Trocar o ano (IR), o periodo (Rentabilidade) ou os filtros (Proventos) sem conexao nem copia do novo. */
    @Test
    fun anotherQueryThatFailsWithoutACopyNeverShowsTheOldAnswer() = runTest {
        val load = ScreenLoad<String>()
        load.answer(2026, fresh("dados de 2026"))
        load.answer(2025, Load.Failed(network, null))
        assertNull(load.value)
        assertTrue(load.failedEmpty)
        assertEquals("sem conexão", load.failureText)

        load.answer(2026, fresh("dados de 2026"))
        load.answer(2024, Load.Failed(ApiException.Http(500, null), null))
        assertNull(load.value)
        assertEquals("falhou", load.failureText)
    }

    @Test
    fun anotherQueryWithACopyShowsItsOwnCopyAndTheTimeOfIt() = runTest {
        val load = ScreenLoad<String>()
        load.answer(2026, fresh("dados de 2026"))
        val copy = Load.Cached("copia de 2025", 9L)
        load.answer(2025, copy, Load.Failed(network, copy))
        assertEquals("copia de 2025", load.value)
        assertTrue(load.offline)
        assertEquals("guardado às 9", load.failureText)
        assertFalse(load.failedEmpty)
    }

    /** O plano de antes de 038 guardado no mes novo: a copia recusada conta como sem copia. */
    @Test
    fun aRefusedCopyIsNoCopy() = runTest {
        val load = ScreenLoad<String>()
        load.answer("2026-12", fresh("dezembro"))
        val old = Load.Cached("plano velho", 9L)
        load.collect(texts, flowOf(old, Load.Failed(network, old)), "2026-11") { it != "plano velho" }
        assertNull(load.value)
        assertTrue(load.failedEmpty)
        assertEquals("sem conexão", load.failureText)
    }

    /** Reler o mesmo periodo sem conexao, com a copia perdida: o que ja estava na tela fica. */
    @Test
    fun theSameQueryThatFailsKeepsWhatIsOnScreen() = runTest {
        val load = ScreenLoad<String>()
        load.answer(2026, fresh("dados de 2026"))
        load.answer(2026, Load.Failed(network, null))
        assertEquals("dados de 2026", load.value)
        assertTrue(load.offline)
    }

    /** Enquanto a resposta nova nao chega, a anterior fica (sem piscar o esqueleto). */
    @Test
    fun theOldAnswerStaysUntilTheNewOneArrives() = runTest(UnconfinedTestDispatcher()) {
        val load = ScreenLoad<String>()
        load.answer(2026, fresh("dados de 2026"))
        val next = MutableSharedFlow<Load<String>>()
        val job = launch { load.collect(texts, next, 2025) }
        assertEquals("dados de 2026", load.value)
        next.emit(fresh("dados de 2025"))
        assertEquals("dados de 2025", load.value)
        job.cancel()
    }

    /** Gravar uma meta com a leitura de antes ainda no ar: a resposta velha chega depois e nao volta a tela. */
    @Test
    fun anOlderReadingNeverOverwritesTheNewerAnswer() = runTest(UnconfinedTestDispatcher()) {
        val load = ScreenLoad<String>()
        val before = MutableSharedFlow<Load<String>>()
        val after = MutableSharedFlow<Load<String>>()
        val jobs = listOf(launch { load.collect(texts, before) }, launch { load.collect(texts, after) })
        after.emit(fresh("depois de gravar"))
        before.emit(fresh("antes de gravar"))
        assertEquals("depois de gravar", load.value)
        before.emit(Load.Failed(network, null))
        assertFalse(load.offline)
        jobs.forEach { it.cancel() }
    }

    /** A mais nova falhou e a de antes respondeu: o dado que chegou vale. */
    @Test
    fun anOlderAnswerStillCountsWhenTheNewerReadingFailed() = runTest(UnconfinedTestDispatcher()) {
        val load = ScreenLoad<String>()
        val before = MutableSharedFlow<Load<String>>()
        val after = MutableSharedFlow<Load<String>>()
        val jobs = listOf(launch { load.collect(texts, before) }, launch { load.collect(texts, after) })
        after.emit(Load.Failed(network, null))
        before.emit(fresh("chegou"))
        assertEquals("chegou", load.value)
        assertFalse(load.offline)
        jobs.forEach { it.cancel() }
    }

    @Test
    fun anOlderReadingOfAnotherQueryIsIgnored() = runTest(UnconfinedTestDispatcher()) {
        val load = ScreenLoad<String>()
        val year2025 = MutableSharedFlow<Load<String>>()
        val year2026 = MutableSharedFlow<Load<String>>()
        val jobs = listOf(launch { load.collect(texts, year2025, 2025) }, launch { load.collect(texts, year2026, 2026) })
        year2025.emit(fresh("dados de 2025"))
        assertNull(load.value)
        year2026.emit(fresh("dados de 2026"))
        assertEquals("dados de 2026", load.value)
        jobs.forEach { it.cancel() }
    }

    /** Ajustes: desligar os avisos dos bancos e voltar a tela sem conexao. A copia guardada e de antes. */
    @Test
    fun whatWasJustSavedIsNotUndoneByTheOlderCopy() = runTest {
        val load = ScreenLoad<String>()
        val before = Load.Cached("ligado", 5L)
        load.answer(null, before, Load.Fresh("ligado", 5L))
        load.saved("desligado", now = 8L)
        load.answer(null, before, Load.Failed(network, before))
        assertEquals("desligado", load.value)
        assertTrue(load.offline)
        assertEquals("guardado às 8", load.offlineText)
        assertFalse(load.failedEmpty)
    }

    /** A leitura pedida antes de gravar responde depois: o que o servidor confirmou fica. */
    @Test
    fun anOlderReadingNeverUndoesWhatWasJustSaved() = runTest(UnconfinedTestDispatcher()) {
        val load = ScreenLoad<String>()
        val before = MutableSharedFlow<Load<String>>()
        val job = launch { load.collect(texts, before) }
        load.saved("desligado", now = 8L)
        before.emit(Load.Fresh("ligado", 9L))
        assertEquals("desligado", load.value)
        assertTrue(load.loaded)
        job.cancel()
        // A leitura seguinte volta a mandar.
        load.answer(null, Load.Fresh("ligado de novo", 10L))
        assertEquals("ligado de novo", load.value)
    }

    /** Outra tela releu o mesmo endereco: a copia mais nova entra, mesmo sem conexao aqui. */
    @Test
    fun aNewerCopyStillReplacesWhatIsOnScreen() = runTest {
        val load = ScreenLoad<String>()
        load.answer(null, Load.Fresh("de manha", 5L))
        val copy = Load.Cached("de tarde", 9L)
        load.answer(null, copy, Load.Failed(network, copy))
        assertEquals("de tarde", load.value)
        assertEquals("guardado às 9", load.offlineText)
    }

    /** Alocacao: de R$ 5.000 para R$ 8.000 sem conexao. A carteira fica; as sugestoes de 5.000, nao. */
    @Test
    fun aKeptValueSaysItAnswersAnotherQuestion() = runTest {
        val load = ScreenLoad<String>()
        load.collect(texts, flowOf(Load.Fresh("sugestoes de 5000", 1L)), query = "5000", keeps = true)
        assertTrue(load.answers("5000"))
        load.collect(texts, flowOf(Load.Failed(network, null)), query = "8000", keeps = true)
        assertEquals("sugestoes de 5000", load.value)
        assertFalse(load.answers("8000"))
        assertTrue(load.offline)
    }
}
