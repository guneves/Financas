// O que o Inicio nativo calcula sobre as respostas, sem Android nem Compose (HomeLogicTest.kt):
// GET /api/home com os pendentes da fila por cima (rules/OutboxPending.applyPendingToHome), as
// contas da faixa e o tom do "Ritmo de gastos". A mesma coisa que pages/Dashboard.jsx faz na web.
// A fatura se paga no app do banco (dono 2026-12-03): o Inicio nao paga nada.
package br.financas.app.ui.home

import br.financas.app.core.formatCurrency
import br.financas.app.data.AccountDto
import br.financas.app.data.HomeDto
import br.financas.app.data.NextInvoiceDto
import br.financas.app.rules.AttentionRules
import br.financas.app.rules.HomeData
import br.financas.app.rules.HomeMonth
import br.financas.app.rules.HomePanelsRules
import br.financas.app.rules.HomeSummary
import br.financas.app.rules.OutboxPending
import br.financas.app.rules.PendingAccount
import br.financas.app.rules.PendingItem
import java.math.BigDecimal

/** Uma conta como o Inicio a mostra: o saldo em reais ja com os pendentes (null = sem cambio hoje). */
data class HomeAccount(
    val id: String,
    val name: String,
    val type: String,
    val archived: Boolean,
    val isDefault: Boolean,
    val balanceBrl: BigDecimal?,
    val estimated: Boolean,
    /** A Conta global e a conta em outra moeda: aqui em reais, como as outras. */
    val currency: String = "BRL",
) {
    val isBrokerage: Boolean get() = type == AccountDto.TYPE_BROKERAGE
    val isGlobal: Boolean get() = currency.uppercase() != "BRL"
}

/** GET /api/home com os pendentes por cima: o que o hero, o resumo e os graficos leem. */
data class HomeView(
    val consolidatedBalance: BigDecimal,
    /** Todas as contas (arquivadas e Corretora inclusive), na ordem do servidor. */
    val accounts: List<HomeAccount>,
    val summary: HomeSummary,
    val flow: List<HomeMonth>,
    val estimated: Boolean,
)

/**
 * O tom da frase do "Ritmo de gastos": [ALARM] (rosa) so quando o gasto ate hoje passa da media em
 * mais de [HomeLogic.PACE_ALARM_PERCENT]%; um pouco acima e [ABOVE] (ambar).
 */
enum class PaceTone { BELOW, ON_AVERAGE, ABOVE, ALARM }

object HomeLogic {
    /** O texto do modo privado (MASKED_CURRENCY de lib/privacy.js). */
    const val MASKED_CURRENCY = "R$ ••••••"

    /** O aviso de sem conexao do Inicio, o mesmo do Extrato (ambar): com a hora da copia mostrada, ou sem copia. */
    sealed interface OfflineBanner {
        data class Stored(val at: Long) : OfflineBanner
        data object NoCopy : OfflineBanner
    }

    /** null sem aviso: com rede, ou quando a caixa de erro ja diz "Sem conexão" (nada na tela). */
    fun offlineBanner(offline: Boolean, loadError: String, cachedAt: Long?): OfflineBanner? = when {
        !offline || loadError.isNotEmpty() -> null
        cachedAt != null -> OfflineBanner.Stored(cachedAt)
        else -> OfflineBanner.NoCopy
    }

    private fun pendingAccount(account: AccountDto) = PendingAccount(
        id = account.id,
        type = account.type,
        balance = account.balance,
        balanceBrl = account.balanceBrl,
        currency = account.currency,
        isDefault = account.isDefault,
    )

    fun homeData(home: HomeDto) = HomeData(
        consolidatedBalance = home.consolidatedBalance,
        accounts = home.accounts.map(::pendingAccount),
        summary = home.summary.rule,
        flow = home.flow.map { it.rule },
    )

    /**
     * O Inicio com os lancamentos guardados no aparelho (useHome() na web): as contas, o saldo
     * em contas e cada mes do fluxo, por applyPendingToHome. So os pendentes do usuario da sessao
     * chegam aqui (rules/OutboxItems.forUser).
     */
    fun view(home: HomeDto, pending: List<PendingItem>): HomeView {
        val data = OutboxPending.applyPendingToHome(homeData(home), pending)
        val overlay = data.accounts.associateBy { it.id }
        return HomeView(
            consolidatedBalance = data.consolidatedBalance,
            accounts = home.accounts.map { account ->
                val adjusted = overlay[account.id]
                HomeAccount(
                    id = account.id,
                    name = account.name,
                    type = account.type,
                    archived = account.isArchived,
                    isDefault = account.isDefault,
                    balanceBrl = adjusted?.balanceBrl ?: account.balanceBrl,
                    estimated = adjusted?.balanceEstimated ?: false,
                    currency = account.currency,
                )
            },
            summary = data.summary,
            flow = data.flow,
            estimated = data.balanceEstimated,
        )
    }

    /** A caixa de erro: o de uma acao vence o da leitura (e nenhuma releitura o apaga). */
    fun bannerDetail(actionError: String, loadError: String): String = actionError.ifEmpty { loadError }

    /**
     * As contas ativas (a faixa do hero): sem a Conta global (dono,
     * 2026-10-30), de onde fatura nenhuma sai.
     */
    fun activeAccounts(accounts: List<HomeAccount>): List<HomeAccount> = accounts.filter { !it.archived && !it.isGlobal }

