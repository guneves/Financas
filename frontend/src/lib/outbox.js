// A fila de envio: os lancamentos do "+ Novo" que ainda nao chegaram ao
// servidor (mobile-docs/steps-to-production.md, "Where the outbox lives").
//
// Uma fila, um remetente: a do navegador mora no IndexedDB e quem envia e
// este modulo. O APK tem a sua (nativa, outbox/ no Android), com as mesmas
// regras (OutboxRules.java ⇄ outboxRules.js).
//
// So criacao entra aqui, e so quando o pedido nao chegou ao app
// (ApiNetworkError, ou o proxy de autenticacao recusou: ApiProxyAuthError).
// Cada item leva um client_id, entao reenviar nunca duplica (migration 024).
// As regras estao em outboxRules.js, com testes.
import { useSyncExternalStore } from 'react'
import { apiFetch, getStoredAuth } from './api'
import { OUTBOX_STORE, storeAll, storeDelete, storePut } from './offlineStore'
import {
  ALREADY_DELIVERED_MESSAGE,
  NEEDS_ATTENTION,
  PENDING,
  buildItem,
  deliveredDiffers,
  editedItem,
  endpointFor,
  newClientId,
  outcomeOf,
  queuesCreation,
  sendOrder,
} from './outboxRules'

// Enquanto ha pendentes e o servidor nao responde, tenta de novo neste passo.
// O evento `online` nao basta: no PC o backend pode estar parado com a rede no ar.
const RETRY_MS = 30_000

// Uma criacao sem resposta neste prazo vai para a fila (o client_id torna o
// reenvio seguro). Sem isso, no celular com a VPN de pe e sem rede, o Salvar
// ficava girando. Sem rede nenhuma nem se tenta (backend.isOffline); o prazo
// e para sinal fraco ou o PC desligado.
const CREATE_TIMEOUT_MS = 6_000

const browserBackend = {
  all: () => storeAll(OUTBOX_STORE),
  put: (item) => storePut(OUTBOX_STORE, item),
  remove: (clientId) => storeDelete(OUTBOX_STORE, clientId),
  // Devolve { ok: true, data } | { network: true } | { proxyAuth: true } | { status, message }.
  async send(item) {
    try {
      const data = await apiFetch(endpointFor(item.kind), { method: 'POST', body: JSON.stringify(item.payload), timeoutMs: CREATE_TIMEOUT_MS })
      return { ok: true, data }
    } catch (error) {
      if (error?.network) return { network: true }
      if (error?.proxyAuth) return { proxyAuth: true }
      return { status: error.status || 0, message: error.message }
    }
  },
  isOffline: () => navigator.onLine === false,
}

const backend = browserBackend

let items = []
let loaded = false
let flushing = null
const listeners = new Set()

const currentUserId = () => getStoredAuth()?.user?.id || ''

function emit() {
  listeners.forEach((listener) => listener())
}

function setItems(next) {
  items = sendOrder(next)
  emit()
}

function subscribe(listener) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

const NO_ITEMS = []
let visibleCache = { source: null, userId: null, value: NO_ITEMS }

// So os itens de quem esta logado: a fila sobrevive ao logout (um login
// vencido nao pode perder lancamento), mas outro usuario nao a ve.
function getSnapshot() {
  const userId = currentUserId()
  if (visibleCache.source !== items || visibleCache.userId !== userId) {
    const value = userId ? items.filter((item) => item.user_id === userId) : NO_ITEMS
    visibleCache = { source: items, userId, value: value.length ? value : NO_ITEMS }
  }
  return visibleCache.value
}

export function useOutbox() {
  return useSyncExternalStore(subscribe, getSnapshot)
}

// A fila guardada e das abas todas: outra pode ter enviado, corrigido ou
// descartado um item. Relida antes e depois de cada envio, nunca so da memoria.
async function load() {
  try {
    setItems((await backend.all()) || [])
  } catch (error) {
    console.warn('Fila de envio indisponivel:', error)
    if (!loaded) setItems([])
  }
  loaded = true
}

async function save(item) {
  await backend.put(item)
  setItems([...items.filter((entry) => entry.client_id !== item.client_id), item])
}

async function removeItem(clientId) {
  await backend.remove(clientId)
  setItems(items.filter((entry) => entry.client_id !== clientId))
}

// O resultado de um envio so vale para a versao enviada (OutboxSender.java no
// APK): corrigido no meio do envio, o item fica pendente e a proxima rodada
// compara com o que o servidor gravou; descartado, nao volta para a fila.
const unchanged = (sent) => {
  const now = items.find((entry) => entry.client_id === sent.client_id)
  return Boolean(now) && JSON.stringify(now) === JSON.stringify(sent)
}

