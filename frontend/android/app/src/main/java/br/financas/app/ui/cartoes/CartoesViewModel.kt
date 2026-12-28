package br.financas.app.ui.cartoes

import android.app.Application
import android.widget.Toast
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import br.financas.app.R
import br.financas.app.core.MoneyInput
import br.financas.app.core.formatDateBR
import br.financas.app.core.getLocalDateString
import br.financas.app.core.moneyInputValue
import br.financas.app.core.parseMoneyInput
import br.financas.app.data.AccountDto
import br.financas.app.data.ApiException
import br.financas.app.data.AppGraph
import br.financas.app.data.AttachmentOwner
import br.financas.app.data.CardInvoiceDto
import br.financas.app.data.CategoryDto
import br.financas.app.data.CcInvoicesDto
import br.financas.app.data.CreditCardDto
import br.financas.app.data.DebitCardDto
import br.financas.app.data.DebitPurchaseDto
import br.financas.app.data.InboxWrite
import br.financas.app.data.InvoiceCardDto
import br.financas.app.data.InvoicePurchaseDto
import br.financas.app.data.Load
import br.financas.app.data.storedTimeLabel
import br.financas.app.rules.CardRules
import br.financas.app.rules.CategoryOption
import br.financas.app.rules.EntryOptions
import br.financas.app.rules.PurchaseRef
import br.financas.app.rules.ShareForm
import br.financas.app.rules.Sharing
import br.financas.app.ui.components.ConfirmRequest
import br.financas.app.ui.components.PrivacyText
import br.financas.app.ui.lancamentos.AttachmentsState
import br.financas.app.ui.lancamentos.EditTarget
import br.financas.app.ui.lancamentos.LancNotice
import br.financas.app.ui.lancamentos.UndoLogic
import br.financas.app.ui.lancamentos.PurchaseEditState
import br.financas.app.ui.lancamentos.normalizedShare
import br.financas.app.ui.lancamentos.writeErrorOf
import br.financas.app.ui.nav.ShellEvents
import br.financas.app.ui.theme.ShellPrefs
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.launch
import java.util.UUID

/** O sheet "Registrar estorno": aberto por uma compra (cartao travado) ou pelo topo. */
data class RefundForm(
    val purchase: InvoicePurchaseDto?,
    val cardId: String,
    val amount: String,
    val description: String,
    val date: String,
    /** Um por abertura do sheet: o POST repetido devolve o mesmo estorno (idempotente). */
    val clientId: String,
    /** O valor que o sheet propos; trocado pela soma das parcelas se o dono nao mexeu. */
    val estimate: String,
)

/** O sheet "De quem é esta compra?": a compra, o total e a divisao atual (null ate carregar). */
data class ShareTarget(val purchase: InvoicePurchaseDto, val start: CardRules.ShareStart?, val form: ShareForm)

/**
 * Cartoes nativo (05-cartoes.md): as faturas de GET /api/cc-invoices (o servidor soma, marca
 * fechada, atrasada e a proxima); estorno, "De quem é?", excluir e comprovantes, tudo so com o
 * servidor. Pagar fatura nao existe no app (dono, 2026-12-03): paga-se no app do banco e o Open
 * Finance registra o pagamento. O saldo e as projecoes ficam so no Extrato.
 */
class CartoesViewModel(application: Application) : AndroidViewModel(application) {

    private val app = application
    private val graph = AppGraph.from(application)
    private val repo = graph.lancamentos

    var data by mutableStateOf<CcInvoicesDto?>(null)
        private set
    var accounts by mutableStateOf<List<AccountDto>>(emptyList())
        private set
    var cards by mutableStateOf<List<CreditCardDto>?>(null)
        private set
    var categories by mutableStateOf<List<CategoryDto>>(emptyList())
        private set
    var hidden by mutableStateOf(ShellPrefs.valuesHidden(application) ?: false)
        private set

    var offline by mutableStateOf(false)
        private set
    var offlineText by mutableStateOf("")
        private set
    var loadError by mutableStateOf("")
        private set
    var actionError by mutableStateOf("")
        private set

