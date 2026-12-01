package br.financas.app.data

import br.financas.app.rules.AttentionInvoice
import br.financas.app.rules.AttentionItem
import br.financas.app.rules.BlockedRecurring
import br.financas.app.rules.BudgetLine
import br.financas.app.rules.HomeMonth
import br.financas.app.rules.HomeSummary
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import java.math.BigDecimal

/** Um mes do `flow` de GET /api/home (services/home.py, monthly_flow), em reais. */
@Serializable
data class HomeMonthDto(
    val month: String,
    val income: Money = BigDecimal.ZERO,
    val expense: Money = BigDecimal.ZERO,
    val invested: Money = BigDecimal.ZERO,
    val redeemed: Money = BigDecimal.ZERO,
    @SerialName("others_paid") val othersPaid: Money = BigDecimal.ZERO,
    @SerialName("others_received") val othersReceived: Money = BigDecimal.ZERO,
    val net: Money = BigDecimal.ZERO,
    val balance: Money = BigDecimal.ZERO,
    /** A Reserva (o Tesouro Reserva, services/reserve.py): guardado e resgatado no mes; 0 num servidor antigo. */
    val reserved: Money = BigDecimal.ZERO,
    val unreserved: Money = BigDecimal.ZERO,
) {
    val rule: HomeMonth
        get() = HomeMonth(
            month, income, expense, invested, redeemed, othersPaid, othersReceived, net, balance,
            reserved = reserved, unreserved = unreserved,
        )
}

/** O `summary` de GET /api/home: o mes atual do fluxo. */
@Serializable
data class HomeSummaryDto(
    val income: Money = BigDecimal.ZERO,
    val expense: Money = BigDecimal.ZERO,
    val result: Money = BigDecimal.ZERO,
    val invested: Money = BigDecimal.ZERO,
    val redeemed: Money = BigDecimal.ZERO,
    @SerialName("investment_net") val investmentNet: Money = BigDecimal.ZERO,
    @SerialName("others_paid") val othersPaid: Money = BigDecimal.ZERO,
    @SerialName("others_received") val othersReceived: Money = BigDecimal.ZERO,
    @SerialName("others_net") val othersNet: Money = BigDecimal.ZERO,
    /** A Reserva no mes, fora do "Investido"; 0 num servidor antigo. */
    val reserved: Money = BigDecimal.ZERO,
    val unreserved: Money = BigDecimal.ZERO,
) {
    val rule: HomeSummary
        get() = HomeSummary(
            income, expense, result, invested, redeemed, investmentNet, othersPaid, othersReceived, othersNet,
            reserved = reserved, unreserved = unreserved,
        )
}

/** A proxima fatura de um cartao (services/card_invoices.py, invoice_summary). */
@Serializable
data class NextInvoiceDto(
    @SerialName("card_id") val cardId: String,
    @SerialName("card_name") val cardName: String? = null,
    @SerialName("invoice_month") val invoiceMonth: Int,
    @SerialName("invoice_year") val invoiceYear: Int,
    @SerialName("due_date") val dueDate: String? = null,
    @SerialName("closing_date") val closingDate: String? = null,
    val closed: Flag = false,
    val payable: Flag = false,
    val total: Money = BigDecimal.ZERO,
    // O que o pagamento debita: o credito de uma fatura anterior abate (card_invoices.open_invoices).
    @SerialName("payment_total") val paymentTotal: Money? = null,
    @SerialName("item_count") val itemCount: Int = 0,
)

/**
 * GET /api/home?months=12 (services/home.py, build_home): o saldo em contas (sem a Corretora),
 * todas as contas (arquivadas e Corretora inclusive, com balance_brl), o mes atual, os 12 meses
 * do fluxo e a proxima fatura de cada cartao.
 */
