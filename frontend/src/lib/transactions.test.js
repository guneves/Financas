import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  blockedRecurringMessage,
  bankingAccounts,
  bankingTransactions,
  reserveAccounts,
  withoutForeignEntries,
  cardPurchaseKey,
  cardSignedAmount,
  isInvoicePayment,
  isCardRefund,
  isInvestmentInflow,
  isInvestmentOutflow,
} from './transactions.js'

const accounts = [
  { id: 'banco', type: 'CHECKING', balance: 1000, initial_balance: 800 },
  { id: 'poupanca', type: 'SAVINGS', balance: 500, initial_balance: 500 },
  { id: 'corretora', type: 'BROKERAGE', balance: 7000, initial_balance: 5000 },
]

// O saldo em contas e o saldo inicial sem a Corretora (consolidatedBalance,
// openingBalanceTotal) sao do servidor: backend/tests/test_home.py,
// test_corretora_is_not_saldo_em_conta, com estas mesmas contas.
test('a Corretora account is not a banking account', () => {
  assert.deepEqual(bankingAccounts(accounts).map((account) => account.id), ['banco', 'poupanca'])
})

test('the Reserva is apart from the banking accounts', () => {
  const withReserve = [...accounts, { id: 'reserva', type: 'SAVINGS', is_reserve: true, balance: 1400 }]
  assert.deepEqual(bankingAccounts(withReserve).map((account) => account.id), ['banco', 'poupanca'])
  assert.deepEqual(reserveAccounts(withReserve).map((account) => account.id), ['reserva'])
})

test('what happens inside the Corretora stays out of the banking view', () => {
  const rows = [
    { id: 'compra', type: 'EXPENSE', account_id: 'corretora', amount: 200, source_type: 'INVESTMENT_TRANSACTION' },
    { id: 'provento', type: 'INCOME', account_id: 'corretora', amount: 30, source_type: 'INVESTMENT_PROCEED' },
    { id: 'mercado', type: 'EXPENSE', account_id: 'banco', amount: 50, category: 'Alimentação' },
  ]
  assert.deepEqual(bankingTransactions(rows, accounts).map((row) => row.id), ['mercado'])
})

test('a transfer into the Corretora is an aporte, out of it a resgate', () => {
  const rows = [
    { id: 'ida', type: 'TRANSFER', account_id: 'banco', transfer_account_id: 'corretora', amount: 300 },
    { id: 'volta', type: 'TRANSFER', account_id: 'corretora', transfer_account_id: 'poupanca', amount: 100 },
  ]
  const [ida, volta] = bankingTransactions(rows, accounts)
  assert.equal(ida.type, 'EXPENSE')
  assert.equal(ida.account_id, 'banco')
  assert.ok(isInvestmentOutflow(ida))
  assert.equal(volta.type, 'INCOME')
  assert.equal(volta.account_id, 'poupanca')
  assert.ok(isInvestmentInflow(volta))
})

test('transfers between banks stay transfers; between brokerages they leave', () => {
  const two = [...accounts, { id: 'xp', type: 'BROKERAGE', balance: 0 }]
  const rows = [
    { id: 'bancos', type: 'TRANSFER', account_id: 'banco', transfer_account_id: 'poupanca', amount: 10 },
    { id: 'corretoras', type: 'TRANSFER', account_id: 'corretora', transfer_account_id: 'xp', amount: 10 },
  ]
  const result = bankingTransactions(rows, two)
  assert.deepEqual(result.map((row) => [row.id, row.type]), [['bancos', 'TRANSFER']])
})

test('without a Corretora nothing changes', () => {
  const rows = [{ id: 'a', type: 'EXPENSE', account_id: 'banco', amount: 1 }]
  assert.equal(bankingTransactions(rows, accounts.slice(0, 2)), rows)
})

test('the Corretora balance is summed apart, for the investments area', async () => {
  const { portfolioCashBalance } = await import('./transactions.js')
  assert.equal(portfolioCashBalance(accounts), 7000)
  assert.equal(portfolioCashBalance(accounts.slice(0, 2)), 0)
})

test('a card refund subtracts from the invoice; a purchase adds', () => {
  assert.equal(cardSignedAmount({ amount: 120.5 }), 120.5)
  assert.equal(cardSignedAmount({ amount: 120.5, kind: 'PURCHASE' }), 120.5)
  assert.equal(cardSignedAmount({ amount: '40', kind: 'REFUND' }), -40)
  assert.equal(isCardRefund({ kind: 'REFUND' }), true)
  assert.equal(isCardRefund({}), false)
})