    /** A leitura das faturas falhou sem copia nenhuma: a tela oferece "Tentar de novo", nao "sem cartão". */
    var failedEmpty by mutableStateOf(false)
        private set

    /** Sobrescritas do dono (abrir/fechar); sem entrada, so a fatura "Próxima" fica aberta. */
    var toggled by mutableStateOf<Map<String, Boolean>>(emptyMap())
        private set
    var futureOpen by mutableStateOf<Set<String>>(emptySet())
        private set

    var refund by mutableStateOf<RefundForm?>(null)
        private set
    var refundBusy by mutableStateOf(false)
        private set
    var refundError by mutableStateOf("")
        private set

    var share by mutableStateOf<ShareTarget?>(null)
        private set
    var shareBusy by mutableStateOf(false)
        private set
    var shareError by mutableStateOf("")
        private set

    /** O bloco "No débito" aberto/fechado por cartao; sem entrada, aberto so no cartao sem fatura. */
    var debitToggled by mutableStateOf<Map<String, Boolean>>(emptyMap())
        private set

    var confirm by mutableStateOf<ConfirmRequest?>(null)
        private set

    val attachments = AttachmentsState(app, repo, viewModelScope, confirm = { confirm = it }, onChanged = ::refreshAll)
    val edit = PurchaseEditState(app, repo, graph.appScope, isCleared = { cleared }, onSaved = { changed(it) })

    private val _notices = MutableSharedFlow<LancNotice>(extraBufferCapacity = 8)
    val notices: SharedFlow<LancNotice> = _notices.asSharedFlow()

    private var cleared = false

    override fun onCleared() {
        cleared = true
        super.onCleared()
    }

    // ---- O que a tela mostra ----

    /** So os cartoes de credito (041): um so de debito nao tem fatura. */
    val creditCards: List<CreditCardDto> get() = cards.orEmpty().filter { it.creditEnabled }

    val invoiceCards: List<InvoiceCardDto> get() = data?.cards.orEmpty().filter { it.creditEnabled }

    fun invoiceKey(card: InvoiceCardDto, invoice: CardInvoiceDto) = "${card.cardId}|${invoice.key}"

    fun isExpanded(card: InvoiceCardDto, invoice: CardInvoiceDto): Boolean {
        val key = invoiceKey(card, invoice)
        return toggled[key] ?: false // tudo fechado ao abrir a tela (dono, 2026-10-28)
    }

    fun toggle(card: InvoiceCardDto, invoice: CardInvoiceDto) {
        val key = invoiceKey(card, invoice)
        toggled = toggled + (key to !isExpanded(card, invoice))
    }

    fun toggleFuture(cardId: String) {
        futureOpen = if (cardId in futureOpen) futureOpen - cardId else futureOpen + cardId
    }

    fun accountName(id: String?): String? = accounts.firstOrNull { it.id == id }?.name

    val debitCards: List<DebitCardDto> get() = data?.debitCards.orEmpty()

    /** Os cartoes so com compras no debito (sem fatura em aberto): um painel cada. */
    val debitOnlyCards: List<DebitCardDto> get() = CardRules.debitOnlyCards(invoiceCards, debitCards)

    fun isDebitOpen(cardId: String, withoutInvoices: Boolean): Boolean = debitToggled[cardId] ?: false

    fun toggleDebit(cardId: String, withoutInvoices: Boolean) {
        debitToggled = debitToggled + (cardId to !isDebitOpen(cardId, withoutInvoices))
    }

    /** As categorias de despesa, para o sheet de edicao. */
    val expenseCategoryOptions: List<CategoryOption>
        get() = EntryOptions.filterCategoryOptions(EntryOptions.buildCategoryOptions(categories), "EXPENSE")

    // ---- Leituras ----

    fun refreshAll() {
        hidden = ShellPrefs.valuesHidden(app) ?: hidden
        readInvoices()
        readAccounts()
        readCards()
        readCategories()
    }

