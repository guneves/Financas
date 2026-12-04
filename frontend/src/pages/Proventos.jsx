import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { CHART, ChartTooltip, FLOW, axisProps, compactAxis, useChartAnimation } from '../components/charts'
import { useMemo, useState } from 'react'
import {
  CalendarDays,
  Coins,
  Download,
  Filter,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
} from 'lucide-react'
import { investmentProceedsApi, investmentsApi } from '../lib/dataApi'
import { invalidateServerData, keepPreviousData, useQuery, useReportQueryError } from '../lib/queries'
import {
  AlertMessage,
  Badge,
  Button,
  EmptyState,
  ListSkeleton,
  Field,
  Menu,
  PageHeader,
  Panel,
  PanelHeader,
  SegmentedControl,
  Sheet,
  SummaryPanel,
} from '../components/ui'
import { toast } from '../lib/toast'
import { formatCurrency, formatDateBR, formatPercent, formatUnitCurrency, getLocalDateString, monthLabel, shortMonthLabel } from '../lib/format'
import { confirmAction } from '../lib/confirm'
import { parseMoneyInput } from '../lib/monthlyPlan'
import { MASKED_TEXT, usePrivateAxisFormatter, usePrivateFormatter, useValuesHidden } from '../lib/privacy'
import ExportSheet from '../components/ExportSheet'
import { syncProceeds, useProceedsSync } from '../lib/proceedsSync'
import AssetPicker from '../components/AssetPicker'
import {
  PROCEEDS_TYPES,
  TYPE_HINTS,
  assetsForProceedsType,
  categoryLabel,
  proceedsLayout,
  proceedsTaxField,
  proceedsTypeFitsAsset,
  typeLabel,
} from '../lib/proceedsRules'
import { countText } from '../lib/plural'

// Renda fixa e Tesouro (040): cupom de juros e amortizacao, digitados a mao
// porque nenhuma fonte os traz. Que ativo recebe que tipo, e que campos cada
// tipo pede, mora em lib/proceedsRules.js (testado).
const REPEAT_OPTIONS = [
  { value: '', label: 'Não repetir' },
  { value: '1', label: 'Todo mês' },
  { value: '3', label: 'A cada 3 meses' },
  { value: '6', label: 'A cada 6 meses' },
  { value: '12', label: 'Todo ano' },
]

const STATUS_ITEMS = [
  { value: 'ALL', label: 'Todos', icon: Filter },
  { value: 'PAID', label: 'Pagos', icon: Coins },
  { value: 'SCHEDULED', label: 'Agendados', icon: CalendarDays },
]

const currentYear = new Date().getFullYear()


const parseNumberInput = (value) => {
  if (value === '' || value === null || value === undefined) return null
  const normalized = String(value).trim().includes(',')
    ? String(value).trim().replace(/\./g, '').replace(',', '.')
    : String(value).trim()
  const parsed = Number(normalized)
  return Number.isFinite(parsed) ? parsed : NaN
}

const blankForm = () => ({
  asset_id: '',
  proceeds_type: 'DIVIDEND',
  declared_date: '',
  record_date: getLocalDateString(),
  ex_date: '',
  payment_date: getLocalDateString(),
  amount_per_unit: '',
  eligible_quantity: '',
  gross_amount: '',
  tax_amount: '',
  notes: '',
  repeat_every: '',
  repeat_count: '',
})

function proventoMenuItems(item, onEdit, onDelete) {
  return [
    { label: 'Editar provento', icon: Pencil, onSelect: () => onEdit(item) },
    { label: 'Excluir provento', icon: Trash2, tone: 'danger', onSelect: () => onDelete(item) },
  ]
}

const CHART_PERIODS = [
  { value: 'month', label: 'Mensal' },
  { value: 'year', label: 'Anual' },
]

// by_month (AAAA-MM) e by_year (AAAA) vem somados do servidor.
function receiptsChartData(summary, period) {
  const rows = period === 'year' ? summary?.by_year : summary?.by_month
  const keyOf = (item) => String(period === 'year' ? item.year : item.month)
  return [...(rows || [])]
    .sort((a, b) => keyOf(a).localeCompare(keyOf(b)))
    .map((item) => ({ key: keyOf(item), net: Number(item.net_amount || 0), event_count: item.event_count || 0 }))
}

// Cupom ou amortizacao de renda fixa: sem data com nem valor por cota.
// (O Tesouro Direto tambem: e renda fixa no banco.)
const isFixedIncomeEvent = (item) => item.asset?.asset_class === 'FIXED_INCOME'