    /** Ha Conta global ativa? So a entrada "Conta global" a mostra no Inicio. */
    fun hasGlobalAccount(accounts: List<HomeAccount>): Boolean = accounts.any { it.isGlobal && !it.archived }

    /** A faixa do hero: as contas ativas da area bancaria (a Corretora fica em Investimentos). */
    fun stripAccounts(accounts: List<HomeAccount>): List<HomeAccount> =
        activeAccounts(accounts).filter { !it.isBrokerage }

    /**
     * Quantos pendentes mexem no saldo (o aviso "Saldo estimado"): despesa, receita e
     * transferencia; compra no cartao, operacao e provento nao.
     */
    fun pendingInBalance(items: List<PendingItem>): Int =
        items.count { it.status == OutboxPending.PENDING && it.kind in OutboxPending.ACCOUNT_KINDS }

    /** Os meses (AAAA-MM) das proximas faturas, sem repetir, em ordem. */
    fun nextInvoiceMonths(invoices: List<NextInvoiceDto>): List<String> =
        invoices.map { AttentionRules.invoiceMonthKey(it.invoiceYear, it.invoiceMonth) }.distinct().sorted()

    /**
     * O selo "Fechada" no topo do quadro: so quando todas as proximas faturas fecharam. Com um
     * cartao fechado e outro aberto o topo dizia "Fechada" para o total inteiro; agora mostra
     * quando o aberto fecha, e a linha do fechado leva o selo (`attentionRules.invoicesAllClosed`).
     */
    fun allInvoicesClosed(invoices: List<NextInvoiceDto>): Boolean =
        invoices.isNotEmpty() && invoices.all { it.payable }

    /**
     * O quadro "Próxima fatura": so com alguma proxima fatura (de um cartao ativo). Sem cartao
     * nenhum o quadro dizia "Próxima fatura R$ 0,00", que nao informa nada.
     */
    fun showNextInvoice(invoices: List<NextInvoiceDto>): Boolean = invoices.isNotEmpty()

    // ---- O que nao gravou sozinho (o `waiting` de GET /api/review) ----

    /** Abre o Extrato em Contas, onde o "Não gravou sozinho" fica no alto. */
    const val WAITING_ROUTE = "/lancamentos/extrato?ver=contas"

    /** O tipo do aviso (o icone do sino); nao vem de GET /api/attention. */
    const val WAITING_KIND = "waiting"

    /** O aviso nativo de "Precisa de atenção": [key] muda com a contagem (um movimento novo volta). */
    data class WaitingAttention(val key: String, val count: Int, val title: String)

    /** "1 movimento espera você decidir" / "N movimentos esperam você decidir"; "" sem nenhum. */
    fun waitingText(count: Int): String = when {
        count <= 0 -> ""
        count == 1 -> "1 movimento espera você decidir"
        else -> "$count movimentos esperam você decidir"
    }

    /**
     * A frase do alto do "Não gravou sozinho" no Extrato: neutra, sem dizer por que (cada item diz o
     * dele; "outra moeda sem a cotação do dia" aparecia mesmo com Gravar sozinho desligado).
     */
    fun waitingNotice(count: Int): String = waitingText(count).let { if (it.isEmpty()) it else "$it." }

    /** A chave de dispensa: a mesma da web (lib/attention.js), `aguardando:<contagem>`. */
    fun waitingKey(count: Int): String = "aguardando:$count"

    /**
     * Onde o aviso entra entre os do servidor: logo depois dos vermelhos (tom "danger"), como na web;
     * sem vermelho, no alto. [tones]: o tom de cada aviso, na ordem do servidor.
     */
    fun waitingPosition(tones: List<String>): Int = tones.indexOfLast { it == "danger" } + 1

    /** O aviso de quem espera (o sino sempre o conta); null sem nenhum. */
    fun waitingAttention(count: Int): WaitingAttention? =
        if (count > 0) WaitingAttention(waitingKey(count), count, waitingText(count)) else null

    /** O aviso no Inicio: some quando o X dispensou esta contagem. */
    fun shownWaitingAttention(count: Int, dismissed: List<String>): WaitingAttention? =
        waitingAttention(count)?.takeIf { it.key !in dismissed }

    /** O numero do sino: os avisos do servidor e, com algum movimento esperando, mais um. */
    fun bellCount(attentionCount: Int, waiting: Int): Int = attentionCount + if (waiting > 0) 1 else 0

    /** Acima da media em mais que isto (%) o ritmo fica rosa; ate aqui, ambar. */
    const val PACE_ALARM_PERCENT = 10

    /**
     * O tom do ritmo: abaixo, na media (HomePanelsRules.paceDirection: menos de meio centavo), um
     * pouco acima ou bem acima (mais de [PACE_ALARM_PERCENT]% da media ate o dia). Sem media (zero)
     * nao ha base para o alarme: fica [PaceTone.ABOVE]. Uns reais a mais no dia 3 nao sao alarme.
     */
    fun paceTone(currentToDate: BigDecimal, averageToDate: BigDecimal): PaceTone =
        when (HomePanelsRules.paceDirection(currentToDate, averageToDate)) {
            0 -> PaceTone.ON_AVERAGE
            -1 -> PaceTone.BELOW
            else -> {
                val excess = (currentToDate - averageToDate).multiply(HUNDRED)
                val limit = averageToDate.multiply(BigDecimal(PACE_ALARM_PERCENT))
                if (averageToDate.signum() > 0 && excess > limit) PaceTone.ALARM else PaceTone.ABOVE
            }
        }

    private val HUNDRED = BigDecimal(100)
}
