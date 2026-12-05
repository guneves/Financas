// node --test src/lib   (npm test em frontend/)
// Os mesmos casos estao em android/.../rules/HomeFlowTest.kt.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { flowPoint, flowSummary, investmentBreakdown, savingsRateText } from './homeFlow.js'

const month = (key, values = {}) => ({
  month: key,
  income: 0,
  expense: 0,
  invested: 0,
  redeemed: 0,
  others_paid: 0,
  others_received: 0,
  net: 0,
  balance: 0,
  ...values,
})

test('o ponto do grafico: saidas abaixo do zero, investimento e outras pessoas liquidos', () => {
  const point = flowPoint(month('2026-10', {
    income: 1000, expense: 250.5, invested: 300, redeemed: 100, others_paid: 40, others_received: 10, net: 519.5, balance: 5000,
  }))
  assert.equal(point.key, '2026-10')
  assert.equal(point.label, 'out/26')
  assert.equal(point.income, 1000)
  assert.equal(point.expense, -250.5)
  assert.equal(point.investment, -200)
  assert.equal(point.others, -30)
  assert.equal(point.net, 519.5)
  assert.equal(point.balance, 5000)
})

test('mes vazio nao vira -0; resgate maior que aporte fica acima do zero', () => {
  const empty = flowPoint(month('2026-01'))
  assert.ok(Object.is(empty.expense, 0))
  assert.ok(Object.is(empty.investment, 0))
  assert.ok(Object.is(empty.others, 0))
  assert.equal(flowPoint(month('2026-02', { invested: 100, redeemed: 350.25 })).investment, 250.25)
  assert.equal(flowPoint(month('2026-02', { others_received: 80.1 })).others, 80.1)
})

// Os dois meses do dono que mostraram o defeito (2026-12-05): o resultado do
// servidor ja descontava a Reserva, as barras nao.
test('a Reserva guardada soma ao investido: as barras fecham com o resultado', () => {
  const point = flowPoint(month('2026-11', {
    income: 4733.09, expense: 1713.72, invested: 2628.33, reserved: 1400, net: -1008.96,
  }))
  assert.equal(point.investment, -4028.33)
  assert.equal(point.reserved, 1400)
  assert.equal(point.unreserved, 0)
  const bars = Math.round((point.income + point.expense + point.investment + point.others) * 100) / 100
  assert.equal(bars, point.net)
  assert.deepEqual(investmentBreakdown(point), [
    { key: 'invested', value: 2628.33 },
    { key: 'reserved', value: 1400 },
  ])
})

test('o resgate da Reserva abate o investido do mes', () => {
  const point = flowPoint(month('2026-12', {
    income: 0.02, expense: 383.18, invested: 500, unreserved: 400.02, net: -483.14,
  }))
  assert.equal(point.investment, -99.98)
  const bars = Math.round((point.income + point.expense + point.investment + point.others) * 100) / 100
  assert.equal(bars, point.net)
  assert.deepEqual(investmentBreakdown(point), [
    { key: 'invested', value: 500 },
    { key: 'unreserved', value: 400.02 },
  ])
  // So o resgate da Reserva: acima do zero, e o detalhe diz de onde veio.
  const only = flowPoint(month('2026-12', { unreserved: 400.02 }))
  assert.equal(only.investment, 400.02)
  assert.deepEqual(investmentBreakdown(only), [{ key: 'unreserved', value: 400.02 }])
})

test('o detalhe do investido: some quando a unica parte e o proprio investido', () => {
  assert.deepEqual(investmentBreakdown(flowPoint(month('2026-10', { invested: 300 }))), [])
  assert.deepEqual(investmentBreakdown(flowPoint(month('2026-10'))), [])
  assert.deepEqual(investmentBreakdown(flowPoint(month('2026-10', { invested: 300, redeemed: 100 }))), [
    { key: 'invested', value: 300 },
    { key: 'redeemed', value: 100 },
  ])
  // Um servidor antigo, sem os campos da Reserva, desenha como antes.
  const old = flowPoint({ month: '2026-10', income: 0, expense: 0, invested: 300, redeemed: 0, others_paid: 0, others_received: 0, net: -300, balance: 0 })
  assert.equal(old.investment, -300)
  assert.equal(old.reserved, 0)
})

test('so a Reserva no periodo ja liga a serie de investimento e entra na media', () => {
  const summary = flowSummary([
    flowPoint(month('2026-11', { income: 1000, reserved: 1400 })),
    flowPoint(month('2026-12', { unreserved: 400 })),
  ])
  assert.equal(summary.hasInvestment, true)
  assert.equal(summary.hasData, true)
  assert.equal(summary.avgInvestment, 500)
  // A taxa de poupanca nao muda: o que foi guardado conta como poupado.
  assert.equal(summary.savingsRate, 100)
})

test('as medias contam so os meses com movimento', () => {
  const summary = flowSummary([
    flowPoint(month('2026-08')),
    flowPoint(month('2026-09', { income: 1000, expense: 400 })),
    flowPoint(month('2026-10', { income: 2000, expense: 600, invested: 500 })),
  ])
  assert.equal(summary.avgIncome, 1500)
  assert.equal(summary.avgExpense, 500)
  assert.equal(summary.avgInvestment, 250)
  assert.equal(Math.round(summary.savingsRate * 1000) / 1000, 66.667)
  assert.equal(summary.hasData, true)
  assert.equal(summary.hasInvestment, true)
  assert.equal(summary.hasOthers, false)
})

test('so outras pessoas ja e um mes com movimento; resgate deixa a media negativa', () => {
  const summary = flowSummary([
    flowPoint(month('2026-09', { others_paid: 30 })),
    flowPoint(month('2026-10', { redeemed: 200 })),
  ])
  assert.equal(summary.hasData, true)
  assert.equal(summary.hasOthers, true)
  assert.equal(summary.avgInvestment, -100)
  assert.equal(summary.avgIncome, 0)
  assert.equal(summary.savingsRate, null)
})

test('sem nenhum movimento: nada a mostrar, e a divisao e por um mes', () => {
  const summary = flowSummary([flowPoint(month('2026-10'))])
  assert.equal(summary.hasData, false)
  assert.equal(summary.avgIncome, 0)
  assert.equal(summary.savingsRate, null)
  assert.deepEqual(flowSummary([]).hasData, false)
})

test('despesa maior que a receita: taxa negativa', () => {
  const summary = flowSummary([flowPoint(month('2026-10', { income: 1000, expense: 1500 }))])
  assert.equal(summary.savingsRate, -50)
})

test('a taxa de poupanca com uma casa no maximo', () => {
  assert.equal(savingsRateText(null), '—')
  assert.equal(savingsRateText(200 / 3), '66,7%')
  assert.equal(savingsRateText(-50), '-50%')
  assert.equal(savingsRateText(12.25), '12,3%')
  assert.equal(savingsRateText(1234.56), '1.234,6%')
  assert.equal(savingsRateText(0), '0%')
})