const NO_ITEMS = []

export default function Proventos() {
  // Todo valor em reais (e as cotas) some no modo privado, como no APK; percentuais ficam.
  const money = usePrivateFormatter(formatCurrency)
  const unitMoney = usePrivateFormatter(formatUnitCurrency)
  const axisMoney = usePrivateAxisFormatter(compactAxis)
  const hidden = useValuesHidden()
  const chartAnimation = useChartAnimation()
  const [filters, setFilters] = useState({
    date_from: `${currentYear}-01-01`,
    date_to: `${currentYear}-12-31`,
    proceeds_type: '',
    asset_id: '',
    status: 'ALL',
  })
  const [form, setForm] = useState(blankForm)
  const [editingId, setEditingId] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [formError, setFormError] = useState('')
  const [exportOpen, setExportOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [chartPeriod, setChartPeriod] = useState('month')

  const filteredParams = useMemo(() => ({
    date_from: filters.date_from,
    date_to: filters.date_to,
    proceeds_type: filters.proceeds_type,
    asset_id: filters.asset_id,
    status: filters.status,
  }), [filters])

  // Os filtros valem ao mudar, como no extrato: cada combinacao e uma query
  // (a resposta de uma busca velha nunca sobrescreve a nova).
  // Abrir a tela traz os proventos anunciados desde a ultima vez.
  useProceedsSync()

  const proceedsQuery = useQuery({
    queryKey: ['proventos', filteredParams],
    queryFn: async () => {
      const [assetData, proceedData, summaryData, calendarData] = await Promise.all([
        investmentsApi.assets(),
        investmentProceedsApi.list(filteredParams),
        investmentProceedsApi.summary(filteredParams),
        investmentProceedsApi.calendar({
          asset_id: filteredParams.asset_id,
          proceeds_type: filteredParams.proceeds_type,
          status: 'SCHEDULED',
        }),
      ])
      return {
        assets: assetData || [],
        proceeds: proceedData || [],
        summary: summaryData || null,
        calendarEvents: calendarData || [],
      }
    },
    placeholderData: keepPreviousData,
  })
  useReportQueryError(proceedsQuery, setError, 'Não foi possível carregar os proventos.')
  const assets = proceedsQuery.data?.assets || NO_ITEMS
  const proceeds = proceedsQuery.data?.proceeds || NO_ITEMS
  const summary = proceedsQuery.data?.summary || null
  const calendarEvents = proceedsQuery.data?.calendarEvents || NO_ITEMS
  const loading = proceedsQuery.isFetching
  const byAsset = summary?.by_asset || NO_ITEMS
  // ETF e ETF, Tesouro e Tesouro Direto: a categoria vem de /api/assets.
  const assetsById = useMemo(() => new Map(assets.map((asset) => [asset.id, asset])), [assets])
  const categoryOf = (assetId, fallback) => categoryLabel(assetsById.get(assetId) || fallback)
  const chartData = useMemo(() => receiptsChartData(summary, chartPeriod), [summary, chartPeriod])

  const fetchData = () => invalidateServerData()

  // "Atualizar" pergunta de novo a fonte (sem o cache de horas do servidor)
  // e recalcula cada provento pela posicao na data com.
  const [syncing, setSyncing] = useState(false)
  const handleSync = async () => {
    setSyncing(true)
    try {
      const result = await syncProceeds({ force: true })
      await invalidateServerData()
      if (!result) setError('Não foi possível buscar os proventos agora.')
      else if (result.message) setError(result.message)
      else {
        const changed = (result.created || 0) + (result.updated || 0) + (result.removed || 0)
        toast(changed ? `Proventos atualizados: ${countText(result.created, 'novo', 'novos')}, ${countText(result.updated, 'corrigido', 'corrigidos')}, ${countText(result.removed, 'removido', 'removidos')}.` : 'Proventos já estavam em dia.')
      }
    } finally {
      setSyncing(false)
    }
  }

  // O tipo vem primeiro; o ativo e escolhido entre os que podem ter aquele tipo.
  const resetForm = () => {
    setEditingId('')
    setForm(blankForm())
  }

  const buildPayload = () => {
    const amountPerUnit = parseNumberInput(form.amount_per_unit)
    const eligibleQuantity = parseNumberInput(form.eligible_quantity)
    // Valor bruto e IR sao reais: "1.500" e mil e quinhentos (parseMoneyInput,
    // ProceedsForm.parseMoney no APK); por cota e quantidade seguem parseNumberInput.
    const grossAmount = parseMoneyInput(form.gross_amount)
    const taxAmount = parseMoneyInput(form.tax_amount)

    if (!form.asset_id) throw new Error('Selecione o ativo na lista.')
    const asset = assetsById.get(form.asset_id)
    const taxField = proceedsTaxField(form.proceeds_type)
    if (proceedsLayout(form.proceeds_type, asset) === 'FIXED') {
      if (!form.payment_date) throw new Error('Informe a data de pagamento.')
      if (grossAmount === null || Number.isNaN(grossAmount) || grossAmount <= 0) throw new Error('Informe o valor bruto do pagamento.')
      if (taxField && Number.isNaN(taxAmount)) throw new Error('Informe um IR válido.')
      const repeatCount = Number(form.repeat_count)
      if (!editingId && form.repeat_every && (!Number.isInteger(repeatCount) || repeatCount < 1 || repeatCount > 120)) {
        throw new Error('Informe quantos pagamentos (de 1 a 120).')
      }
      return {
        asset_id: form.asset_id,
        proceeds_type: form.proceeds_type,
        declared_date: null,
        // Sem data com: o servidor usa a de pagamento.
        record_date: form.payment_date,
        ex_date: null,
        payment_date: form.payment_date,
        amount_per_unit: null,
        eligible_quantity: null,
        gross_amount: grossAmount,
        // Amortizacao devolve capital: sem campo de IR, o servidor grava zero.
        tax_amount: taxField ? taxAmount : null,
        notes: form.notes,
        ...(!editingId && form.repeat_every
          ? { repeat: { every_months: Number(form.repeat_every), count: repeatCount } }
          : {}),
      }
    }
    if (!form.record_date) throw new Error('Informe a data com.')
    if (!form.payment_date) throw new Error('Informe a data de pagamento.')
    if (Number.isNaN(amountPerUnit) || Number.isNaN(eligibleQuantity) || Number.isNaN(grossAmount) || (taxField && Number.isNaN(taxAmount))) {
      throw new Error('Informe valores numéricos válidos.')
    }

    return {
      asset_id: form.asset_id,
      proceeds_type: form.proceeds_type,
      declared_date: form.declared_date || null,
      record_date: form.record_date,
      ex_date: form.ex_date || null,
      payment_date: form.payment_date,
      amount_per_unit: amountPerUnit,
      eligible_quantity: eligibleQuantity,
      gross_amount: grossAmount,
      tax_amount: taxField ? taxAmount : null,
      notes: form.notes,
    }
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    setSaving(true)
    setFormError('')
    try {
      const payload = buildPayload()
      if (editingId) {
        await investmentProceedsApi.update(editingId, payload)
        toast('Provento atualizado.')
      } else {
        const created = await investmentProceedsApi.create(payload)
        toast(Array.isArray(created) ? `${created.length} pagamentos registrados.` : 'Provento registrado.')
      }
      setFormOpen(false)
      await fetchData()
    } catch (err) {
      setFormError(err.message || 'Não foi possível salvar o provento.')
    } finally {
      setSaving(false)
    }
  }

  const handleEdit = (item) => {
    setEditingId(item.id)
    setForm({
      asset_id: item.asset_id || '',
      proceeds_type: item.proceeds_type || 'DIVIDEND',
      declared_date: item.declared_date || '',
      record_date: item.record_date || getLocalDateString(),
      ex_date: item.ex_date || '',
      payment_date: item.payment_date || getLocalDateString(),
      amount_per_unit: item.amount_per_unit ?? '',
      eligible_quantity: item.eligible_quantity ?? '',
      gross_amount: item.gross_amount ?? '',
      tax_amount: item.tax_amount ?? '',
      notes: item.notes || '',
      repeat_every: '',
      repeat_count: '',
    })
    setFormError('')
    setFormOpen(true)
  }

  const handleDelete = async (item) => {
    const confirmed = await confirmAction({
      title: 'Excluir este provento?',
      message: `${item.asset?.ticker || 'Ativo'}, pago em ${formatDateBR(item.payment_date)}.${item.sync_key ? ' Ele foi calculado automaticamente e não volta nas próximas atualizações.' : ''}`,
      confirmLabel: 'Excluir',
    })
    if (!confirmed) return

    setError('')
    try {
      await investmentProceedsApi.remove(item.id)
      toast('Provento excluído.')
      await fetchData()
    } catch (err) {
      setError(err.message || 'Não foi possível excluir o provento.')
    }
  }

  // O sheet mostra o ultimo conteudo enquanto some; o formulario so e
  // zerado na proxima abertura.
  const openNewProvento = () => {
    resetForm()
    setFormError('')
    setFormOpen(true)
  }

  const closeForm = () => setFormOpen(false)

  return (
    <div className="space-y-6">
      <PageHeader
        title="Proventos"
        description="Calculados pela sua posição na data com de cada provento; os de ações e FIIs entram sozinhos. Cupons e amortizações de renda fixa: registre os pagamentos futuros, que entram na conta da carteira no dia."
        actions={(
          <>
            <Button type="button" variant="secondary" icon={RefreshCw} loading={loading || syncing} onClick={handleSync}>
              Atualizar
            </Button>
            <Button type="button" variant="secondary" icon={Download} disabled={proceeds.length === 0} onClick={() => setExportOpen(true)}>
              Exportar
            </Button>
            <Button type="button" icon={Plus} onClick={openNewProvento}>
              Registrar provento
            </Button>
          </>
        )}
      />

      <AlertMessage
        tone="danger"
        message={error}
        onDismiss={() => setError('')}
        onRetry={proceedsQuery.isError && !proceedsQuery.data ? () => {
          setError('')
          proceedsQuery.refetch()
        } : undefined}
      />

      <ExportSheet
        open={exportOpen}
        onClose={() => setExportOpen(false)}
        exportName="proceeds"
        title="Exportar proventos"
        description="Com os filtros aplicados na tela."
        onExport={(options) => investmentProceedsApi.exportFile({ ...filteredParams, ...options })}
      />

      <Sheet
        open={formOpen}
        onClose={closeForm}
        title={editingId ? 'Editar provento' : 'Registrar provento'}
        description="Escolha o tipo e depois o ativo: a busca só mostra os ativos que recebem aquele provento."
        footer={(
          <div className="flex flex-col-reverse gap-3 sm:flex-row sm:justify-end">
            <Button type="button" variant="secondary" size="lg" onClick={closeForm}>
              Cancelar
            </Button>
            <Button type="submit" form="provento-form" size="lg" icon={editingId ? Pencil : Plus} loading={saving}>
              Salvar
            </Button>
          </div>
        )}
      >
        <div className="space-y-4">
          <AlertMessage tone="danger" message={formError} onDismiss={() => setFormError('')} />
          <ProventoForm key={editingId || 'novo'} form={form} setForm={setForm} assets={assets} editingId={editingId} onSubmit={handleSubmit} />
        </div>
      </Sheet>

      <SummaryPanel
        lead={{
          label: 'Líquido no período',
          value: money(summary?.net_amount),
          hint: `${countText(summary?.event_count, 'evento', 'eventos')} · bruto ${money(summary?.gross_amount)}`,
        }}
        figures={[
          { label: 'Yield on cost', value: formatPercent(summary?.yield_on_cost_percent), hint: 'Líquido / custo elegível' },
          { label: 'Agendado', value: money(summary?.scheduled_net_amount), hint: 'Pagamentos futuros' },
          { label: 'Imposto retido', value: money(summary?.tax_amount), hint: 'Retido na fonte' },
        ]}
      />

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-5">
        <Panel className={summary?.by_month?.length ? 'xl:col-span-2' : 'xl:col-span-5'}>
          <PanelHeader
            title="Calendário"
            description="Proventos registrados com pagamento nos próximos 180 dias."
            actions={<Badge>{countText(calendarEvents.length, 'evento', 'eventos')}</Badge>}
          />
          <div className="p-5">
            {calendarEvents.length > 0 ? (
              <div className="space-y-3">
                {calendarEvents.slice(0, 8).map((item) => (
                  <div key={item.id} className="flex items-center justify-between gap-4 rounded-lg border border-zinc-200 px-4 py-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="font-semibold text-zinc-950">{formatDateBR(item.payment_date)}</p>
                        <span className="text-sm text-zinc-500">{typeLabel(item.proceeds_type)}</span>
                      </div>
                      <p className="mt-1 truncate text-sm text-zinc-600">
                        {item.asset?.ticker} - {money(item.net_amount)}
                      </p>
                    </div>
                    <CalendarDays className="h-5 w-5 shrink-0 text-zinc-400" />
                  </div>
                ))}
              </div>
            ) : (
              // A agenda nao busca anuncios em lugar nenhum: so lista o que foi
              // registrado com pagamento futuro. O vazio diz isso e leva ao formulario.
              <EmptyState
                icon={CalendarDays}
                title="Nenhum pagamento agendado"
                message={filters.asset_id || filters.proceeds_type
                  ? 'Nenhum provento futuro para o ativo ou tipo filtrado. A agenda mostra os proventos registrados com data de pagamento futura.'
                  : 'A agenda mostra os proventos registrados com data de pagamento futura. Quando um provento for anunciado, registre-o com a data de pagamento.'}
                action={(
                  <Button type="button" variant="secondary" icon={Plus} onClick={openNewProvento}>
                    Registrar provento
                  </Button>
                )}
                className="min-h-60"
              />
            )}
          </div>
        </Panel>
        {summary?.by_month?.length ? (
          <Panel className="xl:col-span-3">
            <PanelHeader
              title={chartPeriod === 'year' ? 'Recebimentos por ano' : 'Recebimentos por mês'}
              description="Total líquido agrupado por pagamento."
              actions={<SegmentedControl value={chartPeriod} onChange={setChartPeriod} items={CHART_PERIODS} />}
            />
            <div className="p-5">
              <div className="h-64">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chartData} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                    <CartesianGrid vertical={false} stroke={CHART.grid} />
                    <XAxis
                      dataKey="key"
                      {...axisProps}
                      tickFormatter={chartPeriod === 'year' ? undefined : shortMonthLabel}
                      interval="preserveStartEnd"
                      minTickGap={12}
                    />
                    <YAxis tickFormatter={axisMoney} {...axisProps} width={56} />
                    <Tooltip
                      cursor={{ fill: 'rgb(var(--zinc-950) / 0.05)' }}
                      content={(
                        <ChartTooltip
                          names={{ net: 'Líquido' }}
                          valueFormatter={money}
                          labelFormatter={(label) => (chartPeriod === 'year' ? label : monthLabel(label))}
                          footer={(payload) => countText(payload?.[0]?.payload?.event_count, 'evento', 'eventos')}
                        />
                      )}
                    />
                    <Bar dataKey="net" fill={FLOW.income} maxBarSize={24} radius={[4, 4, 0, 0]} {...chartAnimation} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          </Panel>
        ) : null}
      </div>

      {byAsset.length > 0 ? <ProceedsByAsset items={byAsset} categoryOf={categoryOf} /> : null}

      <Panel>
        <PanelHeader
          title="Filtros"
          description="Período, status, ativo e tipo de provento. Valem ao mudar."
          actions={loading ? <Badge>Atualizando...</Badge> : null}
        />
        {/* Status com a largura que precisa (auto): em 6 colunas iguais o
            ultimo botao era cortado. */}
        <div className="grid grid-cols-1 gap-4 p-5 md:grid-cols-2 xl:grid-cols-[repeat(4,minmax(0,1fr))_auto]">
          <Field label="Início">
            <input type="date" value={filters.date_from} onChange={(event) => setFilters({ ...filters, date_from: event.target.value })} className="app-input" />
          </Field>
          <Field label="Fim">
            <input type="date" value={filters.date_to} onChange={(event) => setFilters({ ...filters, date_to: event.target.value })} className="app-input" />
          </Field>
          <Field label="Ativo">
            <select value={filters.asset_id} onChange={(event) => setFilters({ ...filters, asset_id: event.target.value })} className="app-select">
              <option value="">Todos</option>
              {assets.map((asset) => (
                <option key={asset.id} value={asset.id}>{asset.ticker}</option>
              ))}
            </select>
          </Field>
          <Field label="Tipo">
            <select value={filters.proceeds_type} onChange={(event) => setFilters({ ...filters, proceeds_type: event.target.value })} className="app-select">
              <option value="">Todos</option>
              {PROCEEDS_TYPES.map((item) => (
                <option key={item.value} value={item.value}>{item.label}</option>
              ))}
            </select>
          </Field>
          <div className="md:col-span-2 xl:col-span-1">
            <p className="mb-1.5 text-sm font-medium text-zinc-700">Status</p>
            <SegmentedControl
              value={filters.status}
              onChange={(value) => setFilters({ ...filters, status: value })}
              items={STATUS_ITEMS}
              className="w-full"
            />
          </div>
        </div>
      </Panel>

      <Panel>
        <PanelHeader
          title="Histórico de proventos"
          description="Eventos registrados com YOC e impostos."
          actions={<Badge>{countText(proceeds.length, 'registro', 'registros')}</Badge>}
        />
        {proceedsQuery.isPending ? (
          <ListSkeleton rows={5} />
        ) : proceeds.length > 0 ? (
          <>
          <ul className="divide-y divide-zinc-100 xl:hidden">
            {proceeds.map((item) => (
              <li key={item.id} className="space-y-2 px-4 py-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="font-semibold text-zinc-950">{item.asset?.ticker}</p>
                    <p className="text-xs text-zinc-600">
                      {formatDateBR(item.payment_date)}{isFixedIncomeEvent(item) ? '' : ` · com ${formatDateBR(item.record_date)}`} · {categoryOf(item.asset_id, item.asset)}
                    </p>
                  </div>
                  <p className="shrink-0 font-bold tabular text-emerald-700">{money(item.net_amount)}</p>
                </div>
                <p className="text-sm text-zinc-700">
                  {typeLabel(item.proceeds_type)}
                  {item.status === 'PAID' ? '' : <span className="font-medium text-sky-700"> · agendado</span>}
                </p>
                <p className="text-xs text-zinc-600 tabular">
                  {isFixedIncomeEvent(item) ? '' : `${unitMoney(item.amount_per_unit)}/cota · ${(hidden ? MASKED_TEXT : Number(item.eligible_quantity || 0).toLocaleString('pt-BR', { maximumFractionDigits: 6 }))} cotas · `}
                  Bruto {money(item.gross_amount)} · Imposto {money(item.tax_amount)} · YOC {formatPercent(item.yield_on_cost_percent, 4)}
                </p>
                <div className="flex justify-end">
                  <Menu label={`Ações do provento de ${item.asset?.ticker || 'ativo'}`} size="md" items={proventoMenuItems(item, handleEdit, handleDelete)} />
                </div>
              </li>
            ))}
          </ul>
          {/* Sem rolagem lateral: data com vai para baixo do pagamento, tipo e
              status para baixo do ativo, e os valores ficam a direita. */}
          <div className="hidden xl:block">
            <table className="app-table table-fixed">
              <colgroup>
                <col className="w-36" />
                <col />
                <col className="w-24" />
                <col className="w-20" />
                <col className="w-28" />
                <col className="w-28" />
                <col className="w-28" />
                <col className="w-24" />
                <col className="w-16" />
              </colgroup>
              <thead>
                <tr>
                  <th>Pagamento</th>
                  <th>Ativo</th>
                  <th className="text-right">Valor/cota</th>
                  <th className="text-right">Qtd.</th>
                  <th className="text-right">Bruto</th>
                  <th className="text-right">Imposto</th>
                  <th className="text-right">Líquido</th>
                  <th className="text-right">YOC</th>
                  <th><span className="sr-only">Ações</span></th>
                </tr>
              </thead>
              <tbody>
                {proceeds.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <p className="whitespace-nowrap font-medium text-zinc-800">{formatDateBR(item.payment_date)}</p>
                      {isFixedIncomeEvent(item) ? null : <p className="whitespace-nowrap text-xs text-zinc-500">com {formatDateBR(item.record_date)}</p>}
                    </td>
                    <td>
                      <p className="truncate font-semibold text-zinc-950" title={categoryOf(item.asset_id, item.asset)}>
                        {item.asset?.ticker}
                      </p>
                      <p className="truncate text-xs text-zinc-500">
                        {typeLabel(item.proceeds_type)}
                        {item.status === 'PAID' ? '' : <span className="font-medium text-sky-700"> · agendado</span>}
                      </p>
                    </td>
                    <td className="num text-zinc-700">{unitMoney(item.amount_per_unit)}</td>
                    <td className="num text-zinc-700">{(hidden ? MASKED_TEXT : Number(item.eligible_quantity || 0).toLocaleString('pt-BR', { maximumFractionDigits: 6 }))}</td>
                    <td className="num text-zinc-700">{money(item.gross_amount)}</td>
                    <td className="num">
                      <p className="text-zinc-700">{money(item.tax_amount)}</p>
                      <p className="text-xs text-zinc-500">{formatPercent(item.effective_tax_rate_percent)}</p>
                    </td>
                    <td className="num font-semibold text-emerald-700">{money(item.net_amount)}</td>
                    <td className="num" title={`Custo na data com: ${money(item.cost_basis_at_record_date)}`}>
                      <p className="font-medium text-zinc-800">{formatPercent(item.yield_on_cost_percent, 4)}</p>
                    </td>
                    <td className="py-1.5 text-right">
                      <Menu label={`Ações do provento de ${item.asset?.ticker || 'ativo'}`} items={proventoMenuItems(item, handleEdit, handleDelete)} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          </>
        ) : (
          <div className="p-5">
            <EmptyState icon={Coins} title="Nenhum provento" message="Registre dividendos, JCP ou amortizações para acompanhar o calendário." />
          </div>
        )}
      </Panel>
    </div>
  )
}

// Proventos por ativo, do maior liquido para o menor (a ordem vem do backend).
// "12 meses" e a janela movel ate hoje, independente do periodo filtrado; o
// YOC e o liquido sobre o custo na data com. Valores somem no modo privado,
// percentuais ficam.
function ProceedsByAsset({ items, categoryOf }) {
  const money = usePrivateFormatter(formatCurrency)
  return (
    <Panel className="overflow-clip">
      <PanelHeader
        title="Por ativo"
        description="Líquido no período, últimos 12 meses e yield on cost de cada ativo."
        actions={<Badge>{countText(items.length, 'ativo', 'ativos')}</Badge>}
      />
      <ul className="divide-y divide-zinc-100 md:hidden">
        {items.map((item) => (
          <li key={item.asset_id} className="flex items-start justify-between gap-3 px-4 py-3">
            <div className="min-w-0">
              <p className="font-semibold text-zinc-950 [overflow-wrap:anywhere]">{item.ticker}</p>
              <p className="text-xs text-zinc-600 tabular">
                {countText(item.event_count, 'evento', 'eventos')} · 12m {money(item.net_12m)} · YOC {formatPercent(item.yield_on_cost_percent)}
              </p>
            </div>
            <div className="shrink-0 text-right">
              <p className="font-semibold tabular text-zinc-950">{money(item.net_amount)}</p>
              <p className="text-xs text-zinc-500 tabular">{formatPercent(item.share_percent)} do total</p>
            </div>
          </li>
        ))}
      </ul>
      <div className="hidden md:block">
        <table className="app-table table-fixed">
          <colgroup>
            <col />
            <col className="w-24" />
            <col className="w-32" />
            <col className="w-32" />
            <col className="w-24" />
            <col className="w-24" />
          </colgroup>
          <thead>
            <tr>
              <th>Ativo</th>
              <th className="text-right">Eventos</th>
              <th className="text-right">Líquido</th>
              <th className="text-right">12 meses</th>
              <th className="text-right">YOC</th>
              <th className="text-right">% do total</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.asset_id}>
                <td>
                  <p className="truncate font-semibold text-zinc-950">{item.ticker}</p>
                  <p className="truncate text-xs text-zinc-500">{categoryOf(item.asset_id, item)}</p>
                </td>
                <td className="num text-zinc-700">{item.event_count}</td>
                <td className="num font-semibold text-zinc-950">{money(item.net_amount)}</td>
                <td className="num text-zinc-700">{money(item.net_12m)}</td>
                <td className="num text-zinc-700" title={`Custo médio nas datas com: ${money(item.cost_basis)}`}>{formatPercent(item.yield_on_cost_percent)}</td>
                <td className="num text-zinc-700">{formatPercent(item.share_percent)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  )
}

// O tipo primeiro: ele decide quais ativos aparecem na busca e quais campos
// o formulario pede (lib/proceedsRules.js).
function ProventoForm({ form, setForm, assets, editingId, onSubmit }) {
  const editing = Boolean(editingId)
  const asset = assets.find((item) => item.id === form.asset_id) || null
  const layout = proceedsLayout(form.proceeds_type, asset)
  const taxField = proceedsTaxField(form.proceeds_type)
  // Na edicao, o ativo do provento fica na lista mesmo que nao caiba no tipo.
  const [originalAssetId] = useState(form.asset_id)
  const eligible = assetsForProceedsType(assets, form.proceeds_type, editing ? originalAssetId : '')
  const options = eligible.map((item) => ({
    value: item.id,
    label: item.ticker,
    name: item.name,
    meta: [categoryLabel(item), item.name && item.name !== item.ticker ? item.name : null].filter(Boolean).join(' · '),
  }))

  // Trocar de tipo tira o ativo que nao recebe aquele tipo.
  const changeType = (proceedsType) => {
    setForm({
      ...form,
      proceeds_type: proceedsType,
      asset_id: asset && !proceedsTypeFitsAsset(proceedsType, asset) && form.asset_id !== originalAssetId ? '' : form.asset_id,
    })
  }

  const typeField = (
    <Field label="Tipo de provento" hint={TYPE_HINTS[form.proceeds_type]}>
      <select value={form.proceeds_type} onChange={(event) => changeType(event.target.value)} className="app-select" required>
        {PROCEEDS_TYPES.map((item) => (
          <option key={item.value} value={item.value}>{item.label}</option>
        ))}
      </select>
    </Field>
  )
  const assetField = (
    <Field label="Ativo">
      <AssetPicker
        id="provento-ativo"
        value={form.asset_id}
        onChange={(assetId) => setForm({ ...form, asset_id: assetId })}
        options={options}
        placeholder="Digite o ticker ou o nome"
        emptyMessage="Nenhum ativo da carteira recebe este tipo de provento."
        required
      />
    </Field>
  )
  const taxInput = taxField ? (
    <Field label={taxField.label} hint={taxField.hint}>
      <input type="text" inputMode="decimal" placeholder="auto" value={form.tax_amount} onChange={(event) => setForm({ ...form, tax_amount: event.target.value })} className="app-input" />
    </Field>
  ) : null
  const notesField = (
    <Field label="Observações" className="sm:col-span-2">
      <input type="text" value={form.notes} onChange={(event) => setForm({ ...form, notes: event.target.value })} className="app-input" />
    </Field>
  )

  if (!asset) {
    return (
      <form id="provento-form" onSubmit={onSubmit} className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        {typeField}
        {assetField}
        <p className="text-sm text-zinc-500 sm:col-span-2">
          Escolha o ativo para ver os campos deste provento.
        </p>
      </form>
    )
  }

  if (layout === 'FIXED') {
    return (
      <form id="provento-form" onSubmit={onSubmit} className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        {typeField}
        {assetField}
        <Field label={editing || !form.repeat_every ? 'Pagamento' : 'Primeiro pagamento'}>
          <input type="date" value={form.payment_date} onChange={(event) => setForm({ ...form, payment_date: event.target.value })} className="app-input" required />
        </Field>
        <Field label="Valor bruto (R$)" hint={form.proceeds_type === 'AMORTIZATION' ? 'Capital devolvido: sem IR.' : undefined}>
          <input type="text" inputMode="decimal" placeholder="0,00" value={form.gross_amount} onChange={(event) => setForm({ ...form, gross_amount: event.target.value })} className="app-input" required />
        </Field>
        {taxInput}
        {editing ? null : (
          <>
            <Field label="Repetir">
              <select value={form.repeat_every} onChange={(event) => setForm({ ...form, repeat_every: event.target.value })} className="app-select">
                {REPEAT_OPTIONS.map((item) => (
                  <option key={item.value} value={item.value}>{item.label}</option>
                ))}
              </select>
            </Field>
            {form.repeat_every ? (
              <Field label="Nº de pagamentos" hint="Contando o primeiro. Cada um entra na conta da carteira no seu dia; ajuste o valor de cada um depois, se mudar.">
                <input type="number" min="1" max="120" step="1" inputMode="numeric" value={form.repeat_count} onChange={(event) => setForm({ ...form, repeat_count: event.target.value })} className="app-input" required />
              </Field>
            ) : null}
          </>
        )}
        {notesField}
      </form>
    )
  }

  return (
    <form id="provento-form" onSubmit={onSubmit} className="grid grid-cols-1 gap-4 sm:grid-cols-2">
      {typeField}
      {assetField}
      <Field label="Data com" hint="A quantidade elegível é a sua posição nesta data.">
        <input type="date" value={form.record_date} onChange={(event) => setForm({ ...form, record_date: event.target.value })} className="app-input" required />
      </Field>
      <Field label="Data ex">
        <input type="date" value={form.ex_date} onChange={(event) => setForm({ ...form, ex_date: event.target.value })} className="app-input" />
      </Field>
      <Field label="Pagamento">
        <input type="date" value={form.payment_date} onChange={(event) => setForm({ ...form, payment_date: event.target.value })} className="app-input" required />
      </Field>
      <Field label="Declaração">
        <input type="date" value={form.declared_date} onChange={(event) => setForm({ ...form, declared_date: event.target.value })} className="app-input" />
      </Field>
      <Field label="Valor por cota (R$)">
        <input type="text" inputMode="decimal" placeholder="0,00" value={form.amount_per_unit} onChange={(event) => setForm({ ...form, amount_per_unit: event.target.value })} className="app-input" />
      </Field>
      <Field label="Qtd. elegível">
        <input type="text" inputMode="decimal" placeholder="auto" value={form.eligible_quantity} onChange={(event) => setForm({ ...form, eligible_quantity: event.target.value })} className="app-input" />
      </Field>
      <Field label="Valor bruto (R$)" hint={form.proceeds_type === 'AMORTIZATION' ? 'Capital devolvido: sem IR.' : 'Em branco: valor por cota × quantidade.'}>
        <input type="text" inputMode="decimal" placeholder="auto" value={form.gross_amount} onChange={(event) => setForm({ ...form, gross_amount: event.target.value })} className="app-input" />
      </Field>
      {taxInput}
      {notesField}
    </form>
  )
}
