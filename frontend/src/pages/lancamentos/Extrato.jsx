import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { Check, CreditCard, Download, Landmark, Paperclip, Pencil, Plus, Receipt, Search, SlidersHorizontal, Trash2, TrendingUp, Undo2, X } from 'lucide-react'
import { ccExpensesApi, investmentsApi, transactionsApi } from '../../lib/dataApi'
import { useDataVersion, useNewEntry } from '../../lib/newEntry'
import {
  AlertMessage,
  Badge,
  Button,
  EmptyState,
  ListSkeleton,
  Field,
  IconButton,
  Menu,
  PageHeader,
  Panel,
  PanelHeader,
  SegmentedControl,
  cx,
  useArrivals,
} from '../../components/ui'
import { formatCurrency, formatSignedCurrency } from '../../lib/format'
import { usePrivateFormatter } from '../../lib/privacy'
import { parseMoneyInput } from '../../lib/monthlyPlan'
import { INVESTMENT_SOURCE_TYPES, isInvestmentInflow, isInvestmentOutflow } from '../../lib/transactions'
import { shareFormError, shareFormFrom, shareSummary } from '../../lib/sharing'
import { becomesTransfer, changedFields, transactionEditForm, transactionEditPayload, transferEditError } from '../../lib/transactionEdit'
import ShareFields from '../../components/ShareFields'
import { categoryLabel, getNow } from './helpers'
import AttachmentsSheet from '../../components/AttachmentsSheet'
import ProjectionHeader from './ProjectionHeader'
import useLancamentos from './useLancamentos'
import { confirmAction } from '../../lib/confirm'
import { toast } from '../../lib/toast'
import { toastDeleted } from '../../lib/undoToast'
import ExportSheet from '../../components/ExportSheet'
import { dropStatementRow, keepPreviousData, queryErrorMessage, updateStatementRow, useInfiniteQuery, useQuery } from '../../lib/queries'
import { mergeTransactionPages, nextPageCursor, STATEMENT_PAGE_LIMIT, statementQuery } from '../../lib/transactionPages'
import useDebouncedValue from '../../lib/useDebouncedValue'
import { newClientId } from '../../lib/outboxRules'
import ExtratoInvestimentos from './ExtratoInvestimentos'
import { cardAmountSign, isCardRow, mergeStatement, oldestDate, statementKey } from '../../lib/review'
import WaitingItems from './WaitingItems'
import { useReviewQueue } from '../../lib/reviewQueue'
import CardPurchaseEditSheet from './CardPurchaseEditSheet'
import { countText } from '../../lib/plural'

const EMPTY_FILTERS = { q: '', from: '', to: '', type: '', account_id: '', category_id: '', min_amount: '', max_amount: '' }

// Os filtros moram na URL (?q=...&from=...): recarregar a pagina ou voltar
// para ela mantem a busca. So as chaves de EMPTY_FILTERS sao lidas.
function filtersFromParams(params) {
  return Object.fromEntries(Object.keys(EMPTY_FILTERS).map((key) => [key, params.get(key) || '']))
}

function paramsFromFilters(filters, previous) {
  const next = new URLSearchParams(previous)
  Object.keys(EMPTY_FILTERS).forEach((key) => {
    const value = String(filters[key] ?? '')
    if (value.trim() !== '') next.set(key, value)
    else next.delete(key)
  })
  return next
}

// Os filtros como ficam na URL (um campo so com espacos nao entra).
const filtersKey = (filters) => paramsFromFilters(filters).toString()

function hasActiveFilters(filters) {
  return Object.values(filters).some((value) => String(value).trim() !== '')
}

// Filtros escondidos atras do botao "Filtros" (tudo menos a busca).
function countHiddenFilters(filters) {
  return Object.entries(filters).filter(([key, value]) => key !== 'q' && String(value).trim() !== '').length
}

// So o que nao e receita nem despesa comum ganha etiqueta: o sinal e a cor
// do valor ja dizem entrada ou saida, e um "Despesa" vermelho em quase toda
// linha era alarme sem motivo.
function TypeBadge({ transaction }) {
  // A compra no cartao (045) mora na linha do tempo, mas nao mexe em conta:
  // a etiqueta a separa do resto. Parcelada, diz em quantas.
  if (isCardRow(transaction)) {
    const parts = Number(transaction.installments) > 1 ? ` · ${transaction.installments}x` : ''
    return (
      <Badge>
        <CreditCard className="mr-1 h-3 w-3" aria-hidden="true" />
        {transaction.type === 'REFUND' ? 'Estorno' : 'Cartão'}{parts}
      </Badge>
    )
  }
  if (transaction.type === 'TRANSFER') return <Badge>Transferência</Badge>
  // Aporte sai da conta, mas nao e despesa; o resgate volta, mas nao e receita.
  if (isInvestmentOutflow(transaction)) return <Badge>Investimento</Badge>
  if (isInvestmentInflow(transaction)) return <Badge>Resgate</Badge>
  return null
}

function amountClass(transaction) {
  if (isCardRow(transaction)) return cardAmountSign(transaction) > 0 ? 'text-emerald-700' : 'text-zinc-950'
  if (transaction.type === 'TRANSFER') return 'text-zinc-500'
  return transaction.type === 'INCOME' ? 'text-emerald-700' : 'text-zinc-950'
}

// `signed`: o formatador do modo privado (usePrivateFormatter).
function amountText(transaction, signed = formatSignedCurrency) {
  if (isCardRow(transaction)) return signed(transaction.amount, cardAmountSign(transaction))
  const sign = transaction.type === 'TRANSFER' ? 0 : transaction.type === 'INCOME' ? 1 : -1
  return signed(transaction.amount, sign)
}

