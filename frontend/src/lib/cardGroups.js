// Os cartoes da tela Cartoes: as faturas em aberto (credito) e as compras no
// debito (049) de cada cartao, juntas. Puro: testado em cardGroups.test.js.
import { formatDateBR } from './format.js'
import { isShared } from './sharing.js'

export const INVOICE_COVERED = 'Coberta pelo crédito do estorno'

// O que falta pagar de uma fatura, o valor em destaque nela: o total menos o
// credito que veio das anteriores (`payment_total`, do servidor), nunca menos que
// zero. Uma em credito mostra o credito. Sem payment_total (copia velha), o total.
// Pares nativos destas quatro: CardRules.toPay, covered, nextInvoicesToPay e
// invoiceHint (CardRulesTest.kt).
export function invoiceToPay(total, paymentTotal) {
  if (paymentTotal === undefined || paymentTotal === null || total <= 0 || paymentTotal >= total) return total
  return Math.max(paymentTotal, 0)
}

// O credito de um estorno cobre a fatura inteira: nada a pagar nem a debitar.
export function invoiceCovered(total, paymentTotal) {
  return total >= 0 && paymentTotal !== undefined && paymentTotal !== null && paymentTotal <= 0
}

// O total das proximas faturas do Inicio: a soma do que cada linha mostra.
export function nextInvoicesToPay(invoices) {
  const cents = (value) => Math.round(Number(value || 0) * 100)
  return (invoices || []).reduce((sum, item) => sum + cents(invoiceToPay(item.total, item.payment_total)), 0) / 100
}

// Uma linha sob a fatura (cardGroupOf de Cartoes.jsx). O app nao paga fatura
// (dono, 2026-12-03): paga-se pelo app do banco e o Open Finance (ou o debito
// automatico) a baixa aqui. `autopay`: o debito ainda vai pagar esta fatura.
export function invoiceHint(invoice) {
  if (invoice.total < 0) return 'O crédito do estorno abate a próxima fatura'
  if (invoiceCovered(invoice.total, invoice.paymentTotal)) return INVOICE_COVERED
  if (!invoice.closed) return invoice.closingDate ? `Fecha em ${formatDateBR(invoice.closingDate)}` : null
  if (invoice.autopay && invoice.dueDate) {
    // Venceu e nao saiu: faltou saldo na conta do debito.
    return invoice.pastDue ? 'Débito automático sem saldo' : `Débito automático em ${formatDateBR(invoice.dueDate)}`
  }
  return 'Pague pelo app do banco — o Open Finance registra o pagamento.'
}

// Uma compra no debito de GET /api/cc-invoices (`debit_cards`): uma despesa da
// conta do cartao, sem fatura.
export function debitRow(purchase) {
  return {
    purchaseKey: `debit:${purchase.id}`,
    id: purchase.id,
    description: purchase.description || purchase.category || 'Compra no débito',
    category: purchase.category || 'Outros',
    category_id: purchase.category_id || null,
    purchase_date: purchase.date,
    amount: purchase.amount,
    attachmentCount: Number(purchase.attachment_count || 0),
    // "Dividida com Ana · sua parte": o texto sai na tela (shareSummary), pelo
    // formatador do modo privado.
    shareSource: isShared(purchase) ? purchase : null,
  }
}

// `creditGroups`: os cartoes com fatura em aberto (cardGroupOf de Cartoes.jsx),
// na ordem do servidor. `debitCards`: `debit_cards` do servidor. Cada grupo
// ganha `debit` ({...cartao, rows}) quando o cartao tem a funcao debito; um
// cartao sem fatura em aberto entra so se tem compra no debito, depois dos
// outros (`withoutInvoices`).
export function mergeCardGroups(creditGroups, debitCards) {
  const withRows = (card) => (card ? { ...card, rows: (card.purchases || []).map(debitRow) } : null)
  const debitById = new Map((debitCards || []).map((card) => [card.card_id, card]))
  const merged = (creditGroups || []).map((group) => ({ ...group, debit: withRows(debitById.get(group.cardId)) }))
  const seen = new Set(merged.map((group) => group.cardId))
  for (const card of debitCards || []) {
    if (seen.has(card.card_id) || (card.purchases || []).length === 0) continue
    merged.push({ cardId: card.card_id, cardName: card.card_name, invoices: [], total: 0, debit: withRows(card), withoutInvoices: true })
  }
  return merged
}
