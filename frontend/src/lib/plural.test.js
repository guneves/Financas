// node --test src/lib   (npm test em frontend/)
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { countText, pluralWord } from './plural.js'

test('countText: zero no plural, um no singular, n no plural', () => {
  assert.equal(countText(0, 'conta', 'contas'), '0 contas')
  assert.equal(countText(1, 'conta', 'contas'), '1 conta')
  assert.equal(countText(3, 'conta', 'contas'), '3 contas')
  assert.equal(countText(2, 'cartão', 'cartões'), '2 cartões')
  assert.equal(countText(1, 'cartão', 'cartões'), '1 cartão')
})

test('countText: sem numero conta como zero', () => {
  assert.equal(countText(undefined, 'evento', 'eventos'), '0 eventos')
  assert.equal(countText(null, 'registro', 'registros'), '0 registros')
  assert.equal(countText('1', 'ativo', 'ativos'), '1 ativo')
})

test('pluralWord: so a palavra, para concordar o resto da frase', () => {
  assert.equal(pluralWord(0, 'foi', 'foram'), 'foram')
  assert.equal(pluralWord(1, 'foi', 'foram'), 'foi')
  assert.equal(pluralWord(7, 'foi', 'foram'), 'foram')
})
