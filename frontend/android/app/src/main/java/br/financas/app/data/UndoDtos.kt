package br.financas.app.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * A resposta de um DELETE que se desfaz (DELETE /api/transactions/<id> e
 * /api/cc-expenses/purchases/<id>): so o `undo_id` interessa. Um servidor antigo nao o manda (null):
 * a tela nao oferece "Desfazer".
 */
@Serializable
data class DeletedDto(@SerialName("undo_id") val undoId: String? = null)

/** POST /api/deleted/<undo_id>/restore: o que voltou ("transaction" ou "cc_purchase"). */
@Serializable
data class RestoredDto(val kind: String? = null)
