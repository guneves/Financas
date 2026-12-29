import test from 'node:test'
import assert from 'node:assert/strict'
import { debitRow, invoiceCovered, invoiceHint, invoiceToPay, mergeCardGroups, nextInvoicesToPay } from './cardGroups.js'

const purchase = (id, date, extra = {}) => ({ id, date, description: `Compra ${id}`, category: 'Mercado', category_id: 'c1', amount: 10, ...extra })

test('a card with invoices gets its debit purchases in the same group', () => {
  const groups = mergeCardGroups(
    [{ cardId: 'btg', cardName: 'BTG', invoices: [{}], total: 50 }],
    [{ card_id: 'btg', card_name: 'BTG', credit_enabled: true, purchases: [purchase('a', '2026-10-15'), purchase('b', '2026-10-02')] }],
  )
  assert.equal(groups.length, 1)
  assert.deepEqual(groups[0].debit.rows.map((row) => row.id), ['a', 'b'])
  assert.equal(groups[0].withoutInvoices, undefined)
})

test('a debit-only card with purchases comes after the credit cards', () => {
  const groups = mergeCardGroups(
    [{ cardId: 'nu', cardName: 'Nubank', invoices: [{}], total: 50 }],
    [
      { card_id: 'flash', card_name: 'Flash', credit_enabled: false, purchases: [purchase('f', '2026-10-10')] },
      { card_id: 'empty', card_name: 'Vazio', credit_enabled: false, purchases: [] },
    ],
  )
  assert.deepEqual(groups.map((group) => [group.cardId, Boolean(group.withoutInvoices)]), [['nu', false], ['flash', true]])
  assert.equal(groups[0].debit, null)
  assert.deepEqual(groups[1].invoices, [])
})

test('a debit row reads the server fields', () => {
  const row = debitRow(purchase('x', '2026-10-03', { attachment_count: 2, description: '' }))
  assert.equal(row.purchaseKey, 'debit:x')
  assert.equal(row.purchase_date, '2026-10-03')
  assert.equal(row.description, 'Mercado')
  assert.equal(row.attachmentCount, 2)
})

test('no data is no groups', () => {
  assert.deepEqual(mergeCardGroups([], undefined), [])
  assert.deepEqual(mergeCardGroups(undefined, []), [])
})

// Pares nativos: CardRulesTest.kt (aCoveredInvoiceAsksForNothing e os seguintes).
const invoice = (extra = {}) => ({ total: 100, closed: true, pastDue: false, closingDate: '2026-11-03', dueDate: '2026-11-10', autopay: false, ...extra })

test('a covered invoice asks for nothing', () => {
  for (const paymentTotal of [0, -20]) {
    assert.equal(invoiceHint(invoice({ paymentTotal, autopay: true })), 'Coberta pelo crédito do estorno')
    assert.equal(invoiceHint(invoice({ paymentTotal, closed: false })), 'Coberta pelo crédito do estorno')
    assert.equal(invoiceToPay(100, paymentTotal), 0)
    assert.equal(invoiceCovered(100, paymentTotal), true)
  }
  assert.equal(invoiceHint(invoice({ total: -5, paymentTotal: -5 })), 'O crédito do estorno abate a próxima fatura')
})

test('the highlighted amount is what is left to pay, in the row and in the sum', () => {
  assert.equal(invoiceToPay(100, 60), 60)
  assert.equal(invoiceToPay(100, undefined), 100)
  assert.equal(invoiceToPay(-5, -30), -5)
  assert.equal(invoiceCovered(100, undefined), false)
  assert.equal(nextInvoicesToPay([{ total: 100, payment_total: 60 }, { total: 40, payment_total: -10 }, { total: 7.5, payment_total: 7.5 }, { total: -5, payment_total: -5 }]), 62.5)
  assert.equal(nextInvoicesToPay([{ total: 0.1, payment_total: 0.1 }, { total: 0.2, payment_total: 0.2 }]), 0.3)
  assert.equal(nextInvoicesToPay([]), 0)
})

test('the debit is promised only when it will happen, and never for a past day', () => {
  const bank = 'Pague pelo app do banco — o Open Finance registra o pagamento.'
  assert.equal(invoiceHint(invoice()), bank)
  assert.equal(invoiceHint(invoice({ autopay: true, paymentTotal: 100 })), 'Débito automático em 10/11/2026')
  assert.equal(invoiceHint(invoice({ autopay: true, pastDue: true })), 'Débito automático sem saldo')
  assert.equal(invoiceHint(invoice({ pastDue: true })), bank)
  assert.equal(invoiceHint(invoice({ closed: false, autopay: true })), 'Fecha em 03/11/2026')
})
