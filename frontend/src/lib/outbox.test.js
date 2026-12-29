// node --test src/lib   (npm test em frontend/)
// A fila de verdade (outbox.js), com a rede e o IndexedDB de mentira: o que
// acontece quando um item muda enquanto esta sendo enviado.
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { test } from 'node:test'

const server = { stored: new Map(), send: async () => ({}) }
globalThis.outboxTestServer = server

const stubs = {
  // Os testes rodam sem node_modules (o deploy nao faz `npm ci` antes deles).
  react: 'export const useSyncExternalStore = () => {}',
  './api': `
    export const getStoredAuth = () => ({ access_token: 't', user: { id: 'u' } })
    export const apiFetch = (path, options) => globalThis.outboxTestServer.send(path, JSON.parse(options.body))
  `,
  './offlineStore': `
    const { stored } = globalThis.outboxTestServer
    export const OUTBOX_STORE = 'outbox'
    export const storeAll = async () => [...stored.values()]
    export const storePut = async (store, item) => { stored.set(item.client_id, item) }
    export const storeDelete = async (store, id) => { stored.delete(id) }
  `,
}
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.endsWith('/lib/outbox.js')) {
      if (stubs[specifier]) return { url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}`, shortCircuit: true }
      // O Vite aceita o import sem extensao; o node, nao.
      if (specifier === './outboxRules') return nextResolve('./outboxRules.js', context)
    }
    return nextResolve(specifier, context)
  },
})
const { discardItem, enqueue, flush, updateItem } = await import('./outbox.js')

const queued = () => [...server.stored.values()]
const spend = (amount) => ({ type: 'EXPENSE', amount, description: 'Mercado', date: '2026-12-01', account_id: 'conta' })

// Um envio que para no meio: `arrived` avisa que chegou, `answer` responde.
function heldRequest() {
  const held = {}
  held.arrived = new Promise((resolve) => {
    server.send = (path, body) => new Promise((respond, reject) => {
      held.answer = () => respond({ ...body, id: 'novo' })
      held.refuse = (error) => reject(error)
      resolve(body)
    })
  })
  return held
}

test('corrigido no meio do envio: a correcao nao se perde com a resposta da versao antiga', async () => {
  const item = await enqueue({ kind: 'EXPENSE', payload: spend(10) })
  const held = heldRequest()
  const sending = flush()
  assert.equal((await held.arrived).amount, 10)
  await updateItem(item.client_id, { kind: 'EXPENSE', payload: spend(25) })
  held.answer()
  await sending
  assert.deepEqual(queued().map((entry) => [entry.payload.amount, entry.status]), [[25, 'pending']])
  await discardItem(item.client_id)
})

test('descartado no meio do envio: a recusa do servidor nao o devolve para a fila', async () => {
  const item = await enqueue({ kind: 'EXPENSE', payload: spend(10) })
  const held = heldRequest()
  const sending = flush()
  await held.arrived
  await discardItem(item.client_id)
  held.refuse({ status: 400, message: 'Valor invalido.' })
  await sending
  assert.deepEqual(queued(), [])
})

test('corrigido antes da vez dele na rodada: vai o corrigido, uma vez so', async () => {
  await enqueue({ kind: 'EXPENSE', payload: spend(1) })
  const second = await enqueue({ kind: 'EXPENSE', payload: spend(2) })
  const held = heldRequest()
  const sending = flush()
  await held.arrived
  await updateItem(second.client_id, { kind: 'EXPENSE', payload: spend(3) })
  const sent = []
  server.send = async (path, body) => { sent.push(body.amount); return { ...body, id: 'x' } }
  held.answer()
  await sending
  assert.deepEqual(sent, [3])
  assert.deepEqual(queued(), [])
})

test('corrigir um item que ja foi enviado devolve null, para a tela avisar', async () => {
  const item = await enqueue({ kind: 'EXPENSE', payload: spend(10) })
  server.send = async (path, body) => ({ ...body, id: 'x' })
  await flush()
  assert.equal(await updateItem(item.client_id, { kind: 'EXPENSE', payload: spend(25) }), null)
  assert.deepEqual(queued(), [])
})

// Outra aba do mesmo aparelho: mexe no guardado, e a memoria desta nao sabe.
const otherTab = {
  discard: (id) => server.stored.delete(id),
  edit: (id, amount) => {
    const item = server.stored.get(id)
    server.stored.set(id, { ...item, payload: { ...item.payload, amount }, edited: true })
  },
}

test('descartado, ou ja enviado, em outra aba: esta nao envia de novo', async () => {
  const item = await enqueue({ kind: 'EXPENSE', payload: spend(10) })
  otherTab.discard(item.client_id)
  const sent = []
  server.send = async (path, body) => { sent.push(body.amount); return { ...body, id: 'x' } }
  await flush()
  assert.deepEqual(sent, [])
  assert.equal(await updateItem(item.client_id, { kind: 'EXPENSE', payload: spend(25) }), null)
  assert.deepEqual(queued(), [])
})

test('corrigido em outra aba: vai o corrigido, e o corrigido no meio do envio fica na fila', async () => {
  const item = await enqueue({ kind: 'EXPENSE', payload: spend(10) })
  otherTab.edit(item.client_id, 25)
  const held = heldRequest()
  const sending = flush()
  assert.equal((await held.arrived).amount, 25)
  otherTab.edit(item.client_id, 40)
  held.answer()
  await sending
  assert.deepEqual(queued().map((entry) => entry.payload.amount), [40])
  await discardItem(item.client_id)
})
