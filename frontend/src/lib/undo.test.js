// node --test src/lib   (npm test em frontend/)
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { restorePath, UNDO_LABEL, UNDO_TOAST_MS, undoIdFrom, undoToastPlan } from './undo.js'

test('undoIdFrom: o id da resposta, ou vazio sem ele', () => {
  assert.equal(undoIdFrom({ deleted: true, undo_id: 'abc-123' }), 'abc-123')
  assert.equal(undoIdFrom({ deleted: 2, kept_paid: 0, ids: [1, 2], undo_id: ' x ' }), 'x')
  assert.equal(undoIdFrom({ deleted: true }), '')
  assert.equal(undoIdFrom({ undo_id: '' }), '')
  assert.equal(undoIdFrom({ undo_id: 42 }), '')
  assert.equal(undoIdFrom(null), '')
  assert.equal(undoIdFrom(undefined), '')
  assert.equal(undoIdFrom('ok'), '')
})

test('restorePath: POST /api/deleted/<id>/restore', () => {
  assert.equal(restorePath('abc-123'), '/api/deleted/abc-123/restore')
  assert.equal(restorePath('a/b'), '/api/deleted/a%2Fb/restore')
})

test('undoToastPlan: com undo_id, Desfazer por 8 s chamando restore com o id', () => {
  const calls = []
  const plan = undoToastPlan({ deleted: true, undo_id: 'u1' }, 'Lançamento excluído.', (id) => calls.push(id))
  assert.equal(plan.message, 'Lançamento excluído.')
  assert.equal(plan.options.duration, UNDO_TOAST_MS)
  assert.equal(UNDO_TOAST_MS, 8000)
  assert.equal(plan.options.action.label, UNDO_LABEL)
  assert.equal(plan.options.action.label, 'Desfazer')
  assert.equal(plan.options.action.to, undefined)
  plan.options.action.onClick()
  assert.deepEqual(calls, ['u1'])
})

test('undoToastPlan: resposta antiga sem undo_id, aviso sem botao', () => {
  let called = false
  const plan = undoToastPlan({ deleted: 3, kept_paid: 1, ids: [1] }, 'Compra excluída.', () => { called = true })
  assert.equal(plan.message, 'Compra excluída.')
  assert.deepEqual(plan.options, {})
  assert.equal(called, false)
  assert.deepEqual(undoToastPlan(undefined, 'Compra excluída.', () => {}).options, {})
})
