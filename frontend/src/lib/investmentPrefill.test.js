import { test } from 'node:test'
import assert from 'node:assert/strict'
import { OP_KEY_METADATA, buyQuote, launchFormFromPrefill, opKeyMetadata, requestedSaleAsset } from './investmentPrefill.js'

test('an equity buy that waits opens the buy form with its cash in the Corretora', () => {
  const form = launchFormFromPrefill({
    kind: 'operation', asset_class: 'STOCKS', treasury: false, ticker_or_name: 'PETR4', quantity: 10,
    average_price: 30, cash_account_id: 'corretora',
    metadata: { purchase_date: '2026-10-20', other_costs: 2.5, [OP_KEY_METADATA]: 'pluggy-inv:1' },
  })
  assert.equal(form.mode, 'BUY')
  assert.equal(form.assetType, 'STOCKS')
  assert.deepEqual([form.ticker, form.quantity, form.price, form.otherCosts, form.date], ['PETR4', '10', '30', '2.5', '2026-10-20'])
  assert.deepEqual(form.cash, { enabled: true, accountId: 'corretora', missing: false, fresh: false })
  assert.equal(form.opKey, 'pluggy-inv:1')
})

test('a sale opens the sell form at the sale price', () => {
  const form = launchFormFromPrefill({
    kind: 'operation', asset_class: 'STOCKS', ticker_or_name: 'BOVA11', quantity: -5, average_price: 130,
    cash_account_id: 'corretora', metadata: { sale_date: '2026-10-22', sale_price: 131, other_costs: 0 },
  })
  assert.deepEqual([form.mode, form.quantity, form.price, form.date, form.otherCosts], ['SELL', '5', '131', '2026-10-22', ''])
})

test('a fixed income buy keeps what Pluggy knew and never takes the Corretora', () => {
  const form = launchFormFromPrefill({
    kind: 'operation', asset_class: 'FIXED_INCOME', treasury: false, ticker_or_name: 'CDB BANCO X', quantity: 1,
    average_price: 1500, cash_account_id: null,
    metadata: { fixed_income_type: 'LCI', purchase_date: '2026-10-20', other_costs: 0, [OP_KEY_METADATA]: 'k' },
  })
  assert.deepEqual([form.assetType, form.quantity, form.price], ['FIXED_INCOME', '1', '1500'])
  assert.equal(form.fixedIncome.fixed_income_type, 'LCI')
  assert.equal(form.fixedIncome.rate, '')
  assert.equal(form.cash.enabled, false)
})

test('a Tesouro buy opens as Tesouro with its titles', () => {
  const form = launchFormFromPrefill({
    kind: 'operation', asset_class: 'FIXED_INCOME', treasury: true, ticker_or_name: 'Tesouro IPCA+ 2045',
    quantity: 1, average_price: 850, cash_account_id: null,
    metadata: { fixed_income_type: 'TESOURO', treasury_units: 0.85, purchase_date: '2026-10-20' },
  })
  assert.equal(form.assetType, 'TESOURO')
  assert.equal(form.treasuryUnits, '0.85')
})

test('um segundo CDB de mesmo nome nao leva a cotacao do primeiro', () => {
  const first = { name: 'CDB BANCO X', current_price: 12000 }
  assert.equal(buyQuote(first, { fixedIncome: true, price: 1000 }), 1000)
  assert.equal(buyQuote({ ticker: 'PETR4', current_price: 38.5 }, { fixedIncome: false, price: 30 }), 38.5)
  assert.equal(buyQuote(undefined, { fixedIncome: false, price: 30 }), 30)
})

test('only operations open the form', () => {
  assert.equal(launchFormFromPrefill(null), null)
  assert.equal(launchFormFromPrefill({ kind: 'proceed' }), null)
  assert.deepEqual(opKeyMetadata(''), {})
  assert.deepEqual(opKeyMetadata('k'), { [OP_KEY_METADATA]: 'k' })
})

test('a venda acha o ativo pedido: pelo id da linha ou pelo ticker do prefill', () => {
  const assets = [{ id: 1, ticker: 'PETR4' }, { id: 2, ticker: null, name: 'Bitcoin' }]
  assert.equal(requestedSaleAsset(assets, { prefill: null, initialAssetId: '1' }), assets[0])
  assert.equal(requestedSaleAsset(assets, { prefill: null, initialAssetId: '' }), undefined)
  assert.equal(requestedSaleAsset([], { prefill: null, initialAssetId: '1' }), undefined)
  const operation = (quantity, ticker) => ({ kind: 'operation', asset_class: 'STOCKS', ticker_or_name: ticker, quantity, average_price: 10, metadata: {} })
  assert.equal(requestedSaleAsset(assets, { prefill: operation(-5, 'petr4 '), initialAssetId: '2' }), assets[0])
  assert.equal(requestedSaleAsset(assets, { prefill: operation(-5, 'BITCOIN'), initialAssetId: '' }), assets[1])
  assert.equal(requestedSaleAsset(assets, { prefill: operation(5, 'PETR4'), initialAssetId: '1' }), null)
})