@Serializable
data class HomeDto(
    val today: String? = null,
    val month: String? = null,
    @SerialName("consolidated_balance") val consolidatedBalance: Money = BigDecimal.ZERO,
    val accounts: List<AccountDto> = emptyList(),
    val summary: HomeSummaryDto = HomeSummaryDto(),
    val flow: List<HomeMonthDto> = emptyList(),
    @SerialName("next_invoices") val nextInvoices: List<NextInvoiceDto> = emptyList(),
    @SerialName("next_invoices_total") val nextInvoicesTotal: Money = BigDecimal.ZERO,
    @SerialName("next_closing_date") val nextClosingDate: String? = null,
    /** O saldo em contas menos o cartao em aberto (Extrato e Cartoes); null num servidor antigo. */
    val projections: HomeProjectionsDto? = null,
    /** Quantos gravados sozinhos esperam Revisar (045); 0 num servidor antigo. */
    @SerialName("review_count") val reviewCount: Int = 0,
)

/** projections de GET /api/home (balance_projections em services/home.py). */
@Serializable
data class HomeProjectionsDto(
    @SerialName("next_month") val nextMonth: Money = BigDecimal.ZERO,
    @SerialName("global") val global: Money = BigDecimal.ZERO,
)

/** Uma fatura do aviso de fatura vencida (ou fechada). */
@Serializable
data class AttentionInvoiceDto(
    @SerialName("card_id") val cardId: String? = null,
    @SerialName("card_name") val cardName: String? = null,
    @SerialName("invoice_month") val invoiceMonth: Int? = null,
    @SerialName("invoice_year") val invoiceYear: Int? = null,
    @SerialName("due_date") val dueDate: String? = null,
    val total: Money? = null,
    val count: Int? = null,
) {
    val rule: AttentionInvoice
        get() = AttentionInvoice(cardId, cardName, invoiceMonth, invoiceYear, dueDate, total)
}

/**
 * Um aviso de GET /api/attention (services/attention.py): `key` nomeia o caso (a dispensa por
 * aparelho guarda essa chave, byte a byte), `kind` o tipo, `tone` a cor; o resto sao numeros.
 */
@Serializable
data class AttentionItemDto(
    val key: String,
    val kind: String,
    val tone: String = "",
    val total: Money? = null,
    @SerialName("item_count") val itemCount: Int? = null,
    val invoices: List<AttentionInvoiceDto> = emptyList(),
    @SerialName("account_id") val accountId: String? = null,
    @SerialName("account_name") val accountName: String? = null,
    @SerialName("first_due") val firstDue: String? = null,
    val balance: Money? = null,
    val missing: Money? = null,
    val count: Int? = null,
    @SerialName("category_name") val categoryName: String? = null,
    val spent: Money? = null,
    val available: Money? = null,
) {
    val rule: AttentionItem
        get() = AttentionItem(
            key = key,
            kind = kind,
            tone = tone,
            total = total,
            itemCount = itemCount,
            invoices = invoices.map { it.rule },
            accountName = accountName,
            balance = balance,
            missing = missing,
            firstDue = firstDue,
            count = count,
            categoryName = categoryName,
            spent = spent,
            available = available,
        )
}

@Serializable
data class AttentionDto(
    val today: String? = null,
    val items: List<AttentionItemDto> = emptyList(),
)

/** Uma categoria do orcamento do mes (services/budgets.py, serialize_budget). */
@Serializable
data class BudgetItemDto(
    val id: String,
    @SerialName("category_name") val categoryName: String? = null,
    @SerialName("parent_name") val parentName: String? = null,
    val spent: Money? = null,
    val available: Money? = null,
    val percent: Money? = null,
    val status: String = "OK",
) {
    val rule: BudgetLine
        get() = BudgetLine(id, categoryName, parentName, spent, available, percent, status)
}

@Serializable
data class BudgetTotalsDto(
    val available: Money? = null,
    val spent: Money? = null,
    val remaining: Money? = null,
)

/** GET /api/budgets?month=AAAA-MM: so o que a faixa "Orçamento do mês" le. */
@Serializable
data class BudgetMonthDto(
    val month: String? = null,
    val items: List<BudgetItemDto> = emptyList(),
    val totals: BudgetTotalsDto = BudgetTotalsDto(),
)

@Serializable
data class BlockedRecurringDto(
    val description: String? = null,
    @SerialName("account_name") val accountName: String? = null,
) {
    val rule: BlockedRecurring get() = BlockedRecurring(description, accountName)
}

/** A resposta de POST /api/recurring/run: quantos lancou e as que a conta arquivada bloqueou. */
@Serializable
data class RecurringRunDto(
    val created: Int = 0,
    /** Ate que dia lancou ('AAAA-MM-DD'): o "gerado(s) até" de Recorrentes. */
    val through: String? = null,
    val blocked: List<BlockedRecurringDto> = emptyList(),
)

