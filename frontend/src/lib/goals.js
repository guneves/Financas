// Port: mudou um, muda o outro, com um teste de cada lado. Copia nativa em
// frontend/android/app/src/main/java/br/financas/app/rules/Goals.kt (GoalsTest.kt).
//
// Metas: os textos da previsao e o selo de cada cartao. Puro, testado em
// goals.test.js. Todo valor (atual, falta, previsao, aporte necessario) vem do
// servidor (services/goals.py); aqui so o texto.

import { moneyInputValue, parseMoneyInput } from './monthlyPlan.js'

// 'AAAA-MM' -> 'out/2028': cabe no quadro mesmo no celular.
export function shortMonthYear(key) {
  const [year, month] = String(key).split('-').map(Number)
  const name = new Date(year, month - 1, 1).toLocaleDateString('pt-BR', { month: 'short' }).replace('.', '')
  return `${name}/${year}`
}

function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many}`
}

// O quadro "Previsão": o mes em que chega no ritmo atual.
export function forecastText(goal) {
  if (goal.reached) return 'Alcançada'
  if (goal.kind === 'MONTHLY_INCOME') return '—'
  if (!goal.estimated_month) return 'Sem previsão'
  return shortMonthYear(goal.estimated_month)
}

// A linha embaixo da previsao: "em 2 anos e 3 meses".
export function forecastHint(goal) {
  if (goal.reached || goal.kind === 'MONTHLY_INCOME') return ''
  if (!goal.estimated_month) return 'Informe um aporte mensal'
  const years = Math.floor(goal.estimated_months / 12)
  const months = goal.estimated_months % 12
  const parts = [years ? plural(years, 'ano', 'anos') : '', months ? plural(months, 'mês', 'meses') : ''].filter(Boolean)
  return parts.length ? `em ${parts.join(' e ')}` : ''
}

// O selo do cartao: alcancada vence o prazo; sem data (on_track null), nenhum.
export function goalBadge(goal) {
  if (goal.reached) return { label: 'Alcançada', tone: 'success' }
  if (goal.on_track === false) return { label: 'Fora do prazo', tone: 'warning' }
  if (goal.on_track === true) return { label: 'No prazo', tone: 'neutral' }
  return null
}

// O formulario da meta gravada; os valores em reais, com virgula (moneyInputValue).
export function formFromGoal(goal) {
  return {
    name: goal.name,
    kind: goal.kind,
    asset_class: goal.asset_class || 'STOCKS',
    target_amount: moneyInputValue(goal.target_amount),
    monthly_contribution: goal.monthly_contribution ? moneyInputValue(goal.monthly_contribution) : '',
    annual_return_percent: goal.annual_return_percent !== null ? String(goal.annual_return_percent) : '',
    target_date: goal.target_date || '',
  }
}

// O que vai no POST/PATCH. Valor e aporte sao reais: "100.000" e cem mil
// (parseMoneyInput). Um valor ilegivel ou uma meta sem valor e erro.
export function payloadFromForm(form) {
  const targetAmount = parseMoneyInput(form.target_amount)
  if (!(targetAmount > 0)) throw new Error('Informe um valor válido para a meta.')
  const contribution = parseMoneyInput(form.monthly_contribution)
  if (Number.isNaN(contribution)) throw new Error('Informe um aporte mensal válido.')
  const rate = form.annual_return_percent
  return {
    name: form.name,
    kind: form.kind,
    asset_class: form.kind === 'ASSET_CLASS' ? form.asset_class : null,
    target_amount: targetAmount,
    monthly_contribution: contribution ?? 0,
    annual_return_percent: rate === '' ? null : Number(String(rate).replace(',', '.')),
    target_date: form.target_date || null,
  }
}
