package br.financas.app.ui.home

import android.app.Application
import android.widget.Toast
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import br.financas.app.R
import br.financas.app.core.monthKey
import br.financas.app.data.ApiException
import br.financas.app.data.AppGraph
import br.financas.app.data.AttentionItemDto
import br.financas.app.data.BudgetMonthDto
import br.financas.app.data.HomeDto
import br.financas.app.data.HomePanelsDto
import br.financas.app.data.InboxWrite
import br.financas.app.data.Load
import br.financas.app.outbox.OutboxStore
import br.financas.app.rules.AttentionRules
import br.financas.app.rules.HomeRules
import br.financas.app.rules.OutboxItems
import br.financas.app.rules.PendingItem
import br.financas.app.ui.components.TextLogic
import br.financas.app.ui.nav.ShellEvents
import br.financas.app.ui.theme.ShellPrefs
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** Um toast da tela; [info] = o tom informativo da web (o resto e sucesso). */
data class HomeNotice(val message: String, val info: Boolean = false)

/**
 * O estado do Inicio nativo, o mesmo de pages/Dashboard.jsx: GET /api/home (com os pendentes da
 * fila por cima), GET /api/attention, GET /api/budgets?month= — leituras independentes, uma que
 * falha nao esconde as outras —, as dispensas deste aparelho, o modo privado e a acao "Lançar"
 * (recorrencias), que roda no escopo do app (AppGraph.appScope): um pedido ja enviado termina e
 * avisa mesmo com a tela fechada. Fatura nao se paga aqui (dono 2026-12-03): so no app do banco.
 */
class HomeViewModel(application: Application) : AndroidViewModel(application) {

    private val app: Application = application
    private val graph = AppGraph.from(application)
    private val repo = graph.home
    private val dismissals = AttentionDismissals(application)

    /** A ultima resposta de /api/home (null ate a primeira chegar: o esqueleto). */
    var home by mutableStateOf<HomeDto?>(null)
        private set

    /** Os itens da fila nativa do usuario da sessao (os que mexem no saldo entram por cima). */
    var pending by mutableStateOf<List<PendingItem>>(emptyList())
        private set

    var attention by mutableStateOf<List<AttentionItemDto>>(emptyList())
        private set

    var budget by mutableStateOf<BudgetMonthDto?>(null)
        private set

    /** Categorias, ritmo, proximas faturas e parcelamentos (GET /api/home/panels); null ate chegar. */
    var panels by mutableStateOf<HomePanelsDto?>(null)
        private set

    var dismissed by mutableStateOf<List<String>>(emptyList())
        private set

    /** Quantos movimentos nao gravaram sozinhos (o `waiting` de GET /api/review): esperam no Extrato. */
    var waiting by mutableStateOf(0)
        private set

    var hidden by mutableStateOf(false)
        private set


    /** O erro da leitura de /api/home; uma leitura nova que chega o limpa. */
    var loadError by mutableStateOf("")
        private set

    /**
     * O erro (ou o aviso de bloqueadas) da acao "Lançar". Fica ate a proxima acao —
     * uma releitura nunca o apaga (na web o mesmo estado so muda no erro seguinte).
     */
    var actionError by mutableStateOf("")
        private set

    /** O detalhe da caixa "Movimentações indisponíveis no momento.", se houver. */
    val dataError: String get() = HomeLogic.bannerDetail(actionError, loadError)

    /** A ultima leitura de /api/home nao chegou ao servidor: o que se ve e a copia guardada. */
    var offline by mutableStateOf(false)
        private set

    /** Quando a copia mostrada foi guardada ("atualizado às HH:MM"); null = do servidor. */
    var cachedAt by mutableStateOf<Long?>(null)
        private set

    var refreshing by mutableStateOf(false)
        private set

    /** /api/home falhou sem nada na tela nem no disco: o Inicio oferece "Tentar de novo" no lugar dos R$ 0,00. */
    var failedEmpty by mutableStateOf(false)
        private set

    var sessionExpired by mutableStateOf(false)
        private set

    var runningRecurring by mutableStateOf(false)
        private set

    var bellOpen by mutableStateOf(false)
        private set

    private val _notices = MutableSharedFlow<HomeNotice>(extraBufferCapacity = 8)

    /** Os toasts da tela (o toast() da web). */
    val notices: SharedFlow<HomeNotice> = _notices.asSharedFlow()