/** Uma categoria de "Despesas por categoria" (services/home_panels.py, category_breakdown). */
@Serializable
data class HomeCategoryDto(
    val name: String,
    val value: Money = BigDecimal.ZERO,
    val cash: Money = BigDecimal.ZERO,
    val credit: Money = BigDecimal.ZERO,
    /** % contra o mes passado inteiro; null sem gasto nele. */
    val delta: Double? = null,
)

/** Um dia do "Ritmo de gastos": o acumulado do mes (null depois de hoje) e a media no dia. */
@Serializable
data class PaceRowDto(
    val day: Int,
    val current: Money? = null,
    val average: Money? = null,
)

@Serializable
data class PaceMonthDto(
    val month: String,
    @SerialName("to_date") val toDate: Money = BigDecimal.ZERO,
)

/** O "Ritmo de gastos" (spending_pace). */
@Serializable
data class SpendingPaceDto(
    @SerialName("today_day") val todayDay: Int = 1,
    @SerialName("days_in_month") val daysInMonth: Int = 31,
    val rows: List<PaceRowDto> = emptyList(),
    @SerialName("current_to_date") val currentToDate: Money = BigDecimal.ZERO,
    @SerialName("average_to_date") val averageToDate: Money = BigDecimal.ZERO,
    @SerialName("average_month") val averageMonth: Money = BigDecimal.ZERO,
    @SerialName("vs_average") val vsAverage: Double? = null,
    val months: List<PaceMonthDto> = emptyList(),
)

/** Um mes da projecao das faturas; [next] = mes de uma proxima fatura (em destaque). */
@Serializable
data class InvoiceProjectionDto(
    val month: String,
    val value: Money = BigDecimal.ZERO,
    val next: Flag = false,
)

/** Uma compra das proximas faturas. */
@Serializable
data class NextInvoiceItemDto(
    val id: String,
    val kind: String = "PURCHASE",
    val description: String? = null,
    @SerialName("card_id") val cardId: String? = null,
    @SerialName("card_name") val cardName: String? = null,
    @SerialName("invoice_month") val invoiceMonth: Int? = null,
    @SerialName("invoice_year") val invoiceYear: Int? = null,
    @SerialName("installment_info") val installmentInfo: String? = null,
    val amount: Money = BigDecimal.ZERO,
)

/** Um parcelamento aberto: a compra, quantas parcelas faltam e quanto. */
@Serializable
data class InstallmentGroupDto(
    val description: String? = null,
    @SerialName("card_name") val cardName: String? = null,
    @SerialName("installment_amount") val installmentAmount: Money = BigDecimal.ZERO,
    val remaining: Int = 0,
    val paid: Int = 0,
    @SerialName("total_installments") val totalInstallments: Int = 1,
    @SerialName("remaining_amount") val remainingAmount: Money = BigDecimal.ZERO,
    @SerialName("next_invoice_month") val nextInvoiceMonth: Int = 1,
    @SerialName("next_invoice_year") val nextInvoiceYear: Int = 1900,
)

/**
 * GET /api/home/panels (services/home_panels.py): os quatro paineis de historico do Inicio que a
 * web montava sobre todo o historico — categorias, ritmo, proximas faturas e parcelamentos.
 */
@Serializable
data class HomePanelsDto(
    val today: String? = null,
    val month: String? = null,
    val categories: List<HomeCategoryDto> = emptyList(),
    @SerialName("spending_total") val spendingTotal: Money = BigDecimal.ZERO,
    val pace: SpendingPaceDto = SpendingPaceDto(),
    @SerialName("invoice_projection") val invoiceProjection: List<InvoiceProjectionDto> = emptyList(),
    @SerialName("next_invoice_months") val nextInvoiceMonths: List<String> = emptyList(),
    @SerialName("next_invoice_items") val nextInvoiceItems: List<NextInvoiceItemDto> = emptyList(),
    val installments: List<InstallmentGroupDto> = emptyList(),
    @SerialName("installments_total") val installmentsTotal: Money = BigDecimal.ZERO,
)
