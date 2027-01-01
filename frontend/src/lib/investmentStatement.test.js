import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  buildInvestmentStatement,
  entryDetail,
  groupEntriesByDay,
  movementDateValue,
  movementEntry,
  proceedEntry,
  statementTotals,
} from './investmentStatement.js'

// Uma compra da Pluggy: o preco do pregao, com a taxa a parte.
const buy = { id: 'm1', asset_class: 'STOCKS', ticker_or_name: 'BBAS3', quantity: 10, average_price: 20, fee_amount: 1, metadata: { purchase_date: '2026-03-01', source: 'open_finance' } }
const sale = { id: 'm2', asset_class: 'STOCKS', ticker_or_name: 'BBAS3', quantity: -5, average_price: 20, realized_net_proceeds: 120, metadata: { sale_date: '2026-05-01', sale_price: 25 } }
const bonus = { id: 'm3', asset_class: 'STOCKS', ticker_or_name: 'ITSA4', quantity: 2, average_price: 0, metadata: { purchase_date: '2026-03-01', corporate_action_id: 'ca' } }
const redemption = { id: 'm4', asset_class: 'FIXED_INCOME', ticker_or_name: 'LCI', quantity: -1, current_price: 1000, metadata: { is_redemption: true, redemption_date: '2026-04-01' } }
const paid = { id: 'p1', proceeds_type: 'JCP', payment_date: '2026-06-11', net_amount: 8.25, tax_amount: 1.75, eligible_quantity: 10, amount_per_unit: 1, asset: { ticker: 'BBAS3' }, sync_key: 'k' }
const future = { id: 'p2', proceeds_type: 'DIVIDEND', payment_date: '2026-12-20', net_amount: 5, tax_amount: 0, asset: { ticker: 'KLBN4' } }

test('a compra sai com a taxa, a venda entra pelo liquido, bonificacao e zero', () => {
  assert.equal(movementEntry(buy).amount, -201)
  assert.equal(movementEntry(buy).kind, 'Compra')
  assert.equal(movementEntry(sale).amount, 120)
  assert.equal(movementEntry(sale).kind, 'Venda')
  assert.equal(movementEntry(bonus).amount, 0)
  assert.equal(movementEntry(bonus).kind, 'Bonificação')
})

test('a compra digitada ja traz a taxa no preco: 10 x 100 + 5 sai 1.005, como na conta', () => {
  const typed = { id: 'm5', asset_class: 'STOCKS', ticker_or_name: 'BBAS3', quantity: 10, average_price: 100.5, fee_amount: 5, metadata: { purchase_date: '2026-03-01', other_costs: 5 } }
  assert.equal(movementEntry(typed).amount, -1005)
  // A mesma, vinda da Pluggy: 100 no pregao e a taxa a parte.
  assert.equal(movementEntry({ ...typed, average_price: 100, metadata: { ...typed.metadata, source: 'open_finance' } }).amount, -1005)
  // Renda fixa: o valor gravado traz a taxa nos dois casos.
  const bond = { ...typed, asset_class: 'FIXED_INCOME', quantity: 1, average_price: 1005 }
  assert.equal(movementEntry(bond).amount, -1005)
  assert.equal(movementEntry({ ...bond, metadata: { source: 'open_finance' } }).amount, -1005)
})

test('a operacao leva o id para ser excluida; bonificacao nao se exclui', () => {
  assert.equal(movementEntry(buy).movementId, buy.id)
  assert.equal(movementEntry(buy).deletable, true)
  assert.equal(movementEntry(sale).deletable, true)
  assert.equal(movementEntry(bonus).deletable, false)
})

test('sem data no metadata vale a gravada na operacao, nao o created_at em UTC', () => {
  const late = { ...buy, metadata: {}, transaction_date: '2026-06-30', created_at: '2026-07-01T01:30:00.000Z' }
  assert.equal(movementEntry(late).date, '2026-06-30')
  // A edicao em Operacoes parte da mesma data.
  assert.equal(movementDateValue(late), '2026-06-30')
  assert.equal(movementDateValue({ ...late, metadata: { purchase_date: '2026-06-10' } }), '2026-06-10')
})

test('renda fixa e aporte/resgate, sem quantidade', () => {
  const entry = movementEntry(redemption)
  assert.equal(entry.kind, 'Resgate')
  assert.equal(entry.amount, 1000)
  assert.equal(entry.quantity, null)
  assert.equal(entry.date, '2026-04-01')
})

test('provento entra pelo liquido e o futuro fica agendado', () => {
  assert.equal(proceedEntry(paid, '2026-10-16').amount, 8.25)
  assert.equal(proceedEntry(paid, '2026-10-16').scheduled, false)
  assert.equal(proceedEntry(paid, '2026-10-16').automatic, true)
  assert.equal(proceedEntry(future, '2026-10-16').scheduled, true)
})

test('lista do mais novo ao mais antigo, filtrada por tipo e busca', () => {
  const all = buildInvestmentStatement([buy, sale], [paid, future], { today: '2026-10-16' })
  assert.deepEqual(all.map((e) => e.id), ['prov:p2', 'prov:p1', 'mov:m2', 'mov:m1'])
  assert.deepEqual(buildInvestmentStatement([buy], [paid], { kind: 'PROCEEDS' }).map((e) => e.id), ['prov:p1'])
  assert.deepEqual(buildInvestmentStatement([buy], [paid], { kind: 'MOVEMENTS' }).map((e) => e.id), ['mov:m1'])
  assert.deepEqual(buildInvestmentStatement([buy, bonus], [], { query: 'itsa' }).map((e) => e.id), ['mov:m3'])
})

test('totais separam aporte, retirada, provento recebido e agendado', () => {
  const entries = buildInvestmentStatement([buy, sale], [paid, future], { today: '2026-10-16' })
  assert.deepEqual(statementTotals(entries), { invested: 201, withdrawn: 120, proceeds: 8.25, scheduled: 5 })
})

test('o total do dia ignora o agendado', () => {
  const groups = groupEntriesByDay([
    { date: '2026-12-20', amount: 5, scheduled: true },
    { date: '2026-03-01', amount: -201, scheduled: false },
    { date: '2026-03-01', amount: 0, scheduled: false },
  ])
  assert.deepEqual(groups.map((g) => [g.date, g.items.length, g.total]), [['2026-12-20', 1, 0], ['2026-03-01', 2, -201]])
})

test('no mesmo dia, operacoes antes de proventos', () => {
  const sameDay = { ...paid, id: 'p3', payment_date: '2026-03-01' }
  const ids = buildInvestmentStatement([buy], [sameDay], { today: '2026-10-16' }).map((e) => e.id)
  assert.deepEqual(ids, ['mov:m1', 'prov:p3'])
})

test('o detalhe da linha usa os formatadores da tela: no modo privado a quantidade some', () => {
  const plain = { quantity: String, unitMoney: (value) => `u${value}`, money: (value) => `m${value}` }
  assert.equal(entryDetail(movementEntry(buy), plain), '10 un. · u20')
  assert.equal(entryDetail(proceedEntry(paid, '2026-07-01'), plain), '10 cotas · u1/cota · IR m1.75')
  const hidden = { quantity: () => '••', unitMoney: () => '••', money: () => '••' }
  assert.equal(entryDetail(proceedEntry(paid, '2026-07-01'), hidden), '•• cotas · ••/cota · IR ••')
})
