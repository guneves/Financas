// "Desfazer" depois de excluir (lancamento do Extrato, compra no cartao). O
// servidor guarda o que saiu por 10 min e devolve um `undo_id` na resposta do
// DELETE; POST /api/deleted/<undo_id>/restore traz de volta. Aqui so a decisao,
// sem React nem api.js (testada em undo.test.js); quem mostra o aviso e
// lib/undoToast.js.

// Quanto tempo o aviso fica com o botao (o servidor aceita por 10 min).
export const UNDO_TOAST_MS = 8000

export const UNDO_LABEL = 'Desfazer'

// O id do desfazer na resposta, ou '' (servidor antigo, resposta sem ele).
export function undoIdFrom(response) {
  const id = response && typeof response === 'object' ? response.undo_id : null
  return typeof id === 'string' && id.trim() ? id.trim() : ''
}

export function restorePath(undoId) {
  return `/api/deleted/${encodeURIComponent(undoId)}/restore`
}

// O aviso de sucesso de uma exclusao: a mensagem, e o botao "Desfazer" so
// quando a resposta trouxe o id. `restore(undoId)` e chamado no toque.
export function undoToastPlan(response, message, restore) {
  const undoId = undoIdFrom(response)
  if (!undoId) return { message, options: {} }
  return {
    message,
    options: {
      duration: UNDO_TOAST_MS,
      action: { label: UNDO_LABEL, onClick: () => restore(undoId) },
    },
  }
}