// Extrato agrupado por dia (a lista ja vem do mais novo para o mais antigo).
// O total do dia e o que entrou menos o que saiu na lista mostrada;
// transferencia nao entra, como no consolidado. No extrato filtrado o total
// vem do servidor (`dayTotals`), sobre o dia inteiro. Um dia so de compras no
// cartao (045) nao tem total: elas nao mexem em conta.
function groupByDay(transactions, dayTotals = null) {
  const groups = []
  transactions.forEach((transaction) => {
    const date = transaction.date || ''
    let group = groups[groups.length - 1]
    if (!group || group.date !== date) {
      group = { date, items: [], total: 0, hasTotal: false }
      groups.push(group)
    }
    group.items.push(transaction)
    if (!isCardRow(transaction)) group.hasTotal = true
    if (transaction.type === 'INCOME') group.total += Number(transaction.amount || 0)
    else if (transaction.type === 'EXPENSE') group.total -= Number(transaction.amount || 0)
  })
  if (dayTotals) {
    groups.forEach((group) => {
      if (dayTotals[group.date] !== undefined) group.total = Number(dayTotals[group.date])
    })
  }
  return groups
}

// "Hoje", "Ontem" ou "ter., 22 de set." — o ano so quando nao e o atual.
function dayLabel(date) {
  if (!date) return 'Sem data'
  const [year, month, day] = date.split('-').map(Number)
  const value = new Date(year, month - 1, day)
  const today = getNow()
  const startOfToday = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  const diff = Math.round((startOfToday - value) / 86400000)
  if (diff === 0) return 'Hoje'
  if (diff === 1) return 'Ontem'
  return value.toLocaleDateString('pt-BR', {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    ...(year !== today.getFullYear() ? { year: 'numeric' } : {}),
  })
}

// Duas despesas iguais de verdade: so um selo neutro, sem acao.
// Nem ganho, nem perda, nem aviso: nunca verde, vermelho, ambar ou azul.
function TwinMark({ transaction }) {
  if (!transaction.twin) return null
  return <Badge>2× igual</Badge>
}

// Lancamentos criados por outra tela (carteira, fatura) so se editam la.
// Um pendente (lib/outbox.js) ainda nao existe no servidor: corrige-se ou
// descarta-se em "Pendentes", nao aqui.
function isEditableHere(transaction) {
  if (transaction.pending || isCardRow(transaction)) return false
  return !['INVESTMENT_TRANSACTION', 'INVESTMENT_PROCEED', 'CC_INVOICE_PAYMENT', 'CC_AUTOPAY'].includes(transaction.source_type)
}

// O pagamento de uma fatura nao se edita aqui, mas se desfaz (037).
const isInvoicePayment = (transaction) => !transaction.pending
  && ['CC_INVOICE_PAYMENT', 'CC_AUTOPAY'].includes(transaction.source_type)

// O aporte/resgate de uma operacao nao se edita aqui, mas se exclui junto com
// ela: o DELETE da operacao apaga o lancamento vinculado.
const isInvestmentCash = (transaction) => !transaction.pending
  && transaction.source_type === 'INVESTMENT_TRANSACTION' && Boolean(transaction.source_id)

const hasDerivedMenu = (transaction) => isInvoicePayment(transaction) || isInvestmentCash(transaction)

// "De quem é?" (lib/sharing.js) so vale para despesa e receita comuns:
// transferencia e investimento nao se dividem com outra pessoa.
const canShare = (transaction) => transaction.type !== 'TRANSFER'
  && !INVESTMENT_SOURCE_TYPES.includes(transaction.source_type)

// "Dividida com Ana · sua parte R$ 40,00", embaixo da descricao.
function ShareMark({ transaction }) {
  const money = usePrivateFormatter(formatCurrency)
  const text = shareSummary(transaction, money)
  if (!text) return null
  return <span className="block truncate text-xs font-medium text-zinc-500" title={text}>{text}</span>
}

// Clipe ao lado da descricao quando ha comprovante; so informa, nao e botao.
function AttachmentMark({ transaction }) {
  const count = Number(transaction.attachment_count || 0)
  if (!count) return null
  const label = count === 1 ? '1 comprovante' : `${count} comprovantes`
  return (
    <span className="inline-flex shrink-0 items-center gap-0.5 text-xs text-zinc-500" title={label}>
      <Paperclip className="h-3.5 w-3.5" aria-hidden="true" />
      {count > 1 ? count : null}
      <span className="sr-only">{label}</span>
    </span>
  )
}

function originLabel(transaction) {
  if (isCardRow(transaction)) return transaction.card_name || 'Cartão'
  if (transaction.pending) return transaction.pending_status === 'needs_attention' ? 'Recusado pelo servidor' : 'Pendente de envio'
  if (transaction.source_type === 'INVESTMENT_TRANSACTION') return 'Pela carteira'
  if (transaction.source_type === 'INVESTMENT_PROCEED') return 'Provento'
  if (transaction.source_type === 'CC_AUTOPAY') return 'Débito automático'
  return 'Pela fatura'
}

// Linhas por vez: 800+ lancamentos de uma vez davam uma pagina de 54 mil px.
const PAGE_SIZE = 100

// A coluna Conta so existe a partir de xl. Um <col> com `hidden` nao sai da
// tabela (table-fixed), e o colSpan do dia criava uma coluna fantasma entre
// md e xl: cabecalho curto e total do dia fora da coluna Valor.
const XL_QUERY = '(min-width: 1280px)'

function subscribeXl(onChange) {
  const media = window.matchMedia(XL_QUERY)
  media.addEventListener('change', onChange)
  return () => media.removeEventListener('change', onChange)
}

function useIsXl() {
  return useSyncExternalStore(subscribeXl, () => window.matchMedia(XL_QUERY).matches, () => true)
}

// Qual extrato mostrar: o das contas (lancamentos bancarios) ou o dos
// investimentos (operacoes e proventos). Mora na URL (?ver=investimentos) e a
// ultima escolha fica no aparelho, para abrir onde o dono parou.
const VIEW_KEY = 'financas.extrato.view'
const VIEW_ITEMS = [
  { value: 'contas', label: 'Contas', icon: Landmark },
  { value: 'investimentos', label: 'Investimentos', icon: TrendingUp },
]