    private fun readCategories() {
        viewModelScope.launch {
            graph.categories.categories().collect { load ->
                when (load) {
                    is Load.Cached -> if (categories.isEmpty()) categories = load.value
                    is Load.Fresh -> categories = load.value
                    is Load.Failed -> if (categories.isEmpty()) categories = load.cached?.value.orEmpty()
                }
            }
        }
    }

    private fun readInvoices() {
        viewModelScope.launch {
            repo.ccInvoices().collect { load ->
                when (load) {
                    is Load.Cached -> {
                        if (data == null) {
                            data = load.value
                            failedEmpty = false
                        }
                        // Sempre: o aviso de uma releitura sem rede diz a hora desta copia.
                        offlineText = app.getString(R.string.lanc_offline, storedTimeLabel(load.storedAt))
                    }
                    is Load.Fresh -> {
                        data = load.value
                        offline = false
                        loadError = ""
                        failedEmpty = false
                    }
                    is Load.Failed -> {
                        if (data == null) {
                            data = load.cached?.value
                            failedEmpty = load.cached == null
                        }
                        when (val error = load.error) {
                            is ApiException.Network, is ApiException.BadResponse -> {
                                offline = true
                                if (load.cached == null) offlineText = app.getString(R.string.lanc_offline_no_copy)
                            }
                            is ApiException.Unauthorized -> loadError = error.serverMessage ?: app.getString(R.string.data_session_expired)
                            is ApiException.Http -> loadError = error.serverMessage ?: app.getString(R.string.lanc_load_failed)
                        }
                        if (data == null) data = CcInvoicesDto()
                    }
                }
            }
        }
    }

    private fun readAccounts() {
        viewModelScope.launch {
            graph.accounts.accounts(includeArchived = true).collect { load ->
                when (load) {
                    is Load.Cached -> if (accounts.isEmpty()) accounts = load.value
                    is Load.Fresh -> accounts = load.value
                    is Load.Failed -> Unit
                }
            }
        }
    }

    private fun readCards() {
        viewModelScope.launch {
            graph.cards.cards().collect { load ->
                when (load) {
                    is Load.Cached -> if (cards == null) cards = load.value
                    is Load.Fresh -> cards = load.value
                    is Load.Failed -> if (cards == null) cards = load.cached?.value ?: emptyList()
                }
            }
        }
    }

    fun toggleHidden() {
        hidden = !hidden
        ShellPrefs.saveValuesHidden(app, hidden)
    }

    fun dismissActionError() {
        actionError = ""
    }

    fun dismissConfirm() {
        confirm = null
    }

    // ---- Estorno ----

    fun openRefund(purchase: InvoicePurchaseDto?, cardId: String?) {
        val estimate = purchase?.let { moneyInputValue(CardRules.refundPrefillAmount(PurchaseRef(it.amount, it.installmentTotal), emptyList())) }.orEmpty()
        refund = RefundForm(
            purchase = purchase,
            cardId = cardId ?: creditCards.firstOrNull()?.id.orEmpty(),
            amount = estimate,
            description = purchase?.let { "Estorno · ${it.description.orEmpty()}" }.orEmpty(),
            date = getLocalDateString(),
            clientId = UUID.randomUUID().toString(),
            estimate = estimate,
        )
        refundError = ""
        // Parcelada: o total e a soma das parcelas (a primeira leva o centavo da divisao).
        if (purchase != null && purchase.installmentTotal > 1) {
            viewModelScope.launch {
                val result = repo.candidates(purchase.id)
                if (result is InboxWrite.Done) {
                    val total = moneyInputValue(CardRules.refundPrefillAmount(PurchaseRef(purchase.amount, purchase.installmentTotal), result.value))
                    val current = refund
                    if (current != null && current.purchase?.id == purchase.id && current.amount == current.estimate) {
                        refund = current.copy(amount = total, estimate = total)
                    }
                }
            }
        }
    }

    fun dismissRefundError() {
        refundError = ""
    }

    fun dismissShareError() {
        shareError = ""
    }

    fun changeRefund(form: RefundForm) {
        refund = form
    }

    fun closeRefund() {
        if (!refundBusy) refund = null
    }