    private var homeJob: Job? = null
    private var pullJob: Job? = null
    private var cleared = false

    /** O Inicio com os pendentes por cima; null ate a primeira resposta. */
    val view: HomeView? get() = home?.let { HomeLogic.view(it, pending) }

    /** Os avisos que este aparelho nao dispensou (o sino mostra todos). */
    val shownAttention: List<AttentionItemDto>
        get() = AttentionRules.undismissedItems(attention, dismissed) { it.key }

    /** O aviso "N movimentos esperam você decidir" no Inicio (null sem nenhum, ou dispensado). */
    val shownWaiting: HomeLogic.WaitingAttention? get() = HomeLogic.shownWaitingAttention(waiting, dismissed)

    /** O numero do sino: os avisos do servidor e o dos movimentos que esperam. */
    val bellCount: Int get() = HomeLogic.bellCount(attention.size, waiting)

    val pendingInBalance: Int get() = HomeLogic.pendingInBalance(pending)

    init {
        dismissed = dismissals.load()
        hidden = ShellPrefs.valuesHidden(app) ?: false
    }

    override fun onCleared() {
        cleared = true
        super.onCleared()
    }

    /** Tudo de novo: ao abrir, ao voltar para a tela e depois de uma escrita. */
    fun refreshAll() {
        // A web pode ter trocado o olho ou dispensado algo enquanto a tela estava fechada.
        hidden = ShellPrefs.valuesHidden(app) ?: hidden
        readHome()
        readAttention()
        readWaiting()
        readBudget()
        readPanels()
        readPending()
    }

    /**
     * Puxar para atualizar: rele tudo na hora e pede ao servidor o que a Pluggy ja trouxe do banco
     * (POST /api/open-finance/refresh); se entrou algo, rele de novo. O giro e deste pedido, nao de
     * uma leitura: a leitura do RESUMED que esta releitura cancela nao o apaga antes da hora (o gesto
     * parecia nao fazer nada, dono 2026-11-26).
     */
    fun pullRefresh() {
        if (pullJob?.isActive == true) return
        refreshing = true
        pullJob = viewModelScope.launch {
            try {
                refreshAll()
                val banks = withTimeoutOrNull(BANK_REFRESH_TIMEOUT_MS) { repo.refreshBanks() }
                if (banks is InboxWrite.Done && banks.value > 0 && !cleared) refreshAll()
                homeJob?.join()
            } finally {
                refreshing = false
            }
        }
    }

    private fun readHome() {
        homeJob?.cancel()
        homeJob = viewModelScope.launch {
            repo.home().collect { load ->
                when (load) {
                    is Load.Cached -> if (home == null || failedEmpty) {
                        home = load.value
                        cachedAt = load.storedAt
                        failedEmpty = false
                    }
                    is Load.Fresh -> {
                        home = load.value
                        failedEmpty = false
                        cachedAt = null
                        offline = false
                        sessionExpired = false
                        loadError = ""
                    }
                    is Load.Failed -> homeFailed(load)
                }
            }
        }
    }

    private fun homeFailed(load: Load.Failed<HomeDto>) {
        val hadData = home != null
        // Sem nada na tela nem no disco: o Inicio vazio (R$ 0,00) com a caixa de erro, como a web.
        if (!hadData && load.cached == null) {
            home = HomeDto()
            failedEmpty = true
        }
        when (val cause = load.error) {
            is ApiException.Network, is ApiException.BadResponse -> {
                offline = true
                // O que se ve e a copia da ultima leitura: o aviso diz a hora dela.
                cachedAt = load.cached?.storedAt ?: cachedAt
                if (!hadData && load.cached == null) loadError = app.getString(R.string.data_offline)
            }
            is ApiException.Unauthorized -> expire(cause.serverMessage)
            is ApiException.Http ->
                if (cause.status in 300..399) {
                    offline = true
                    cachedAt = load.cached?.storedAt ?: cachedAt
                } else {
                    loadError = cause.serverMessage ?: app.getString(R.string.home_load_failed)
                }
        }
    }

    private fun readAttention() {
        viewModelScope.launch {
            repo.attention().collect { load ->
                when (load) {
                    is Load.Cached -> if (attention.isEmpty()) attention = load.value.items
                    is Load.Fresh -> attention = load.value.items
                    is Load.Failed -> Unit
                }
            }
        }
    }

