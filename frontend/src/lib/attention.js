// "Precisa de atencao" fora do Inicio: o sino do cabecalho le os mesmos avisos
// que o Inicio, de GET /api/attention (services/attention.py), com a mesma
// chave de query — o pedido e um so.
//
// Dispensar um aviso no Inicio e por aparelho (localStorage) e por caso: o
// mesmo aviso nao volta ao Inicio, um novo volta. O sino mostra todos.
import { useMemo, useSyncExternalStore } from 'react'
import { attentionApi, budgetsApi, homeApi } from './dataApi'
import { useOutbox } from './outbox'
import { applyPendingToHome } from './outboxRules'
import { useQuery } from './queries'
import { addDismissed, withWaiting } from './attentionRules'
import { useReviewQueue } from './reviewQueue'

const DISMISSED_KEY = '@financeMVP:attentionDismissed'
const NO_ITEMS = []

let dismissed = (() => {
  try {
    const stored = JSON.parse(localStorage.getItem(DISMISSED_KEY) || '[]')
    return Array.isArray(stored) ? stored.filter((key) => typeof key === 'string') : []
  } catch {
    return []
  }
})()

const listeners = new Set()

function subscribe(listener) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function dismissAttention(keys) {
  dismissed = addDismissed(dismissed, keys)
  try {
    localStorage.setItem(DISMISSED_KEY, JSON.stringify(dismissed))
  } catch {
    // Sem localStorage a dispensa so dura ate recarregar a pagina.
  }
  listeners.forEach((listener) => listener())
}

export function useDismissedAttention() {
  return useSyncExternalStore(subscribe, () => dismissed)
}

// Os paineis de historico do Inicio (GET /api/home/panels, services/home_panels.py):
// despesas por categoria, ritmo de gastos, as compras das proximas faturas e os
// parcelamentos abertos, somados no servidor (o mesmo pedido do APK). A fila
// do aparelho nao entra: um lancamento pendente so conta aqui depois de enviado
// (dono 2026-11-13); o saldo e o "Saiu" continuam com os pendentes (useHome).
export function useHomePanels() {
  return useQuery({ queryKey: ['inicio', 'paineis'], queryFn: () => homeApi.panels() })
}

export function useInicioBudget(month) {
  return useQuery({ queryKey: ['inicio', 'orcamento', month], queryFn: () => budgetsApi.month(month) })
}

// Os 12 meses do fluxo do Inicio, o saldo em contas e a proxima fatura de cada
// cartao (GET /api/home). Os lancamentos guardados no aparelho entram por cima
// (applyPendingToHome): o saldo vira estimativa e a despesa entra no "Saiu".
export const HOME_MONTHS = 12

export function useHome() {
  const query = useQuery({ queryKey: ['inicio', 'home'], queryFn: () => homeApi.get({ months: HOME_MONTHS }) })
  const pending = useOutbox()
  const data = useMemo(() => (query.data ? applyPendingToHome(query.data, pending) : query.data), [query.data, pending])
  return { ...query, data }
}

// Os avisos de agora (o sino e os cartoes do Inicio): os do servidor e, quando
// algo nao gravou sozinho, "N movimentos esperam voce decidir" (o `waiting` da
// mesma leitura de GET /api/review que o Extrato usa).
export function useAttentionItems() {
  const query = useQuery({ queryKey: ['atencao'], queryFn: () => attentionApi.list() })
  const { waiting } = useReviewQueue()
  const items = query.data?.items || NO_ITEMS
  return useMemo(() => withWaiting(items, waiting), [items, waiting])
}