    fun saveRefund() {
        val form = refund ?: return
        val amount = (parseMoneyInput(form.amount) as? MoneyInput.Amount)?.value
        if (amount == null || amount.signum() <= 0) {
            refundError = app.getString(R.string.cartoes_refund_invalid)
            return
        }
        refundBusy = true
        refundError = ""
        val body = linkedMapOf<String, Any?>(
            "card_id" to form.cardId,
            "amount" to amount,
            "purchase_date" to form.date,
            "description" to form.description.trim(),
        )
        form.purchase?.category?.takeIf { it.isNotEmpty() }?.let { body["category"] = it }
        form.purchase?.id?.let { body["refund_of"] = it }
        body["client_id"] = form.clientId
        graph.appScope.launch {
            val result = repo.createRefund(body)
            refundBusy = false
            val error = writeErrorOf(app, result, R.string.cartoes_refund_failed)
            if (error == null) {
                val created = (result as InboxWrite.Done).value
                refund = null
                changed(PrivacyText.maskAmounts(CardRules.refundNotice(amount, created.invoiceMonth, created.invoiceYear), hidden))
            } else if (cleared) {
                Toast.makeText(app, error, Toast.LENGTH_LONG).show()
            } else {
                refundError = error
            }
        }
    }

    // ---- De quem e ----

    fun openShare(purchase: InvoicePurchaseDto) {
        shareError = ""
        share = ShareTarget(purchase, null, Sharing.shareFormFrom(null))
        viewModelScope.launch {
            when (val result = repo.candidates(purchase.id)) {
                is InboxWrite.Done -> {
                    val start = CardRules.shareStart(result.value)
                    if (share?.purchase?.id == purchase.id) share = ShareTarget(purchase, start, start.form.copy(shareOthersAmount = moneyInputValue(start.form.shareOthersAmount)))
                }
                else -> if (share?.purchase?.id == purchase.id) shareError = writeErrorOf(app, result, R.string.cartoes_share_load_failed).orEmpty()
            }
        }
    }

    fun changeShare(form: ShareForm) {
        share = share?.copy(form = form)
    }

    fun closeShare() {
        if (!shareBusy) share = null
    }

    fun saveShare() {
        val target = share ?: return
        val start = target.start ?: return
        val form = normalizedShare(target.form)
        val message = Sharing.shareFormError(form, start.total)
        if (message.isNotEmpty()) {
            shareError = message
            return
        }
        shareBusy = true
        shareError = ""
        graph.appScope.launch {
            val result = repo.updateShare(target.purchase.id, Sharing.sharePayload(form))
            shareBusy = false
            val error = writeErrorOf(app, result, R.string.cartoes_share_failed)
            if (error == null) {
                share = null
                changed(app.getString(if (form.shareMode.isNullOrEmpty()) R.string.cartoes_share_cleared else R.string.cartoes_share_marked))
            } else if (cleared) {
                Toast.makeText(app, error, Toast.LENGTH_LONG).show()
            } else {
                shareError = error
            }
        }
    }

    fun shareDescription(target: ShareTarget): String {
        val start = target.start ?: return target.purchase.description.orEmpty()
        val total = PrivacyText.money(start.total, hidden)
        val amount = if (start.installments > 1) "$total em ${start.installments} parcelas" else total
        return "${target.purchase.description.orEmpty()} · $amount"
    }

    // ---- Editar categoria e descricao ----

    fun openEdit(purchase: InvoicePurchaseDto, cardName: String) {
        val installment = if (purchase.installmentTotal > 1) " · parcela ${purchase.installmentCurrent}/${purchase.installmentTotal}" else ""
        edit.open(
            EditTarget(
                id = purchase.id,
                debit = false,
                refund = purchase.isRefund,
                subtitle = "$cardName · ${PrivacyText.money(purchase.amount, hidden)}$installment",
                currentDescription = purchase.description,
                currentCategoryId = purchase.categoryId,
                currentCategory = purchase.category,
                installments = purchase.installmentTotal,
                description = purchase.description.orEmpty(),
                categoryId = purchase.categoryId.orEmpty(),
            ),
        )
    }

