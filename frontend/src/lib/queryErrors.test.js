// node --test src/lib   (npm test em frontend/)
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { firstQueryError, reportError } from './queryErrors.js'

// Um useState de mentira: aceita o valor ou a funcao.
const state = () => {
  const box = { value: '' }
  box.set = (next) => { box.value = typeof next === 'function' ? next(box.value) : next }
  return box
}

test('varias leituras: vale o primeiro erro da lista', () => {
  const first = new Error('casa')
  assert.equal(firstQueryError([{ error: null }, { error: first }, { error: new Error('outro') }]), first)
  assert.equal(firstQueryError({ error: first }), first)
  assert.equal(firstQueryError([{ error: null }, {}]), undefined)
})

test('a leitura voltou: o aviso dela sai, e o de uma gravacao fica', () => {
  const screen = state()
  const clear = reportError(new Error('Sem conexão'), screen.set, 'Não foi possível carregar.')
  assert.equal(screen.value, 'Sem conexão')
  clear()
  assert.equal(screen.value, '')

  const later = reportError({}, screen.set, 'Não foi possível carregar.')
  assert.equal(screen.value, 'Não foi possível carregar.')
  screen.set('Valor inválido.')
  later()
  assert.equal(screen.value, 'Valor inválido.')
  assert.equal(reportError(undefined, screen.set, 'x'), undefined)
})
