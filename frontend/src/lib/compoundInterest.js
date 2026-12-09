// Porte: mudou um, muda o outro, com um teste de cada lado. Par nativo:
// android/.../rules/CompoundInterest.kt (CompoundInterestTest.kt), os mesmos casos de compoundInterest.test.js.
// Calculadora de juros compostos (Investimentos › Calculadora). Funcoes puras,
// sem navegador nem React: testadas com node --test (compoundInterest.test.js).
//
// Regime de juros compostos com aportes mensais (serie uniforme):
//   VF = VP·(1+i)^n + PMT·((1+i)^n − 1)/i        aporte no fim do mes (postecipado)
//   VF = VP·(1+i)^n + PMT·((1+i)^n − 1)/i·(1+i)  aporte no inicio do mes (antecipado)
// A taxa anual vira mensal pela taxa equivalente, (1+ia) = (1+im)^12 — a mesma
// conversao de services/goals.py (monthly_rate) —, nunca pela proporcional ia/12.
// A inflacao entra pela relacao de Fisher: (1+real) = (1+nominal)/(1+inflacao).
// Reajuste anual do aporte: o aporte mensal sobe g% a cada 12 meses — no ano k
// (1, 2, ...) cada aporte e PMT·(1+g)^(k−1). Com g = 0 vale a serie uniforme acima.

import { parseMoneyInput } from './monthlyPlan.js'

export const MAX_MONTHS = 1200 // 100 anos
export const MAX_RATE_PERCENT = 1000

export const DEFAULT_FORM = {
  initial: '1000',
  monthly: '500',
  rate: '10',
  rateUnit: 'year', // 'year' | 'month'
  period: '10',
  periodUnit: 'year', // 'year' | 'month'
  timing: 'end', // 'end' | 'start'
  inflation: '',
  monthlyGrowth: '', // reajuste anual do aporte, em %; vazio e 0
}

// '1.234,56' do teclado brasileiro ou '1234.56' do input number. Vazio e null.
export function parseNumber(value) {
  if (value === null || value === undefined) return null
  const text = String(value).trim()
  if (!text) return null
  const normalized = text.includes(',') ? text.replace(/\./g, '').replace(',', '.') : text
  const number = Number(normalized)
  return Number.isFinite(number) ? number : null
}

// Um valor em reais (Valor inicial, Aporte mensal): parseMoneyInput, como todo
// valor digitado no app — "10.000" e dez mil, nao 10 (parseNumber le o ponto
// sem virgula como decimal, certo para taxa e periodo). Um "-" na frente vale
// (readForm recusa o negativo); vazio ou ilegivel e null.
export function parseAmount(value) {
  const text = String(value ?? '').trim()
  const negative = text.startsWith('-')
  const amount = parseMoneyInput(negative ? text.slice(1) : text)
  if (amount === null || !Number.isFinite(amount)) return null
  return negative ? -amount : amount
}

export function monthlyFromAnnual(annualPercent) {
  return ((1 + annualPercent / 100) ** (1 / 12) - 1) * 100
}

export function annualFromMonthly(monthlyPercent) {
  return ((1 + monthlyPercent / 100) ** 12 - 1) * 100
}

// Taxa real anual (Fisher), em %.
export function realAnnualRate(annualPercent, inflationPercent) {
  return ((1 + annualPercent / 100) / (1 + inflationPercent / 100) - 1) * 100
}

// O formulario em numeros, ou { error } com o texto para a tela.
export function readForm(form) {
  const initial = parseAmount(form.initial) ?? 0
  const monthly = parseAmount(form.monthly) ?? 0
  const rate = parseNumber(form.rate) ?? 0
  const period = parseNumber(form.period)
  const inflation = parseNumber(form.inflation)
  const growth = parseNumber(form.monthlyGrowth) ?? 0

  if (initial < 0 || monthly < 0) return { error: 'Valor inicial e aporte não podem ser negativos.' }
  if (rate <= -100) return { error: 'A taxa precisa ser maior que −100%.' }
  if (rate > MAX_RATE_PERCENT) return { error: `A taxa pode ir até ${MAX_RATE_PERCENT}%.` }
  if (inflation !== null && (inflation <= -100 || inflation > MAX_RATE_PERCENT)) {
    return { error: 'Inflação fora do intervalo aceito.' }
  }
  if (growth <= -100) return { error: 'O reajuste do aporte precisa ser maior que −100%.' }
  if (growth > MAX_RATE_PERCENT) return { error: `O reajuste do aporte pode ir até ${MAX_RATE_PERCENT}%.` }
  if (period === null || period <= 0) return { error: 'Informe o período.' }
  const months = form.periodUnit === 'month' ? period : period * 12
  if (!Number.isInteger(months)) {
    return { error: form.periodUnit === 'month' ? 'O período em meses precisa ser inteiro.' : 'Esse período não fecha em meses inteiros: informe em meses.' }
  }
  if (months > MAX_MONTHS) return { error: 'O período pode ir até 100 anos.' }

  const monthlyRatePercent = form.rateUnit === 'month' ? rate : monthlyFromAnnual(rate)
  const annualRatePercent = form.rateUnit === 'month' ? annualFromMonthly(rate) : rate
  return {
    initial,
    monthly,
    months,
    monthlyRatePercent,
    annualRatePercent,
    timing: form.timing === 'start' ? 'start' : 'end',
    inflationPercent: inflation,
    monthlyGrowthPercent: growth,
  }
}