test('a card purchase is its client_id: two identical rides stay two purchases', () => {
  const ride = { card_id: 'c1', description: 'Uber', purchase_date: '2026-10-10', category: 'Transporte', amount: '10', installment_info: '1/1' }
  const first = { ...ride, id: 'a', client_id: 'compra-a' }
  const second = { ...ride, id: 'b', client_id: 'compra-b' }
  assert.notEqual(cardPurchaseKey(first), cardPurchaseKey(second))
  // As parcelas de uma compra dividem o client_id (e podem diferir em 1 centavo).
  const installments = [
    { ...ride, amount: '33.34', installment_info: '1/3', client_id: 'geladeira' },
    { ...ride, amount: '33.33', installment_info: '2/3', client_id: 'geladeira' },
  ]
  assert.equal(cardPurchaseKey(installments[0]), cardPurchaseKey(installments[1]))
  // Sem client_id (caminho antigo): a chave antiga, que nao olha o valor.
  assert.equal(
    cardPurchaseKey({ ...ride, installment_info: '1/2', amount: '5.01' }),
    cardPurchaseKey({ ...ride, installment_info: '2/2', amount: '5.00' }),
  )
  assert.notEqual(cardPurchaseKey(ride), cardPurchaseKey({ ...ride, kind: 'REFUND' }))
})

test('blockedRecurringMessage: a recorrencia numa conta arquivada', () => {
  assert.equal(blockedRecurringMessage([]), '')
  assert.match(blockedRecurringMessage([{ description: 'Aluguel', account_name: 'Velha' }]), /"Aluguel" \(Velha\).*arquivada/)
  assert.match(blockedRecurringMessage([
    { description: 'Aluguel', account_name: 'Velha' },
    { description: '', account_name: 'Outra' },
  ]), /^2 recorrências/)
})

test('investment is the origin of the row, never a category (039)', () => {
  const typed = { type: 'EXPENSE', amount: 100, category: 'Investimento' }
  assert.ok(!isInvestmentOutflow(typed))
  assert.ok(isInvestmentOutflow({ type: 'EXPENSE', amount: 100, source_type: 'INVESTMENT_TRANSACTION', category: 'Aporte' }))
  assert.ok(isInvestmentInflow({ type: 'INCOME', amount: 10, source_type: 'INVESTMENT_PROCEED', category: 'Provento' }))
  const [ida] = bankingTransactions(
    [{ id: 'ida', type: 'TRANSFER', account_id: 'banco', transfer_account_id: 'corretora', amount: 300 }],
    accounts,
  )
  assert.equal(ida.category, 'Aporte')
})

test('an invoice payment is never an expense (by origin or by the typed category)', () => {
  assert.ok(isInvoicePayment({ type: 'EXPENSE', source_type: 'CC_INVOICE_PAYMENT' }))
  assert.ok(isInvoicePayment({ type: 'EXPENSE', source_type: 'CC_AUTOPAY' }))
  assert.ok(isInvoicePayment({ type: 'EXPENSE', category: 'Pagamento Fatura Nubank' }))
  // Em qualquer caixa (dono 2026-11-13), e so o prefixo.
  assert.ok(isInvoicePayment({ type: 'EXPENSE', category: 'pagamento fatura' }))
  assert.ok(isInvoicePayment({ type: 'EXPENSE', category: 'PAGAMENTO FATURA BLACK' }))
  assert.ok(isInvoicePayment({ type: 'INCOME', category: 'Pagamento Fatura devolvida' }))
  assert.ok(!isInvoicePayment({ type: 'EXPENSE', category: 'Taxa pagamento fatura' }))
  assert.ok(!isInvoicePayment({ type: 'EXPENSE', category: 'Mercado' }))
})

test('a despesa da conta global fica fora dos totais em reais; a transferencia fica', () => {
  const accounts = [{ id: 'bb' }, { id: 'wise', currency: 'USD' }]
  const rows = [
    { id: 'a', type: 'EXPENSE', account_id: 'bb' },
    { id: 'b', type: 'EXPENSE', account_id: 'wise' },
    { id: 'c', type: 'TRANSFER', account_id: 'bb', transfer_account_id: 'wise' },
  ]
  assert.deepEqual(withoutForeignEntries(rows, accounts).map((row) => row.id), ['a', 'c'])
})
