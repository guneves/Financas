package br.financas.app.data

import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AjustesRepositoryTest {

    private object NoCache : ReadCache {
        override fun get(key: String): CachedBody? = null
        override fun put(key: String, body: String) = CachedBody(body, 0L)
        override fun clear() = Unit
    }

    private class FakeServer(var answer: () -> String) : Fetcher, Sender {
        val calls = mutableListOf<Triple<String, String, String?>>()
        override suspend fun get(path: String): String = send("GET", path, null)
        override suspend fun send(method: String, path: String, jsonBody: String?): String {
            calls += Triple(method, path, jsonBody)
            return answer()
        }
    }

    private fun TestScope.repository(server: FakeServer) =
        AjustesRepository(CachedReader(server, NoCache, { "u1" }, io = UnconfinedTestDispatcher(testScheduler)), server)

    /** Conferencia: "Aconteceu" manda a linha do app e a resposta ja e a lista nova. */
    @Test
    fun confirmingAnAppOnlyRowSendsItsTableAndReadsTheNewList() = runTest {
        val server = FakeServer {
            """{"items":[{"id":"i1","accounts":[{"id":"o1","check":{"app_only":[],"app_only_count":0,
                "confirmed":[{"id":"t1","table":"transactions","date":"2026-10-26","amount":-30,"description":"Feira"}]}}]}]}"""
        }
        val row = OpenFinanceCheckRowDto(id = "t1", table = "transactions", date = "2026-10-26")
        val result = repository(server).confirmOpenFinanceRow(row, undo = false)
        val check = (result as InboxWrite.Done).value.items.single().accounts.single().check!!
        assertTrue(check.appOnly.isEmpty())
        assertEquals("t1", check.confirmed.single().id)

        repository(server).confirmOpenFinanceRow(check.confirmed.single(), undo = true)
        assertEquals(
            listOf(
                Triple("POST", "/api/open-finance/check/confirm", """{"table":"transactions","id":"t1","undo":false}"""),
                Triple("POST", "/api/open-finance/check/confirm", """{"table":"transactions","id":"t1","undo":true}"""),
            ),
            server.calls,
        )
    }

    @Test
    fun theServerRefusalIsShownAsItCame() = runTest {
        val server = FakeServer { throw ApiException.Http(404, "Lancamento nao encontrado.") }
        val result = repository(server).confirmOpenFinanceRow(OpenFinanceCheckRowDto(id = "x", table = "transactions"), undo = false)
        assertEquals(InboxWrite.Refused(404, "Lancamento nao encontrado."), result)
    }
}