// O aporte do mes (1, 2, ...): o mensal reajustado uma vez a cada 12 meses.
export function contributionInMonth(monthly, month, monthlyGrowthPercent = 0) {
  if (!monthlyGrowthPercent) return monthly
  return monthly * (1 + monthlyGrowthPercent / 100) ** Math.floor((month - 1) / 12)
}

// Mes a mes. Cada linha: saldo, total aportado e juros acumulados no fim do mes
// (e em reais de hoje, quando ha inflacao), e o aporte feito no mes (contribution).
// A linha 0 e o valor inicial.
export function compoundSchedule({ initial, monthly, months, monthlyRatePercent, timing = 'end', inflationPercent = null, monthlyGrowthPercent = 0 }) {
  const rate = monthlyRatePercent / 100
  const deflator = inflationPercent === null || inflationPercent === undefined
    ? null
    : (1 + inflationPercent / 100) ** (1 / 12)
  const rows = [{ month: 0, balance: initial, invested: initial, interest: 0, interestInMonth: 0, contribution: 0, real: deflator ? initial : null }]
  let balance = initial
  let invested = initial
  for (let month = 1; month <= months; month += 1) {
    const contribution = contributionInMonth(monthly, month, monthlyGrowthPercent)
    if (timing === 'start') { balance += contribution; invested += contribution }
    const interestInMonth = balance * rate
    balance += interestInMonth
    if (timing !== 'start') { balance += contribution; invested += contribution }
    rows.push({
      month,
      balance,
      invested,
      interest: balance - invested,
      interestInMonth,
      contribution,
      real: deflator ? balance / deflator ** month : null,
    })
  }
  return rows
}

// Forma fechada do valor futuro (aporte constante, sem reajuste), para conferir a serie.
export function futureValue({ initial, monthly, months, monthlyRatePercent, timing = 'end' }) {
  const rate = monthlyRatePercent / 100
  const growth = (1 + rate) ** months
  const annuity = rate === 0 ? months : (growth - 1) / rate
  return initial * growth + monthly * annuity * (timing === 'start' ? 1 + rate : 1)
}

// Um resumo por ano (o ultimo pode ser parcial): saldo no fim, aportes e juros do ano,
// e o aporte mensal daquele ano (contribution).
export function yearlyRows(schedule) {
  const years = []
  const last = schedule.length - 1
  for (let end = 12; end - 12 < last; end += 12) {
    const to = schedule[Math.min(end, last)]
    const from = schedule[end - 12]
    years.push({
      year: end / 12,
      months: to.month - from.month,
      balance: to.balance,
      invested: to.invested,
      interest: to.interest,
      investedInYear: to.invested - from.invested,
      interestInYear: to.interest - from.interest,
      contribution: to.contribution,
      real: to.real,
    })
  }
  return years
}

// Tudo o que a tela mostra, a partir do formulario.
export function calculate(form) {
  const input = readForm(form)
  if (input.error) return input
  const schedule = compoundSchedule(input)
  const final = schedule[schedule.length - 1]
  return {
    input,
    schedule,
    years: yearlyRows(schedule),
    final: final.balance,
    invested: final.invested,
    interest: final.interest,
    real: final.real,
    // O aporte mensal do ultimo mes, ja com os reajustes.
    lastContribution: final.contribution,
    // Quanto o saldo final renderia no mes seguinte, a mesma taxa.
    monthlyIncomeAtEnd: final.balance * (input.monthlyRatePercent / 100),
    realAnnualRatePercent: input.inflationPercent === null ? null : realAnnualRate(input.annualRatePercent, input.inflationPercent),
  }
}

// "Ano 3" ou "Mês 7" para o eixo e a tabela.
export function periodLabel(month) {
  if (month === 0) return 'Hoje'
  return month % 12 === 0 ? `Ano ${month / 12}` : `Mês ${month}`
}

// "1 ano", "10 anos", "7 meses", "2 anos e 6 meses".
export function durationText(months) {
  const years = Math.floor(months / 12)
  const rest = months % 12
  const parts = []
  if (years) parts.push(`${years} ${years === 1 ? 'ano' : 'anos'}`)
  if (rest) parts.push(`${rest} ${rest === 1 ? 'mês' : 'meses'}`)
  return parts.join(' e ')
}
