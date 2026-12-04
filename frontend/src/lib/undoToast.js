// O aviso "Lançamento excluído." com o botao Desfazer (regra em lib/undo.js).
// O toque traz de volta pelo apiFetch, que invalida o cache: a tela aberta
// busca de novo sozinha. Recusado (404: passou o prazo ou ja foi usado; 409:
// voltou por outro caminho), a mensagem do servidor vai para `onError` (o
// AlertMessage da tela).
import { deletedApi } from './dataApi'
import { toast } from './toast'
import { undoToastPlan } from './undo'

export function toastDeleted(response, message, { restoredMessage, onError }) {
  const plan = undoToastPlan(response, message, async (undoId) => {
    try {
      await deletedApi.restore(undoId)
      toast(restoredMessage)
    } catch (error) {
      onError?.(error.message || 'Não foi possível desfazer.')
    }
  })
  return toast(plan.message, plan.options)
}