function readStoredView() {
  try {
    return window.localStorage.getItem(VIEW_KEY) === 'investimentos' ? 'investimentos' : 'contas'
  } catch {
    return 'contas'
  }
}

export default function Extrato() {
  const [searchParams, setSearchParams] = useSearchParams()
  const fromUrl = searchParams.get('ver')
  const view = fromUrl === 'investimentos' || fromUrl === 'contas' ? fromUrl : readStoredView()

  const chooseView = (next) => {
    try {
      window.localStorage.setItem(VIEW_KEY, next)
    } catch {
      // sem armazenamento: vale so a URL
    }
    // Trocar de extrato limpa os filtros do outro.
    setSearchParams(next === 'contas' ? {} : { ver: next }, { replace: true })
  }

  const viewSwitch = <SegmentedControl items={VIEW_ITEMS} value={view} onChange={chooseView} />
  return view === 'investimentos'
    ? <ExtratoInvestimentos viewSwitch={viewSwitch} />
    : <ExtratoContas viewSwitch={viewSwitch} />
}

function ExtratoContas({ viewSwitch }) {
  const showAccount = useIsXl()
  const { openNewEntry } = useNewEntry()
  const {
    loading,
    dataError,
    setDataError,
    loadFailed,
    retry,
    fetchData,
    transactions,
    balance,
    balanceEstimated,
    projectedBalanceGlobal,
    projectedBalanceNextMonth,
    accounts,
    categories,
    categoryOptionsFor,
    accountName,
  } = useLancamentos()

  // Gravar sozinho (045): a confirmacao e automatica (dono 2026-11-22: sem
  // "É meu" nem "É repasse"); so o que nao gravou sozinho espera (WaitingItems).
  const review = useReviewQueue()
  const signedMoney = usePrivateFormatter(formatSignedCurrency)

  const [saving, setSaving] = useState(false)
  const [exportOpen, setExportOpen] = useState(false)
  const [editingId, setEditingId] = useState('')
  const [attachmentsFor, setAttachmentsFor] = useState(null)
  // Compra no cartao com categoria/descricao em edicao (as parcelas juntas).
  const [cardEditFor, setCardEditFor] = useState(null)
  const editCardPurchase = (transaction) => setCardEditFor({
    kind: 'card',
    id: transaction.id,
    description: transaction.description,
    category: transaction.category,
    category_id: transaction.category_id,
    amount: transaction.amount,
    refund: transaction.type === 'REFUND',
    installmentTotal: transaction.installments,
    cardName: transaction.card_name,
  })
  const [editForm, setEditForm] = useState({ amount: '', date: '', category_id: '', description: '', type: 'EXPENSE', account_id: '', transfer_account_id: '', share: shareFormFrom(null) })

  // Filtros do extrato: aplicados no backend (GET /api/transactions?...).
  // Sem filtro, o extrato usa a lista completa ja carregada por useLancamentos.
  // replace: digitar na busca nao empilha uma entrada de historico por letra.
  const [searchParams, setSearchParams] = useSearchParams()
  // Os campos leem daqui, e a URL segue 250 ms depois da ultima tecla: o roteador
  // a troca numa transicao, e um campo ligado direto nela perdia letras.
  const location = useLocation()
  const [filters, setFiltersState] = useState(() => filtersFromParams(searchParams))
  const latest = useRef(filters)
  const setFilters = (next) => {
    latest.current = next
    setFiltersState(next)
  }
  const debouncedFilters = useDebouncedValue(filters, 250)
  const urlKey = useRef(filtersKey(filters))
  const ownWrites = useRef([])
  useEffect(() => {
    // Uma mudanca mais nova ja vem (voltar logo depois de avancar): gravar esta
    // poria o filtro de uma entrada do historico na outra.
    if (debouncedFilters !== latest.current) return
    const key = filtersKey(debouncedFilters)
    if (key === urlKey.current) return
    urlKey.current = key
    const id = newClientId()
    ownWrites.current.push(id)
    setSearchParams((previous) => paramsFromFilters(debouncedFilters, previous), { replace: true, state: { filterWrite: id } })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedFilters])
  // A URL mudou por fora (um link para o Extrato com ele aberto, voltar): vale a
  // dela. A gravada aqui leva o id no `state` e nao conta: chega atrasada, e o
  // campo ja pode ter mais letras.
  useEffect(() => {
    const own = ownWrites.current.indexOf(location.state?.filterWrite)
    if (own >= 0) {
      ownWrites.current.splice(0, own + 1)
      return
    }
    const fromUrl = filtersFromParams(searchParams)
    const key = filtersKey(fromUrl)
    if (key !== urlKey.current) {
      urlKey.current = key
      ownWrites.current = []
      setFilters(fromUrl)
    }
  }, [searchParams])
  const filtersActive = hasActiveFilters(filters)
  const hiddenFilterCount = countHiddenFilters(filters)
  // Chegando com filtros da URL, o painel ja abre mostrando-os.
  const [showFilters, setShowFilters] = useState(() => hiddenFilterCount > 0)

  const updateFilter = (key, value) => setFilters({ ...latest.current, [key]: value })

  // Extrato filtrado: uma query por combinacao de filtros, 250 ms depois da
  // ultima tecla. A chave comeca com 'lancamentos', entao gravar algo tambem a
  // invalida (lib/queries.js).
  // Vem em paginas de 200 (keyset, lib/transactionPages.js), com os totais do
  // filtro inteiro; "Carregar mais" pede a seguinte.
  const filteredQuery = useInfiniteQuery({
    queryKey: ['lancamentos', 'filtrado-paginas', debouncedFilters],
    queryFn: ({ pageParam }) => transactionsApi.list({ ...statementQuery(debouncedFilters), limit: STATEMENT_PAGE_LIMIT, cursor: pageParam }),
    initialPageParam: '',
    getNextPageParam: nextPageCursor,
    enabled: filtersActive && hasActiveFilters(debouncedFilters),
    placeholderData: keepPreviousData,
  })
  const filtering = filtersActive
    && ((filteredQuery.isFetching && !filteredQuery.isFetchingNextPage) || debouncedFilters !== filters)
  const filterError = filtersActive ? queryErrorMessage(filteredQuery, 'Não foi possível aplicar os filtros.') : ''
  const filteredPages = filtersActive && filteredQuery.data ? mergeTransactionPages(filteredQuery.data.pages) : null

  // As compras no cartao (045), com os mesmos filtros: entram na linha do
  // tempo entre os lancamentos. Paginado, so ate o dia mais antigo carregado.
  const cardFilters = filtersActive ? debouncedFilters : EMPTY_FILTERS
  const cardQuery = useQuery({
    queryKey: ['lancamentos', 'cartoes-extrato', cardFilters],
    queryFn: () => ccExpensesApi.statement(statementQuery(cardFilters)),
    placeholderData: keepPreviousData,
  })
  const accountRows = filteredPages?.items ?? transactions
  const statementTransactions = useMemo(() => mergeStatement(
    accountRows,
    cardQuery.data,
    { until: filteredPages?.hasMore ? oldestDate(accountRows) : '' },
  ), [accountRows, cardQuery.data, filteredPages?.hasMore])
  const cardCount = statementTransactions.length - accountRows.length
  // Sem cascata nas linhas: um extrato se le de cima para baixo, e filtrar e
  // digitar. So o que acabou de ser gravado pisca, para ser achado.
  const arrived = useArrivals(statementTransactions, useDataVersion(), statementKey)

  // Sem filtro, "Mostrar mais" sobre a lista ja carregada: volta a 100 linhas
  // a cada filtro novo. Com filtro, as paginas do servidor.
  const [visibleCount, setVisibleCount] = useState(PAGE_SIZE)
  useEffect(() => setVisibleCount(PAGE_SIZE), [filters])
  const visibleTransactions = filteredPages ? statementTransactions : statementTransactions.slice(0, visibleCount)
  const dayTotals = filteredPages?.dayTotals
  const visibleDays = useMemo(() => groupByDay(visibleTransactions, dayTotals), [visibleTransactions, dayTotals])
  const statementCount = filteredPages ? filteredPages.count + cardCount : statementTransactions.length
  const hiddenCount = statementCount - visibleTransactions.length

  // Exporta exatamente o que a tela mostra: o backend refaz a mesma consulta
  // com os filtros da URL. Sem filtro, sai o extrato inteiro.
  const handleExport = (options) => transactionsApi.exportFile({ ...statementQuery(filters), ...options })

  // Investimento e liquido: aportes menos resgates. O resgate nao soma na
  // receita, como o aporte nao soma na despesa.
  const filteredTotals = filteredPages?.totals
  const statementTotals = useMemo(() => {
    if (filteredTotals) return filteredTotals
    return statementTransactions.reduce((acc, item) => {
      const amount = Number(item.amount || 0)
      if (isInvestmentInflow(item)) acc.investment -= amount
      else if (item.type === 'INCOME') acc.income += amount
      else if (isInvestmentOutflow(item)) acc.investment += amount
      else if (item.type === 'EXPENSE' && item.source_type !== 'MONTH_SUMMARY') acc.expense += amount
      return acc
    }, { income: 0, expense: 0, investment: 0 })
  }, [filteredTotals, statementTransactions])

  // A linha como estava ao abrir a edicao: o que mudou se mede contra ela, e nao
  // contra a que uma releitura trouxe nesse meio.
  const editingRow = useRef(null)
  const startEditing = (transaction) => {
    editingRow.current = transaction
    setEditingId(transaction.id)
    setEditForm(transactionEditForm(transaction))
  }

  const cancelEditing = () => {
    setEditingId('')
  }

  const handleEditSubmit = async (transaction) => {
    const amount = parseMoneyInput(editForm.amount)
    if (!Number.isFinite(amount) || amount <= 0) {
      setDataError('Informe um valor valido.')
      return
    }
    const sharing = canShare(transaction) && !becomesTransfer(transaction, editForm)
    const editError = transferEditError(transaction, editForm) || (sharing ? shareFormError(editForm.share, amount) : '')
    if (editError) {
      setDataError(editError)
      return
    }

    setSaving(true)
    setDataError('')
    try {
      const payload = changedFields(editingRow.current, transactionEditPayload(editingRow.current, editForm, amount, { sharing }))
      if (Object.keys(payload).length) updateStatementRow(await transactionsApi.update(transaction.id, payload))
      // So a edicao desta linha fecha: com a resposta lenta, outra pode ter sido aberta.
      setEditingId((current) => (current === transaction.id ? '' : current))
    } catch (error) {
      setDataError(error.message || 'Não foi possível atualizar o lançamento.')
    } finally {
      setSaving(false)
    }
  }

  const handleDeleteTransaction = async (id) => {
    if (!(await confirmAction({ title: 'Excluir este lançamento?', message: 'O saldo da conta é recalculado.', confirmLabel: 'Excluir' }))) return
    // A linha sai na hora; recusado, a leitura de novo a traz de volta.
    dropStatementRow(id)
    setEditingId('')
    try {
      const response = await transactionsApi.remove(id)
      toastDeleted(response, 'Lançamento excluído.', { restoredMessage: 'Lançamento de volta.', onError: setDataError })
    } catch (error) {
      fetchData()
      setDataError(error.message || 'Não foi possível excluir a transação.')
    }
  }

  // O lancamento sai, o valor volta ao saldo e os itens da fatura reabrem em
  // Lancamentos > Cartoes; o debito automatico nao a paga de novo sozinho.
  const handleUndoInvoicePayment = async (transaction) => {
    if (!(await confirmAction({
      title: `Desfazer "${transaction.description || transaction.category}"?`,
      message: 'O pagamento sai do extrato, o valor volta para o saldo da conta e a fatura fica em aberto de novo em Cartões. O débito automático não a paga outra vez: pague pelo app do banco — o Open Finance registra o pagamento.',
      confirmLabel: 'Desfazer pagamento',
    }))) return
    try {
      await ccExpensesApi.undoPayment(transaction.id)
      await fetchData()
      toast('Pagamento desfeito. A fatura está em aberto em Cartões.')
    } catch (error) {
      setDataError(error.message || 'Não foi possível desfazer o pagamento.')
    }
  }

  const handleDeleteInvestmentCash = async (transaction) => {
    if (!(await confirmAction({
      title: `Excluir "${transaction.description || transaction.category}"?`,
      message: 'A operação sai da carteira e este lançamento sai do extrato; o saldo da conta é recalculado.',
      confirmLabel: 'Excluir operação',
    }))) return
    try {
      await investmentsApi.remove(transaction.source_id)
      await fetchData()
      toast('Operação excluída.')
    } catch (error) {
      setDataError(error.message || 'Não foi possível excluir a operação.')
    }
  }

  const derivedRowMenu = (transaction) => {
    if (isInvoicePayment(transaction)) {
      return (
        <Menu
          label={`Ações de ${transaction.description || transaction.category}`}
          items={[
            { label: 'Desfazer pagamento', icon: Undo2, tone: 'danger', onSelect: () => handleUndoInvoicePayment(transaction) },
          ]}
        />
      )
    }
    if (isInvestmentCash(transaction)) {
      return (
        <Menu
          label={`Ações de ${transaction.description || transaction.category}`}
          items={[
            { label: 'Excluir operação', icon: Trash2, tone: 'danger', onSelect: () => handleDeleteInvestmentCash(transaction) },
          ]}
        />
      )
    }
    return null
  }

  const setEditField = (key) => (event) => setEditForm({ ...editForm, [key]: event.target.value })

  const accountLabel = (transaction) => (
    transaction.type === 'TRANSFER'
      ? `${accountName(transaction.account_id)} → ${accountName(transaction.transfer_account_id)}`
      : accountName(transaction.account_id)
  )

  const accountSelect = (key, currentId, label) => (
    <select value={editForm[key]} onChange={setEditField(key)} aria-label={label} className="app-select">
      {/* A conta que o lancamento ja tem, quando ela foi arquivada: fica como esta. */}
      {currentId && !accounts.some((account) => account.id === currentId) ? (
        <option value={currentId}>{accountName(currentId)} (arquivada)</option>
      ) : null}
      {accounts.map((account) => (
        <option key={account.id} value={account.id}>{account.name}</option>
      ))}
    </select>
  )

  // A outra conta de uma despesa/receita que vira transferencia: as de reais,
  // menos a da propria linha (a conta global pede o valor em dolar, na tela dela).
  const otherAccountSelect = (transaction) => (
    <select value={editForm.transfer_account_id} onChange={setEditField('transfer_account_id')} aria-label={transaction.type === 'INCOME' ? 'Veio de qual conta' : 'Foi para qual conta'} className="app-select">
      <option value="">{transaction.type === 'INCOME' ? 'Veio de qual conta?' : 'Foi para qual conta?'}</option>
      {accounts.filter((account) => account.id !== transaction.account_id && (account.currency || 'BRL') === 'BRL').map((account) => (
        <option key={account.id} value={account.id}>{account.name}</option>
      ))}
    </select>
  )

  // Campos de edicao reaproveitados pela tabela (inline) e pela lista do celular (empilhados).
  const editControls = (transaction) => {
    const isTransfer = transaction.type === 'TRANSFER'
    const converting = becomesTransfer(transaction, editForm)
    return {
      date: <input type="date" value={editForm.date} onChange={setEditField('date')} className="app-input" />,
      account: accountSelect('account_id', transaction.account_id, isTransfer ? 'Conta de origem' : 'Conta'),
      // Numa transferencia, o lugar da categoria e o da conta de destino.
      category: isTransfer ? (
        accountSelect('transfer_account_id', transaction.transfer_account_id, 'Conta de destino')
      ) : converting ? (
        otherAccountSelect(transaction)
      ) : (
        <select value={editForm.category_id} onChange={setEditField('category_id')} className="app-select">
          {/* A categoria que o lancamento ja tem, quando ela nao esta na lista
              (arquivada, de outro tipo ou texto livre): fica como esta. */}
          {!categoryOptionsFor(editForm.type).some((category) => category.id === (transaction.category_id || '')) ? (
            <option value={transaction.category_id || ''}>{transaction.category || 'Sem categoria'}</option>
          ) : null}
          {categoryOptionsFor(editForm.type).map((category) => (
            <option key={category.id} value={category.id}>{category.label}</option>
          ))}
        </select>
      ),
      description: <input type="text" value={editForm.description} onChange={setEditField('description')} className="app-input" />,
      type: isTransfer ? (
        <Badge>Transferência</Badge>
      ) : (
        <select value={editForm.type} onChange={setEditField('type')} className="app-select">
          <option value="EXPENSE">Despesa</option>
          <option value="INCOME">Receita</option>
          <option value="TRANSFER">Transferência entre contas</option>
        </select>
      ),
      amount: <input type="text" inputMode="decimal" autoComplete="off" value={editForm.amount} onChange={setEditField('amount')} className="app-input" />,
      share: canShare(transaction) && !converting ? (
        <ShareFields form={editForm.share} type={editForm.type} onChange={(share) => setEditForm({ ...editForm, share })} />
      ) : null,
      actions: (
        <>
          <IconButton label="Salvar alterações" icon={Check} disabled={saving} onClick={() => handleEditSubmit(transaction)} />
          <IconButton label="Cancelar edição" icon={X} onClick={cancelEditing} />
        </>
      ),
    }
  }

  // Comprovante vale para qualquer linha — inclusive as geradas por outra
  // tela (nota de corretagem, recibo da fatura): anexar nao mexe no lancamento.
  const attachmentsButton = (transaction) => (
    transaction.pending ? null : <IconButton label="Comprovantes" icon={Paperclip} size="sm" onClick={() => setAttachmentsFor(transaction)} />
  )

  // Lancamento gerado por outra tela: sem editar aqui, so diz de onde veio.
  const rowActions = (transaction) => (
    isCardRow(transaction) ? (
      // A compra no cartao (045): categoria e descricao aqui (a paga nao esta
      // mais em Cartoes); parcelas, divisao e estorno ficam em Cartoes.
      <div className="flex min-w-0 items-center justify-end gap-1.5">
        <IconButton label="Editar categoria" icon={Pencil} size="sm" onClick={() => editCardPurchase(transaction)} />
        <Link to="/lancamentos/cartoes" className="self-center text-xs font-semibold text-zinc-500 underline-offset-2 hover:underline">
          Ver em Cartões
        </Link>
      </div>
    ) : !isEditableHere(transaction) ? (
      <>
        <span className="min-w-0 truncate self-center text-xs text-zinc-500" title={originLabel(transaction)}>{originLabel(transaction)}</span>
        {attachmentsButton(transaction)}
        {derivedRowMenu(transaction)}
      </>
    ) : (
      <div className="flex min-w-0 justify-end gap-1.5 transition-opacity duration-150 lg:opacity-0 lg:group-hover:opacity-100 lg:group-focus-within:opacity-100">
        {attachmentsButton(transaction)}
        <Menu
          label={`Ações de ${transaction.description || transaction.category || 'lançamento'}`}
          items={[
            { label: 'Editar lançamento', icon: Pencil, onSelect: () => startEditing(transaction) },
            { label: 'Excluir lançamento', icon: Trash2, tone: 'danger', onSelect: () => handleDeleteTransaction(transaction.id) },
          ]}
        />
      </div>
    )
  )

  return (
    <div className="space-y-6">
      <PageHeader
        title="Extrato"
        description="Entradas, saídas, transferências e compras no cartão, numa linha do tempo só."
        actions={(
          <>
            <Button
              type="button"
              variant="secondary"
              icon={Download}
              disabled={statementTransactions.length === 0}
              onClick={() => setExportOpen(true)}
            >
              Exportar
            </Button>
          </>
        )}
      />

      {viewSwitch}

      <AlertMessage tone="warning" message={dataError} onDismiss={() => setDataError('')} onRetry={loadFailed ? retry : undefined} />
      {review.waiting ? <WaitingItems /> : null}

      <ProjectionHeader
        balance={balance}
        estimated={balanceEstimated}
        projectedBalanceNextMonth={projectedBalanceNextMonth}
        projectedBalanceGlobal={projectedBalanceGlobal}
      />

      <Panel className="overflow-clip">
        <PanelHeader
          title="Extrato da conta"
          description={filtersActive ? 'Movimentações que atendem aos filtros.' : 'Últimas movimentações registradas.'}
          actions={
            <div className="flex flex-wrap items-center gap-2">
              {filtersActive ? (
                <>
                  <Badge tone="success">{signedMoney(statementTotals.income, 1)}</Badge>
                  <Badge>{signedMoney(statementTotals.expense, -1)}</Badge>
                  {Math.abs(statementTotals.investment) >= 0.005 ? (
                    <Badge>
                      {statementTotals.investment > 0 ? 'Investido' : 'Resgatado'} {signedMoney(statementTotals.investment, 0)}
                    </Badge>
                  ) : null}
                </>
              ) : null}
              <Badge>{filtering ? 'Filtrando…' : countText(statementCount, 'registro', 'registros')}</Badge>
            </div>
          }
        />

        <div className="space-y-3 border-b border-zinc-100 px-5 py-4">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <div className="relative min-w-0 flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-zinc-400" />
              <input
                type="search"
                aria-label="Buscar no extrato"
                placeholder="Buscar por descrição ou categoria"
                value={filters.q}
                onChange={(event) => updateFilter('q', event.target.value)}
                className="app-input h-11 pl-9"
              />
            </div>
            <div className="flex gap-2">
              <Button
                type="button"
                variant={showFilters ? 'subtle' : 'secondary'}
                size="lg"
                icon={SlidersHorizontal}
                onClick={() => setShowFilters((open) => !open)}
                aria-expanded={showFilters}
                className="flex-1 sm:flex-none"
              >
                Filtros
                {hiddenFilterCount > 0 ? (
                  <span className="inline-flex h-5 min-w-[1.25rem] items-center justify-center rounded-full bg-emerald-600 px-1.5 text-xs font-bold text-white">
                    {hiddenFilterCount}
                  </span>
                ) : null}
              </Button>
              {filtersActive ? (
                <Button type="button" variant="secondary" size="lg" icon={X} onClick={() => setFilters(EMPTY_FILTERS)} className="flex-1 sm:flex-none">
                  Limpar filtros
                </Button>
              ) : null}
            </div>
          </div>

          {showFilters ? (
            <div className="grid animate-slide-down grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Field label="De">
                <input type="date" value={filters.from} onChange={(event) => updateFilter('from', event.target.value)} className="app-input" />
              </Field>
              <Field label="Até">
                <input type="date" value={filters.to} onChange={(event) => updateFilter('to', event.target.value)} className="app-input" />
              </Field>
              <Field label="Tipo">
                <select value={filters.type} onChange={(event) => updateFilter('type', event.target.value)} className="app-select">
                  <option value="">Todos</option>
                  <option value="INCOME">Entradas</option>
                  <option value="EXPENSE">Saídas</option>
                  <option value="TRANSFER">Transferências</option>
                </select>
              </Field>
              <Field label="Conta">
                <select value={filters.account_id} onChange={(event) => updateFilter('account_id', event.target.value)} className="app-select">
                  <option value="">Todas</option>
                  {accounts.map((account) => (
                    <option key={account.id} value={account.id}>{account.name}</option>
                  ))}
                </select>
              </Field>
              <Field label="Categoria">
                <select value={filters.category_id} onChange={(event) => updateFilter('category_id', event.target.value)} className="app-select">
                  <option value="">Todas</option>
                  {categories.map((category) => (
                    <option key={category.id} value={category.id}>{categoryLabel(category)}</option>
                  ))}
                </select>
              </Field>
              <div className="grid grid-cols-2 gap-2">
                <Field label="Valor mín.">
                  <input type="text" inputMode="decimal" autoComplete="off" value={filters.min_amount} onChange={(event) => updateFilter('min_amount', event.target.value)} className="app-input" />
                </Field>
                <Field label="Valor máx.">
                  <input type="text" inputMode="decimal" autoComplete="off" value={filters.max_amount} onChange={(event) => updateFilter('max_amount', event.target.value)} className="app-input" />
                </Field>
              </div>
            </div>
          ) : null}

          {filterError ? <p className="text-sm text-rose-600">{filterError}</p> : null}
        </div>

        {loading || (filtersActive && !filteredPages && filtering) ? (
          <ListSkeleton rows={8} />
        ) : statementTransactions.length > 0 ? (
          <>
            {/* >= md: tabela com edicao inline. Largura fixa por coluna e texto
                cortado com reticencias: a linha fica em uma altura so, e sem
                overflow-x o cabecalho gruda no topo da pagina. */}
            <div className="hidden md:block">
              <table className="app-table table-fixed">
                <colgroup>
                  {showAccount ? <col className="w-[18%]" /> : null}
                  <col className="w-[18%]" />
                  <col />
                  <col className="w-40" />
                  <col className="w-44 lg:w-36" />
                </colgroup>
                <thead>
                  <tr>
                    {showAccount ? <th>Conta</th> : null}
                    <th>Categoria</th>
                    <th>Descrição</th>
                    <th className="text-right">Valor</th>
                    <th className="text-right"><span className="sr-only">Ações</span></th>
                  </tr>
                </thead>
                {visibleDays.map((group) => (
                  <tbody key={group.date}>
                    <tr className="hover:bg-transparent">
                      <th colSpan={showAccount ? 5 : 4} scope="colgroup" className="bg-zinc-50/70 !py-2">
                        <div className="flex items-baseline justify-between gap-4">
                          <span className="text-sm font-bold text-zinc-700 first-letter:uppercase">{dayLabel(group.date)}</span>
                          <span className="flex items-baseline">
                            <span className="whitespace-nowrap text-sm font-semibold text-zinc-500 tabular">{group.hasTotal ? signedMoney(group.total) : ''}</span>
                            {/* Largura da coluna de acoes: o total cai embaixo da coluna Valor. */}
                            <span className="w-44 shrink-0 lg:w-36" aria-hidden="true" />
                          </span>
                        </div>
                      </th>
                    </tr>
                    {group.items.map((transaction) => {
                      if (editingId === transaction.id) {
                        const controls = editControls(transaction)
                        return [
                          <tr key={transaction.id} className="bg-zinc-50">
                            {showAccount ? <td>{controls.account}</td> : null}
                            <td className="space-y-2">{controls.category}{controls.type}</td>
                            <td className="space-y-2">{controls.date}{controls.description}</td>
                            <td>{controls.amount}</td>
                            <td className="text-right">
                              <div className="flex justify-end gap-2">{controls.actions}</div>
                            </td>
                          </tr>,
                          controls.share ? (
                            <tr key={`${transaction.id}-share`} className="bg-zinc-50 hover:bg-zinc-50">
                              <td colSpan={showAccount ? 5 : 4} className="!pt-0">{controls.share}</td>
                            </tr>
                          ) : null,
                        ]
                      }

                      const account = isCardRow(transaction) ? (transaction.card_name || 'Cartão') : accountLabel(transaction)
                      const rowKey = statementKey(transaction)
                      return (
                        <tr key={rowKey} className={cx('group', arrived.has(rowKey) && 'animate-flash-emerald')}>
                          {showAccount ? <td className="truncate text-zinc-600" title={account}>{account}</td> : null}
                          <td className="truncate font-medium text-zinc-800" title={transaction.category}>{transaction.category}</td>
                          <td>
                            <div className="flex min-w-0 items-center gap-2">
                              <span className="truncate text-zinc-700" title={transaction.description}>{transaction.description}</span>
                              <span className="shrink-0"><TypeBadge transaction={transaction} /></span>
                              <span className="shrink-0"><TwinMark transaction={transaction} /></span>
                              <AttachmentMark transaction={transaction} />
                            </div>
                            <ShareMark transaction={transaction} />
                          </td>
                          <td className={cx('num font-semibold', amountClass(transaction))}>{amountText(transaction, signedMoney)}</td>
                          <td className="py-1.5 text-right">
                            <div className="flex min-w-0 justify-end gap-1.5">{rowActions(transaction)}</div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                ))}
              </table>
            </div>

            {/* < md: lista de cartoes; editar abre os mesmos campos empilhados */}
            <div className="md:hidden">
              {visibleDays.map((group) => (
                <section key={group.date} aria-label={dayLabel(group.date)}>
                  <h3 className="flex items-baseline justify-between gap-3 bg-zinc-50/70 px-4 py-2 text-sm">
                    <span className="font-bold text-zinc-700 first-letter:uppercase">{dayLabel(group.date)}</span>
                    <span className="whitespace-nowrap font-semibold text-zinc-500 tabular">{group.hasTotal ? signedMoney(group.total) : ''}</span>
                  </h3>
                  <ul className="divide-y divide-zinc-100">
              {group.items.map((transaction) => {
                if (editingId === transaction.id) {
                  const controls = editControls(transaction)
                  return (
                    <li key={transaction.id} className="space-y-3 bg-zinc-50 px-4 py-4">
                      <div className="grid grid-cols-2 gap-3">
                        <Field label="Data">{controls.date}</Field>
                        <Field label="Valor">{controls.amount}</Field>
                      </div>
                      <Field label="Descrição">{controls.description}</Field>
                      <Field label={transaction.type === 'TRANSFER' ? 'Para' : becomesTransfer(transaction, editForm) ? 'Outra conta' : 'Categoria'}>{controls.category}</Field>
                      <div className="grid grid-cols-2 gap-3">
                        <Field label="Tipo">{controls.type}</Field>
                        <Field label={transaction.type === 'TRANSFER' ? 'De' : 'Conta'}>{controls.account}</Field>
                      </div>
                      {controls.share}
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex gap-2">
                          <Button type="button" variant="danger" size="lg" icon={Trash2} onClick={() => handleDeleteTransaction(transaction.id)}>
                            Excluir
                          </Button>
                          <IconButton label="Comprovantes" icon={Paperclip} onClick={() => setAttachmentsFor(transaction)} />
                        </div>
                        <div className="flex gap-2">{controls.actions}</div>
                      </div>
                    </li>
                  )
                }

                const editable = isEditableHere(transaction)
                const content = (
                  <>
                    <div className="min-w-0 flex-1">
                      <p className="truncate font-medium text-zinc-900">{transaction.description || transaction.category}</p>
                      <p className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs text-zinc-500">
                        <span className="truncate">
                          {transaction.type === 'TRANSFER' ? accountLabel(transaction) : transaction.category}
                          {editable ? '' : ` · ${originLabel(transaction)}`}
                        </span>
                        <TwinMark transaction={transaction} />
                        <AttachmentMark transaction={transaction} />
                      </p>
                      {transaction.share_mode ? <p className="flex min-w-0"><ShareMark transaction={transaction} /></p> : null}
                    </div>
                    <div className="flex shrink-0 flex-col items-end gap-0.5">
                      <p className={cx('whitespace-nowrap font-semibold', amountClass(transaction))}>{amountText(transaction, signedMoney)}</p>
                      <TypeBadge transaction={transaction} />
                    </div>
                  </>
                )
                const rowKey = statementKey(transaction)
                return (
                  <li key={rowKey} className={cx(arrived.has(rowKey) && 'animate-flash-emerald')}>
                    {isCardRow(transaction) ? (
                      // A compra no cartao: o toque edita categoria e descricao.
                      <button
                        type="button"
                        onClick={() => editCardPurchase(transaction)}
                        aria-label={`Editar ${transaction.description || transaction.category}`}
                        className="flex min-h-[56px] w-full items-center gap-3 px-4 py-2.5 text-left transition-colors active:bg-zinc-50"
                      >
                        {content}
                      </button>
                    ) : editable ? (
                      <button
                        type="button"
                        onClick={() => startEditing(transaction)}
                        aria-label={`Editar ${transaction.description || transaction.category}`}
                        className="flex min-h-[56px] w-full items-center gap-3 px-4 py-2.5 text-left transition-colors active:bg-zinc-50"
                      >
                        {content}
                      </button>
                    ) : (
                      // Gerado por outra tela: nao edita aqui, mas o toque abre
                      // os comprovantes; o de fatura e o da carteira tem o "⋯".
                      <div className="flex items-center">
                        <button
                          type="button"
                          onClick={() => setAttachmentsFor(transaction)}
                          aria-label={`Comprovantes de ${transaction.description || transaction.category}`}
                          className="flex min-h-[56px] min-w-0 flex-1 items-center gap-3 px-4 py-2.5 text-left transition-colors active:bg-zinc-50"
                        >
                          {content}
                        </button>
                        {hasDerivedMenu(transaction) ? <div className="shrink-0 pr-2">{derivedRowMenu(transaction)}</div> : null}
                      </div>
                    )}
                  </li>
                )
              })}
                  </ul>
                </section>
              ))}
            </div>

            {hiddenCount > 0 ? (
              <div className="flex flex-col items-center gap-2 border-t border-zinc-100 px-5 py-4 sm:flex-row sm:justify-between">
                <p className="text-sm text-zinc-500">
                  Mostrando {visibleTransactions.length} de {statementCount}
                </p>
                {filteredPages ? (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={!filteredPages.hasMore || filteredQuery.isFetchingNextPage}
                    onClick={() => filteredQuery.fetchNextPage()}
                  >
                    {filteredQuery.isFetchingNextPage ? 'Carregando…' : 'Carregar mais'}
                  </Button>
                ) : (
                  <Button type="button" variant="secondary" onClick={() => setVisibleCount((count) => count + PAGE_SIZE)}>
                    Mostrar mais {Math.min(PAGE_SIZE, hiddenCount)}
                  </Button>
                )}
              </div>
            ) : null}
          </>
        ) : loadFailed ? (
          <p className="p-5 text-sm text-zinc-500">O extrato não carregou. Use “Tentar de novo” no aviso acima.</p>
        ) : (
          <div className="p-5">
            <EmptyState
              icon={Receipt}
              title="Nenhuma movimentação"
              message={filtersActive ? 'Nenhum lançamento atende aos filtros.' : 'Os lançamentos bancários aparecerão no extrato.'}
              action={filtersActive ? null : <Button type="button" icon={Plus} onClick={() => openNewEntry()}>Novo lançamento</Button>}
            />
          </div>
        )}
      </Panel>

      <AttachmentsSheet
        transaction={attachmentsFor}
        onClose={() => setAttachmentsFor(null)}
        onChanged={fetchData}
      />
      <CardPurchaseEditSheet
        target={cardEditFor}
        categoryOptions={categoryOptionsFor('EXPENSE')}
        onClose={() => setCardEditFor(null)}
        onSaved={fetchData}
      />
      <ExportSheet
        open={exportOpen}
        onClose={() => setExportOpen(false)}
        exportName="transactions"
        title="Exportar extrato"
        description="Com os filtros aplicados na tela; sem filtro, o extrato inteiro."
        onExport={handleExport}
      />
    </div>
  )
}