async function markAttention(sent, message) {
  if (unchanged(sent)) await save({ ...sent, status: NEEDS_ATTENTION, last_error: message })
}

export async function enqueue({ kind, payload }) {
  if (!loaded) await load()
  const item = buildItem({ kind, payload, userId: currentUserId() })
  await save(item)
  return item
}

// Editar um item da fila: o mesmo client_id, de volta a pendente (editedItem,
// em outboxRules.js; o "+ Novo" nativo grava o mesmo item pelo OutboxRules.java).
// null: o item saiu da fila (foi enviado) com o formulario aberto.
export async function updateItem(clientId, { kind, payload }) {
  await load()
  const current = items.find((entry) => entry.client_id === clientId)
  if (!current) return null
  const next = editedItem(current, { kind, payload })
  await save(next)
  return next
}

export function discardItem(clientId) {
  return removeItem(clientId)
}

// Envia a fila de quem esta logado, um item por vez, na ordem. Devolve
// { sent, kept, attention, stopped }. Chamadas simultaneas dividem a mesma rodada.
export function flush({ retryAttention = false } = {}) {
  if (flushing) return flushing
  flushing = (async () => {
    const summary = { sent: 0, kept: 0, attention: 0, stopped: '' }
    await load()
    const queue = getSnapshot().filter((item) => item.status === PENDING || retryAttention)
    if (!queue.length) return summary
    if (!getStoredAuth()?.access_token) {
      summary.stopped = 'login'
      summary.kept = queue.length
      return summary
    }

    for (let index = 0; index < queue.length; index += 1) {
      // A versao de agora: corrigido desde o comeco da rodada, vai o corrigido;
      // descartado, ou de quem ja saiu da sessao, nao vai.
      if (index) await load()
      const item = getSnapshot().find((entry) => entry.client_id === queue[index].client_id)
      if (!item) continue
      const result = await backend.send(item)
      await load()
      const outcome = outcomeOf(result)
      if (outcome === 'done' && item.edited && deliveredDiffers(item, result.data)) {
        // A primeira tentativa tinha chegado e a resposta se perdeu: o servidor
        // devolveu o lancamento antigo, sem a correcao. Nao some em silencio.
        await markAttention(item, ALREADY_DELIVERED_MESSAGE)
        summary.attention += 1
      } else if (outcome === 'done') {
        if (unchanged(item)) await removeItem(item.client_id)
        summary.sent += 1
      } else if (outcome === 'attention') {
        await markAttention(item, result.message || 'O servidor recusou este lançamento.')
        summary.attention += 1
      } else {
        // retry ou stop: este e os proximos ficam como estao.
        summary.stopped = outcome === 'stop' ? 'login' : 'offline'
        summary.kept = queue.length - index
        break
      }
    }
    return summary
  })().finally(() => {
    flushing = null
  })
  return flushing
}

// Um lancamento do "+ Novo". Tenta o servidor; se o pedido nao chegou, guarda
// na fila. Devolve { queued: false, data } ou { queued: true, item }. Um erro
// que o servidor respondeu (validacao, 401...) sobe como sempre.
export async function createEntry(kind, payload) {
  const body = { ...payload, client_id: payload.client_id || newClientId() }
  const offline = await Promise.resolve(backend.isOffline?.()).catch(() => false)
  if (offline) return { queued: true, item: await enqueue({ kind, payload: body }) }
  try {
    const data = await apiFetch(endpointFor(kind), { method: 'POST', body: JSON.stringify(body), timeoutMs: CREATE_TIMEOUT_MS })
    return { queued: false, data }
  } catch (error) {
    if (!queuesCreation(error)) throw error
    const item = await enqueue({ kind, payload: body })
    return { queued: true, item }
  }
}

let started = false

// Chamado uma vez no carregamento do app (main.jsx): le a fila e liga os
// gatilhos de envio — abrir, voltar para a aba, voltar a rede, e o passo lento.
export async function startOutbox() {
  if (started) return
  started = true
  await load()
  const tryFlush = async () => {
    await load()
    if (getSnapshot().some((item) => item.status === PENDING)) flush().catch(() => {})
  }
  window.addEventListener('online', tryFlush)
  window.addEventListener('finance-auth-change', () => {
    emit()
    tryFlush()
  })
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') tryFlush()
  })
  setInterval(() => {
    if (document.visibilityState === 'visible') tryFlush()
  }, RETRY_MS)
  tryFlush()
}
