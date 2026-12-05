// O fluxo de caixa do Inicio a partir de GET /api/home (`flow`, um item por
// mes, somado no servidor): os pontos do grafico e os numeros acima dele.
// Funcoes puras, testadas com `node --test` (homeFlow.test.js).
// Port: android/.../rules/HomeFlow.kt (HomeFlowTest.kt, os mesmos casos):
// mudou um, muda o outro.
import { shortMonthLabel } from './format.js'

// Um mes de /api/home como o grafico o desenha: as saidas abaixo do zero (a
// posicao diz "saida" sem depender da cor), o investimento e outras pessoas
// liquidos. Em centavos, sem -0 num mes vazio.
//
// O investimento do grafico e a carteira (aportes - resgates) MAIS a Reserva
// (guardado - resgatado; dono, 2026-12-05): o `net` do servidor
// (services/home.py, monthly_flow) desconta as duas, e as barras precisam somar
// o mesmo que a linha do resultado. O "Resumo do mes" segue com a Reserva a parte.
const cents = (value) => Math.round((Number(value) || 0) * 100)
const negated = (value) => (value ? -value / 100 : 0)

export function flowPoint(month) {
  const portfolio = cents(month.invested) - cents(month.redeemed)
  const reserve = cents(month.reserved) - cents(month.unreserved)
  return {
    key: month.month,
    label: shortMonthLabel(month.month),
    income: month.income,
    expense: negated(cents(month.expense)),
    investment: negated(portfolio + reserve),
    invested: month.invested,
    redeemed: month.redeemed,
    // Um servidor antigo nao manda a Reserva: 0.
    reserved: Number(month.reserved) || 0,
    unreserved: Number(month.unreserved) || 0,
    others: (cents(month.others_received) - cents(month.others_paid)) / 100,
    othersPaid: month.others_paid,
    othersReceived: month.others_received,
    net: month.net,
    balance: month.balance,
  }
}

// O detalhe do "Investido" de um mes, na ordem em que aparece: as partes
// brutas que nao sao zero ({ key, value }, value sempre positivo). Vazio
// quando a unica parte ja e o proprio "Investido" (so aportes, por exemplo);
// com a Reserva no mes o detalhe aparece sempre, para ela nao sumir na soma.
const INVESTMENT_PARTS = [
  { key: 'invested', reserve: false },
  { key: 'redeemed', reserve: false },
  { key: 'reserved', reserve: true },
  { key: 'unreserved', reserve: true },
]

export function investmentBreakdown(point) {
  const parts = INVESTMENT_PARTS
    .map(({ key, reserve }) => ({ key, reserve, value: Math.abs(cents(point?.[key])) / 100 }))
    .filter((part) => part.value !== 0)
  if (parts.length < 2 && !parts.some((part) => part.reserve)) return []
  return parts.map(({ key, value }) => ({ key, value }))
}

// As medias contam so os meses com algum movimento (receita, despesa,
// investimento ou outras pessoas): um mes antes de comecar a usar o app
// puxaria a media para baixo.
export function flowSummary(points) {
  const hasInvestment = (item) => (
    cents(item.invested) !== 0 || cents(item.redeemed) !== 0
    || cents(item.reserved) !== 0 || cents(item.unreserved) !== 0
  )
  const hasOthers = (item) => item.othersPaid !== 0 || item.othersReceived !== 0
  const active = points.filter((item) => item.income !== 0 || item.expense !== 0 || hasInvestment(item) || hasOthers(item))
  const income = points.reduce((acc, item) => acc + item.income, 0)
  const expense = points.reduce((acc, item) => acc - item.expense, 0)
  const investment = points.reduce((acc, item) => acc - item.investment, 0)
  const months = Math.max(active.length, 1)
  return {
    avgIncome: income / months,
    avgExpense: expense / months,
    avgInvestment: investment / months,
    // O que foi investido conta como poupado: so a despesa reduz a taxa. O
    // resgate ja ficou fora da receita.
    savingsRate: income > 0 ? ((income - expense) / income) * 100 : null,
    hasData: active.length > 0,
    // So existe investimento aqui se algum aporte ou resgate (da carteira ou
    // da Reserva) passou pelo extrato; sem isso a media e a serie do grafico
    // nem aparecem.
    hasInvestment: points.some(hasInvestment),
    // Algo pago por (ou recebido de) outra pessoa nos 12 meses: so entao a
    // serie aparece.
    hasOthers: points.some(hasOthers),
  }
}

// "Taxa de poupança": uma casa no maximo, "—" sem receita.
export function savingsRateText(rate) {
  return rate === null ? '—' : `${rate.toLocaleString('pt-BR', { maximumFractionDigits: 1 })}%`
}
