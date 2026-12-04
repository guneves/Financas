package br.financas.app.ui.lancamentos

import br.financas.app.data.DeletedDto
import br.financas.app.data.InboxWrite

/**
 * Um toast de Extrato/Cartoes. Com [undoId], o toast leva "Desfazer" (UndoLogic.WINDOW_MS) e, tocado,
 * a tela pede a volta e diz [restoredMessage].
 */
data class LancNotice(val message: String, val undoId: String? = null, val restoredMessage: String = "")

/** As regras puras do "Desfazer" de uma exclusao (testes: UndoLogicTest). */
object UndoLogic {
    /** Quanto o toast com "Desfazer" fica na tela (o servidor guarda o desfazer por 10 min). */
    const val WINDOW_MS = 8_000L

    /**
     * O id do "Desfazer": so quando o servidor fez a exclusao e mandou o `undo_id`. Sem rede, recusado
     * ou um servidor antigo (sem o campo): null, e o toast sai sem o botao.
     */
    fun undoIdOf(result: InboxWrite<DeletedDto>): String? =
        (result as? InboxWrite.Done)?.value?.undoId?.trim()?.takeIf { it.isNotEmpty() }

    /** O toast de uma exclusao que deu: com "Desfazer" quando ha [undoIdOf]. */
    fun deletedNotice(result: InboxWrite<DeletedDto>, message: String, restoredMessage: String): LancNotice {
        val undoId = undoIdOf(result)
        return if (undoId == null) LancNotice(message) else LancNotice(message, undoId, restoredMessage)
    }
}
