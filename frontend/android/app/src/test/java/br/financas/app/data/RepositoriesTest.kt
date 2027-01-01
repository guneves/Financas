package br.financas.app.data

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.math.BigDecimal

@OptIn(ExperimentalCoroutinesApi::class)
class RepositoriesTest {

    /** Cache em memoria, com relogio controlado. */
    private class MemoryCache(var now: Long = 100L) : ReadCache {
        val entries = mutableMapOf<String, CachedBody>()
        override fun get(key: String) = entries[key]
        override fun put(key: String, body: String) = CachedBody(body, now).also { entries[key] = it }
        override fun clear() = entries.clear()
    }

    /** O servidor de mentira: responde o que a vez pede e anota os caminhos. */
    private class FakeFetcher(var answer: () -> String) : Fetcher {
        val paths = mutableListOf<String>()
        override suspend fun get(path: String): String {
            paths += path
            return answer()
        }
    }

    private val accountsJson = """[{"id":"a1","name":"Nubank","is_default":true,"balance":10.5}]"""
    private val newerJson = """[{"id":"a1","name":"Nubank","is_default":true,"balance":20}]"""

    private fun TestScope.reader(fetcher: Fetcher, cache: ReadCache, user: String? = "u1") =
        CachedReader(fetcher, cache, { user }, io = UnconfinedTestDispatcher(testScheduler))

    @Test
    fun withoutCacheOnlyTheFreshCopyArrivesAndIsStored() = runTest {
        val cache = MemoryCache(now = 500L)
        val fetcher = FakeFetcher { accountsJson }
        val loads = AccountsRepository(reader(fetcher, cache)).accounts().toList()

        assertEquals(1, loads.size)
        val fresh = loads[0] as Load.Fresh
        assertEquals(BigDecimal("10.5"), fresh.value.single().balance)
        assertEquals(500L, fresh.storedAt)
        assertEquals(accountsJson, cache.entries["u1 /api/accounts"]?.body)
        assertEquals(listOf("/api/accounts"), fetcher.paths)
    }

    @Test
    fun theCachedCopyComesFirstThenTheFreshOne() = runTest {
        val cache = MemoryCache(now = 100L)
        cache.put("u1 /api/accounts", accountsJson)
        cache.now = 900L
        val loads = AccountsRepository(reader(FakeFetcher { newerJson }, cache)).accounts().toList()

        assertEquals(2, loads.size)
        val cached = loads[0] as Load.Cached
        assertEquals(BigDecimal("10.5"), cached.value.single().balance)
        assertEquals(100L, cached.storedAt)
        val fresh = loads[1] as Load.Fresh
        assertEquals(BigDecimal("20"), fresh.value.single().balance)
        assertEquals(900L, fresh.storedAt)
        assertEquals(CachedBody(newerJson, 900L), cache.entries["u1 /api/accounts"])
    }

    @Test
    fun aFailureKeepsTheCachedCopy() = runTest {
        val cache = MemoryCache()
        cache.put("u1 /api/accounts", accountsJson)
        val loads = AccountsRepository(reader(FakeFetcher { throw ApiException.Network(null) }, cache))
            .accounts().toList()

        assertEquals(2, loads.size)
        assertTrue(loads[0] is Load.Cached)
        val failed = loads[1] as Load.Failed
        assertTrue(failed.error is ApiException.Network)
        assertEquals(loads[0], failed.cached)
        assertEquals(accountsJson, cache.entries["u1 /api/accounts"]?.body)
    }

    @Test
    fun aFailureWithoutCacheHasNothingToShow() = runTest {
        val loads = CardsRepository(reader(FakeFetcher { throw ApiException.Http(500, null) }, MemoryCache()))
            .cards().toList()

        val failed = loads.single() as Load.Failed
        assertEquals(500, (failed.error as ApiException.Http).status)
        assertNull(failed.cached)
    }

    @Test
    fun anUnexpectedBodyIsAnErrorAndNeverReplacesTheCache() = runTest {
        val cache = MemoryCache()
        cache.put("u1 /api/accounts", accountsJson)
        val loads = AccountsRepository(reader(FakeFetcher { "<html>portal do Wi-Fi</html>" }, cache))
            .accounts().toList()

        val failed = loads.last() as Load.Failed
        assertTrue(failed.error is ApiException.BadResponse)
        assertEquals(accountsJson, cache.entries["u1 /api/accounts"]?.body)
    }

    @Test
    fun aDamagedCachedCopyIsSkipped() = runTest {
        val cache = MemoryCache()
        cache.put("u1 /api/accounts", "{quebrado")
        val loads = AccountsRepository(reader(FakeFetcher { accountsJson }, cache)).accounts().toList()

        assertEquals(1, loads.size)
        assertTrue(loads[0] is Load.Fresh)
    }

    @Test
    fun anotherUserNeverSeesTheCachedCopy() = runTest {
        val cache = MemoryCache()
        cache.put("u1 /api/accounts", accountsJson)
        val loads = AccountsRepository(reader(FakeFetcher { throw ApiException.Network(null) }, cache, user = "u2"))
            .accounts().toList()

        val failed = loads.single() as Load.Failed
        assertNull(failed.cached)
    }

    /** "Sair" com uma leitura no ar: a resposta chega depois do cache apagado, e so vale para quem a pediu. */
    @Test
    fun aReadThatEndsAfterSigningOutNeverReachesTheNextUser() = runTest {
        val cache = MemoryCache()
        var user: String? = "u1"
        val leaving = CachedReader(
            FakeFetcher {
                cache.clear()
                user = null
                accountsJson
            },
            cache, { user }, io = UnconfinedTestDispatcher(testScheduler),
        )
        AccountsRepository(leaving).accounts().toList()

        user = "u2"
        val offline = CachedReader(FakeFetcher { throw ApiException.Network(null) }, cache, { user }, io = UnconfinedTestDispatcher(testScheduler))
        val failed = AccountsRepository(offline).accounts().toList().single() as Load.Failed
        assertNull(failed.cached)
    }