    private fun readWaiting() {
        viewModelScope.launch {
            graph.review.queue().collect { load ->
                when (load) {
                    is Load.Cached -> if (waiting == 0) waiting = load.value.waiting
                    is Load.Fresh -> waiting = load.value.waiting
                    // Sem rede fica o que havia; um servidor antigo (sem a rota), nenhum.
                    is Load.Failed -> if (load.error !is ApiException.Network && load.cached == null) waiting = 0
                }
            }
        }
    }

    private fun readBudget() {
        viewModelScope.launch {
            repo.budget(monthKey()).collect { load ->
                when (load) {
                    is Load.Cached -> if (budget == null) budget = load.value
                    is Load.Fresh -> budget = load.value
                    is Load.Failed -> Unit
                }
            }
        }
    }

    private fun readPanels() {
        viewModelScope.launch {
            repo.panels().collect { load ->
                when (load) {
                    is Load.Cached -> if (panels == null) panels = load.value
                    is Load.Fresh -> panels = load.value
                    is Load.Failed -> Unit
                }
            }
        }
    }

    /** A fila nativa (OutboxStore), so os itens do usuario da sessao, como useOutbox() na web. */
    fun readPending() {
        viewModelScope.launch {
            pending = withContext(Dispatchers.IO) {
                val texts = OutboxStore.get(app).all().map { it.toString() }
                OutboxItems.forUser(texts, graph.sessionUserId())
            }
        }
    }


    private fun expire(message: String?) {
        sessionExpired = true
        loadError = message ?: app.getString(R.string.data_session_expired)
    }

    // ---- O olho ----

    /** Troca o modo privado: a tela redesenha so os valores; a web le ao voltar (ShellPrefs). */
    fun toggleHidden() {
        hidden = !hidden
        ShellPrefs.saveValuesHidden(app, hidden)
    }

    // ---- Precisa de atencao ----

    /** O X: dispensa neste aparelho os avisos que estao na tela; o sino continua com eles. */
    fun dismissShown() {
        val keys = shownAttention.map { it.key } + listOfNotNull(shownWaiting?.key)
        if (keys.isEmpty()) return
        dismissed = dismissals.add(dismissed, keys)
        notice(HomeNotice(app.getString(R.string.home_attention_dismissed), info = true))
    }

    fun openBell() {
        bellOpen = true
    }

    fun closeBell() {
        bellOpen = false
    }

    // ---- Lancar recorrencias ----

    fun runRecurring() {
        if (runningRecurring) return
        runningRecurring = true
        actionError = ""
        graph.appScope.launch {
            when (val result = repo.runRecurring()) {
                is InboxWrite.Done -> {
                    val created = result.value.created
                    val text = if (created > 0) {
                        app.getString(TextLogic.pickPlural(created, R.string.home_recurring_created_one, R.string.home_recurring_created_other), created)
                    } else {
                        app.getString(R.string.home_recurring_none)
                    }
                    notice(HomeNotice(text, info = created <= 0))
                    val blocked = HomeRules.blockedRecurringMessage(result.value.blocked.map { it.rule })
                    if (blocked.isNotEmpty()) fail(blocked)
                    ShellEvents.emitDataChanged()
                    if (!cleared) refreshAll()
                }
                is InboxWrite.Offline -> fail(app.getString(R.string.home_offline_action))
                is InboxWrite.SessionExpired -> {
                    sessionExpired = true
                    fail(result.message ?: app.getString(R.string.data_session_expired))
                }
                is InboxWrite.Conflict -> fail(result.message ?: app.getString(R.string.home_recurring_failed))
                is InboxWrite.Refused -> fail(result.message ?: app.getString(R.string.home_recurring_failed))
            }
            runningRecurring = false
        }
    }

    private fun notice(notice: HomeNotice) {
        if (cleared) Toast.makeText(app, notice.message, Toast.LENGTH_SHORT).show() else _notices.tryEmit(notice)
    }

    private fun fail(message: String) {
        if (cleared) Toast.makeText(app, message, Toast.LENGTH_LONG).show() else actionError = message
    }
}

/**
 * Quanto o giro do puxar espera o servidor ler a Pluggy. Passou, a tela fica com o que ja releu; o
 * pull segue no servidor e aparece na proxima leitura.
 */
private const val BANK_REFRESH_TIMEOUT_MS = 30_000L
