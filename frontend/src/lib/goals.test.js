// node --test src/lib   (npm test em frontend/)
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { forecastHint, forecastText, formFromGoal, goalBadge, payloadFromForm, shortMonthYear } from './goals.js'

test('shortMonthYear: mes curto sem ponto e o ano inteiro', () => {
  assert.equal(shortMonthYear('2028-10'), 'out/2028')
  assert.equal(shortMonthYear('2027-05'), 'mai/2027')
  assert.equal(shortMonthYear('2030-01'), 'jan/2030')
})

test('forecastText: alcancada, renda, sem previsao ou o mes', () => {
  assert.equal(forecastText({ reached: true, kind: 'PORTFOLIO', estimated_month: '2028-10' }), 'Alcançada')
  assert.equal(forecastText({ reached: false, kind: 'MONTHLY_INCOME', estimated_month: null }), '—')
  assert.equal(forecastText({ reached: false, kind: 'PORTFOLIO', estimated_month: null }), 'Sem previsão')
  assert.equal(forecastText({ reached: false, kind: 'PORTFOLIO', estimated_month: '2028-12' }), 'dez/2028')
})

test('forecastHint: anos e meses, no singular quando e um', () => {
  const goal = (months) => ({ reached: false, kind: 'PORTFOLIO', estimated_month: '2030-01', estimated_months: months })
  assert.equal(forecastHint(goal(27)), 'em 2 anos e 3 meses')
  assert.equal(forecastHint(goal(13)), 'em 1 ano e 1 mês')
  assert.equal(forecastHint(goal(24)), 'em 2 anos')
  assert.equal(forecastHint(goal(5)), 'em 5 meses')
  assert.equal(forecastHint(goal(0)), '')
  assert.equal(forecastHint({ reached: false, kind: 'PORTFOLIO', estimated_month: null }), 'Informe um aporte mensal')
  assert.equal(forecastHint({ reached: true, kind: 'PORTFOLIO', estimated_month: '2030-01', estimated_months: 3 }), '')
  assert.equal(forecastHint({ reached: false, kind: 'MONTHLY_INCOME', estimated_month: null }), '')
})

test('goalBadge: alcancada vence o prazo; sem data, nenhum selo', () => {
  assert.deepEqual(goalBadge({ reached: true, on_track: false }), { label: 'Alcançada', tone: 'success' })
  assert.deepEqual(goalBadge({ reached: false, on_track: false }), { label: 'Fora do prazo', tone: 'warning' })
  assert.deepEqual(goalBadge({ reached: false, on_track: true }), { label: 'No prazo', tone: 'neutral' })
  assert.equal(goalBadge({ reached: false, on_track: null }), null)
})

test('o formulario da meta: "100.000" e cem mil, e editar sem mexer grava o mesmo valor', () => {
  const form = { name: 'Reserva', kind: 'PORTFOLIO', asset_class: 'STOCKS', target_amount: '100.000', monthly_contribution: '1.500,50', annual_return_percent: '8.5', target_date: '' }
  const payload = payloadFromForm(form)
  assert.equal(payload.target_amount, 100000)
  assert.equal(payload.monthly_contribution, 1500.5)
  assert.equal(payload.annual_return_percent, 8.5)
  assert.equal(payload.asset_class, null)
  assert.equal(payloadFromForm({ ...form, monthly_contribution: '' }).monthly_contribution, 0)
  assert.throws(() => payloadFromForm({ ...form, target_amount: 'abc' }), /valor válido/)
  assert.throws(() => payloadFromForm({ ...form, target_amount: '0' }), /valor válido/)
  assert.throws(() => payloadFromForm({ ...form, monthly_contribution: '1.2.3' }), /aporte/)

  const goal = { name: 'Casa', kind: 'PORTFOLIO', asset_class: null, target_amount: 250000.75, monthly_contribution: 1234.5, annual_return_percent: null, target_date: null }
  assert.equal(formFromGoal(goal).target_amount, '250000,75')
  assert.deepEqual(payloadFromForm(formFromGoal(goal)), goal)
})