    fun openDebitEdit(purchase: DebitPurchaseDto, cardName: String) {
        edit.open(
            EditTarget(
                id = purchase.id,
                debit = true,
                refund = false,
                subtitle = "$cardName · ${PrivacyText.money(purchase.amount, hidden)} · ${formatDateBR(purchase.date)}",
                currentDescription = purchase.description,
                currentCategoryId = purchase.categoryId,
                currentCategory = purchase.category,
                installments = 1,
                description = purchase.description.orEmpty(),
                categoryId = purchase.categoryId.orEmpty(),
            ),
        )
    }

    // ---- Excluir e comprovantes ----

    fun askDelete(purchase: InvoicePurchaseDto) {
        val name = purchase.description.orEmpty()
        confirm = if (purchase.isRefund) {
            ConfirmRequest(
                title = app.getString(R.string.cartoes_delete_refund_title, name),
                message = app.getString(R.string.cartoes_delete_refund_message),
                confirmLabel = app.getString(R.string.cartoes_delete_refund_confirm),
            ) { delete(purchase, R.string.cartoes_delete_refund_failed, R.string.cartoes_refund_deleted, R.string.cartoes_refund_restored) }
        } else {
            ConfirmRequest(
                title = app.getString(R.string.cartoes_delete_title, name),
                message = CardRules.deletePurchaseMessage(purchase.installmentsOpen, purchase.installmentsPaid),
                confirmLabel = app.getString(R.string.cartoes_delete_confirm),
            ) { delete(purchase, R.string.cartoes_delete_failed, R.string.cartoes_deleted, R.string.cartoes_restored) }
        }
    }

    private fun delete(purchase: InvoicePurchaseDto, failure: Int, deleted: Int, restored: Int) {
        actionError = ""
        graph.appScope.launch {
            val result = repo.deletePurchaseUndoable(purchase.id)
            val error = writeErrorOf(app, result, failure)
            if (error == null) {
                // Com o undo_id do servidor, o toast leva "Desfazer" (UndoLogic).
                changedWith(UndoLogic.deletedNotice(result, app.getString(deleted), app.getString(restored)))
            } else {
                failed(error)
            }
        }
    }

    /** "Desfazer" no toast: o servidor devolve a compra (as parcelas) e as faturas se releem. */
    fun undoDelete(notice: LancNotice) {
        val undoId = notice.undoId ?: return
        actionError = ""
        graph.appScope.launch {
            val error = writeErrorOf(app, repo.restoreDeleted(undoId), R.string.lanc_undo_failed)
            if (error == null) changed(notice.restoredMessage.ifEmpty { null }) else failed(error)
        }
    }

    private fun failed(error: String) {
        if (cleared) Toast.makeText(app, error, Toast.LENGTH_LONG).show() else actionError = error
    }

    fun openAttachments(purchase: InvoicePurchaseDto) {
        val money = PrivacyText.money(purchase.amount, hidden)
        val amount = if (purchase.installmentTotal > 1) "${purchase.installmentTotal}x de $money" else money
        attachments.open(
            AttachmentOwner.purchase(purchase.id),
            listOf(purchase.description.orEmpty(), formatDateBR(purchase.purchaseDate), amount).joinToString(" · "),
        )
    }

    fun openDebitAttachments(purchase: DebitPurchaseDto) {
        attachments.open(
            AttachmentOwner.transaction(purchase.id),
            listOf(purchase.description.orEmpty(), formatDateBR(purchase.date), PrivacyText.money(purchase.amount, hidden)).joinToString(" · "),
        )
    }

    private fun changed(message: String?) = changedWith(message?.let { LancNotice(it) })

    private fun changedWith(notice: LancNotice?) {
        ShellEvents.emitDataChanged()
        if (notice != null) {
            if (cleared) Toast.makeText(app, notice.message, Toast.LENGTH_SHORT).show() else _notices.tryEmit(notice)
        }
        if (!cleared) refreshAll()
    }
}
