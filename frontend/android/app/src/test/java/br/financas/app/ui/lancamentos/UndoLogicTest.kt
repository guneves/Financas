package br.financas.app.ui.lancamentos

import br.financas.app.data.ApiException
import br.financas.app.data.CachedBody
import br.financas.app.data.CachedReader
import br.financas.app.data.DeletedDto
import br.financas.app.data.Downloaded
import br.financas.app.data.FileApi
import br.financas.app.data.InboxWrite
import br.financas.app.data.LancamentosRepository
import br.financas.app.data.ReadCache
import br.financas.app.data.RestoredDto
import br.financas.app.data.Sender
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class UndoLogicTest {

    /** O servidor de mentira: anota o pedido e responde (ou lanca) o que o teste pede. */
    private class FakeSender(var answer: () -> String) : Sender {
        val calls = mutableListOf<Triple<String, String, String?>>()
        override suspend fun send(method: String, path: String, jsonBody: String?): String {
            calls += Triple(method, path, jsonBody)
            return answer()
        }
    }

    private object NoCache : ReadCache {
        override fun get(key: String): CachedBody? = null
        override fun put(key: String, body: String) = CachedBody(body, 0L)
        override fun clear() = Unit
    }

    private object NoFiles : FileApi {
        override suspend fun upload(path: String, field: String, fileName: String, mimeType: String, bytes: ByteArray) = error("sem arquivos")
        override suspend fun download(path: String): Downloaded = error("sem arquivos")
    }

    private fun repo(sender: Sender) =
        LancamentosRepository(CachedReader({ error("sem leituras") }, NoCache, { "u1" }), { error("sem leituras") }, sender, NoFiles)

    @Test
    fun undoOnlyWhenTheServerDeletedAndSentTheId() {
        assertEquals("abc", UndoLogic.undoIdOf(InboxWrite.Done(DeletedDto("abc"))))
        // Um servidor antigo (sem undo_id) ou um id em branco: sem "Desfazer", sem quebrar.
        assertNull(UndoLogic.undoIdOf(InboxWrite.Done(DeletedDto(null))))
        assertNull(UndoLogic.undoIdOf(InboxWrite.Done(DeletedDto("  "))))
        // Nao chegou ao servidor ou ele recusou: nada a desfazer.
        assertNull(UndoLogic.undoIdOf(InboxWrite.Offline))
        assertNull(UndoLogic.undoIdOf(InboxWrite.Refused(404, "Lançamento não encontrado.")))
        assertNull(UndoLogic.undoIdOf(InboxWrite.Conflict(null)))
    }

    @Test
    fun theNoticeCarriesTheUndoOnlyWithAnId() {
        val withUndo = UndoLogic.deletedNotice(InboxWrite.Done(DeletedDto("u-1")), "Lançamento excluído.", "Lançamento de volta.")
        assertEquals(LancNotice("Lançamento excluído.", "u-1", "Lançamento de volta."), withUndo)
        val plain = UndoLogic.deletedNotice(InboxWrite.Done(DeletedDto()), "Compra excluída.", "Compra de volta.")
        assertEquals(LancNotice("Compra excluída."), plain)
        assertNull(plain.undoId)
    }

    @Test
    fun deletingReadsTheUndoIdOfBothShapes() = runTest {
        val sender = FakeSender { """{"deleted": true, "undo_id": "t-9"}""" }
        val transaction = repo(sender).deleteTransactionUndoable("tx 1")
        assertEquals("t-9", UndoLogic.undoIdOf(transaction))
        assertEquals(Triple("DELETE", "/api/transactions/tx+1", null), sender.calls.last())

        sender.answer = { """{"deleted": 3, "kept_paid": 1, "ids": ["a", "b", "c"], "undo_id": "p-2"}""" }
        val purchase = repo(sender).deletePurchaseUndoable("p1")
        assertEquals("p-2", UndoLogic.undoIdOf(purchase))
        assertEquals(Triple("DELETE", "/api/cc-expenses/purchases/p1", null), sender.calls.last())

        // O servidor de antes: a exclusao deu, sem "Desfazer".
        sender.answer = { """{"deleted": true}""" }
        val old = repo(sender).deleteTransactionUndoable("tx2")
        assertEquals(InboxWrite.Done(DeletedDto()), old)
        sender.answer = { "" }
        assertEquals(InboxWrite.Done(DeletedDto()), repo(sender).deletePurchaseUndoable("p2"))
    }

    @Test
    fun restoringPostsTheUndoIdAndKeepsTheServerMessages() = runTest {
        val sender = FakeSender { """{"kind": "cc_purchase", "restored": {"cc_expenses": ["a"]}}""" }
        assertEquals(InboxWrite.Done(RestoredDto("cc_purchase")), repo(sender).restoreDeleted("p-2"))
        assertEquals(Triple("POST", "/api/deleted/p-2/restore", "{}"), sender.calls.last())

        // Passou o prazo (404) e ja voltou por outro caminho (409): a mensagem do servidor, como veio.
        sender.answer = { throw ApiException.Http(404, "Não dá mais para desfazer.") }
        assertEquals(InboxWrite.Refused(404, "Não dá mais para desfazer."), repo(sender).restoreDeleted("p-2"))
        sender.answer = { throw ApiException.Http(409, "Esse lançamento já voltou por outro caminho.") }
        assertEquals(InboxWrite.Conflict("Esse lançamento já voltou por outro caminho."), repo(sender).restoreDeleted("p-2"))
        sender.answer = { throw ApiException.Network(null) }
        assertEquals(InboxWrite.Offline, repo(sender).restoreDeleted("p-2"))
    }
}