    /** Duas leituras do mesmo endereco no ar: a de antes de gravar e a de depois. */
    private class TwoAnswers : Fetcher {
        val answers = mutableListOf<CompletableDeferred<String>>()
        override suspend fun get(path: String): String = CompletableDeferred<String>().also { answers += it }.await()
    }

    /** Excluir uma despesa com o Inicio ainda carregando: a resposta de antes chega por ultimo. */
    @Test
    fun aLateAnswerNeverReplacesTheNewerOneOnScreenNorInTheCopy() = runTest(UnconfinedTestDispatcher()) {
        val cache = MemoryCache()
        val server = TwoAnswers()
        val accounts = AccountsRepository(reader(server, cache))
        val seen = mutableListOf<Load<List<AccountDto>>>()
        val jobs = listOf(launch { accounts.accounts().collect { seen += it } }, launch { accounts.accounts().collect { seen += it } })

        server.answers[1].complete(newerJson)
        server.answers[0].complete(accountsJson)
        jobs.forEach { it.join() }

        assertEquals(BigDecimal("20"), (seen.last() as Load.Fresh).value.single().balance)
        assertEquals(newerJson, cache.entries["u1 /api/accounts"]?.body)
    }

    /** A de antes caiu depois que a nova chegou: nada de "sem conexão" com o servidor respondendo. */
    @Test
    fun aLateFailureNeverHidesTheNewerAnswer() = runTest(UnconfinedTestDispatcher()) {
        val server = TwoAnswers()
        val accounts = AccountsRepository(reader(server, MemoryCache()))
        val seen = mutableListOf<Load<List<AccountDto>>>()
        val jobs = listOf(launch { accounts.accounts().collect { seen += it } }, launch { accounts.accounts().collect { seen += it } })

        server.answers[1].complete(newerJson)
        server.answers[0].completeExceptionally(ApiException.Network(null))
        jobs.forEach { it.join() }

        assertEquals(BigDecimal("20"), (seen.last() as Load.Fresh).value.single().balance)
    }

    /** A nova caiu e a de antes respondeu: vale o que chegou. */
    @Test
    fun anOlderAnswerCountsWhenTheNewerReadingFailed() = runTest(UnconfinedTestDispatcher()) {
        val cache = MemoryCache()
        val server = TwoAnswers()
        val accounts = AccountsRepository(reader(server, cache))
        val seen = mutableListOf<Load<List<AccountDto>>>()
        val jobs = listOf(launch { accounts.accounts().collect { seen += it } }, launch { accounts.accounts().collect { seen += it } })

        server.answers[1].completeExceptionally(ApiException.Network(null))
        server.answers[0].complete(accountsJson)
        jobs.forEach { it.join() }

        assertEquals(BigDecimal("10.5"), (seen.last() as Load.Fresh).value.single().balance)
        assertEquals(accountsJson, cache.entries["u1 /api/accounts"]?.body)
    }

    @Test
    fun anUnauthorizedReadKeepsTheCopyAndSaysSo() = runTest {
        val cache = MemoryCache()
        cache.put("u1 /api/credit-cards", """[{"id":"k1","name":"Itaú","due_day":10,"credit_enabled":1}]""")
        val loads = CardsRepository(reader(FakeFetcher { throw ApiException.Unauthorized("Token expirado.") }, cache))
            .cards().toList()

        val failed = loads.last() as Load.Failed
        assertEquals("Token expirado.", (failed.error as ApiException.Unauthorized).serverMessage)
        assertEquals("Itaú", failed.cached?.value?.single()?.name)
    }

    @Test
    fun pathsAreTheWebOnes() = runTest {
        val fetcher = FakeFetcher { "[]" }
        val reader = reader(fetcher, MemoryCache())
        AccountsRepository(reader).accounts().toList()
        AccountsRepository(reader).accounts(includeArchived = true).toList()
        CategoriesRepository(reader).categories().toList()
        CategoriesRepository(reader).categories(includeArchived = true).toList()
        CardsRepository(reader).cards().toList()
        assertEquals(
            listOf(
                "/api/accounts",
                "/api/accounts?include_archived=1",
                "/api/categories",
                "/api/categories?include_archived=1",
                "/api/credit-cards",
            ),
            fetcher.paths,
        )
    }

    /** Corrigir a taxa de um titulo refaz o valor por tras: a tela aberta so sabe por aqui. */
    @Test
    fun theOpenScreenHearsWhenAQuoteChanged() = runTest {
        var answer = """{"updated_count":0}"""
        val repo = InvestimentosRepository(
            reader = reader(FakeFetcher { "{}" }, MemoryCache()),
            fetcher = FakeFetcher { "{}" },
            sender = Sender { _, _, _ -> answer },
            files = object : FileApi {
                override suspend fun upload(path: String, field: String, fileName: String, mimeType: String, bytes: ByteArray) = error("sem upload")
                override suspend fun download(path: String) = error("sem download")
            },
        )
        var changes = 0
        val listening = launch(UnconfinedTestDispatcher(testScheduler)) { repo.quotesChanged.collect { changes++ } }
        repo.updatePrices(mapOf("investment_id" to "m1"))
        assertEquals(0, changes)
        answer = """{"updated_count":1}"""
        repo.updatePrices(mapOf("investment_id" to "m1"))
        assertEquals(1, changes)
        listening.cancel()
    }
}
