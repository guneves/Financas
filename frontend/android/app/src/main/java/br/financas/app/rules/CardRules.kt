// Porte: mudou um, muda o outro, com um teste de cada lado.
// Par: frontend/src/lib/cardPurchase.js (purchaseInstallments, refundPrefillAmount; testes em
// cardPurchase.test.js), formatInvoiceLabel de pages/lancamentos/helpers.js e as regras inline de
// pages/lancamentos/Cartoes.jsx (getInvoiceStatus, invoiceHint, os textos de
// excluir), CardRefundSheet.jsx (a mensagem do estorno) e CardShareSheet.jsx (o total e a divisao
// atual, em centavos), lib/cardPurchaseEdit.js (purchaseEditPayload) e lib/cardGroups.js (os
// cartoes so com debito). Aqui: CardRulesTest.kt. As faturas, o total, "Próxima", fechada/paga e
// atrasada vem prontos de GET /api/cc-invoices: nada disso e calculado aqui.
// Puro: nada de Android nem de Compose, roda nos testes de JVM.
package br.financas.app.rules

import br.financas.app.core.formatCurrency
import br.financas.app.core.formatDateBR
import br.financas.app.data.CardInvoiceDto
import br.financas.app.data.DebitCardDto
import br.financas.app.data.InvoiceCardDto
import br.financas.app.data.NextInvoiceDto
import br.financas.app.data.PurchaseInstallmentDto
import java.math.BigDecimal
import java.math.BigInteger

/** O selo de uma fatura que nao e futura. */
enum class InvoiceStatus { CREDIT, PAST_DUE, CLOSED, OPEN }

/** A compra como os sheets a leem: o valor desta parcela e quantas parcelas tem. */
data class PurchaseRef(val amount: BigDecimal, val installmentTotal: Int = 1)

object CardRules {

    private fun toCents(value: BigDecimal?): BigInteger = Sharing.toCents(value ?: BigDecimal.ZERO)

    private fun fromCents(cents: BigInteger): BigDecimal = BigDecimal(cents).movePointLeft(2)

    private fun installmentCount(info: String?): Int {
        val total = info.orEmpty().split("/").getOrNull(1)?.trim()?.toIntOrNull()
        return if (total != null && total > 0) total else 1
    }

    /**
     * As parcelas desta compra entre as candidatas: a 1 centavo do valor desta parcela e com a
     * mesma quantidade de parcelas (uma linha antiga sem client_id cai na chave antiga).
     */
    fun purchaseInstallments(candidates: List<PurchaseInstallmentDto>?, purchase: PurchaseRef): List<PurchaseInstallmentDto> {
        val purchaseCents = toCents(purchase.amount)
        val total = purchase.installmentTotal.takeIf { it > 0 } ?: 1
        return candidates.orEmpty().filter { item ->
            (toCents(item.amount) - purchaseCents).abs() <= BigInteger.ONE && installmentCount(item.installmentInfo) == total
        }
    }

    /** O estorno comeca pelo total da compra: a soma das parcelas, em centavos; sem elas, a estimativa. */
    fun refundPrefillAmount(purchase: PurchaseRef, candidates: List<PurchaseInstallmentDto>?): BigDecimal {
        val found = purchaseInstallments(candidates, purchase)
        val cents = if (found.isNotEmpty()) {
            found.fold(BigInteger.ZERO) { sum, item -> sum + toCents(item.amount) }
        } else {
            toCents(purchase.amount) * BigInteger.valueOf((purchase.installmentTotal.takeIf { it > 0 } ?: 1).toLong())
        }
        return fromCents(cents)
    }

    /** "MM/AAAA". */
    fun formatInvoiceLabel(month: Int, year: Int): String = "${month.toString().padStart(2, '0')}/$year"

    /** O selo: credito (total < 0), em atraso (depois do vencimento), fechada ou aberta. */
    fun invoiceStatus(invoice: CardInvoiceDto): InvoiceStatus = when {
        invoice.total.signum() < 0 -> InvoiceStatus.CREDIT
        invoice.pastDue -> InvoiceStatus.PAST_DUE
        invoice.closed -> InvoiceStatus.CLOSED
        else -> InvoiceStatus.OPEN
    }

    /** O aviso de quem paga a fatura do app do banco (o app nao paga fatura; dono, 2026-12-03). */
    const val PAY_AT_BANK = "Pague pelo app do banco — o Open Finance registra o pagamento."

    const val COVERED = "Coberta pelo crédito do estorno"

    /**
     * O que falta pagar de uma fatura, o valor em destaque nela: o total menos o credito que veio das
     * anteriores (payment_total), nunca menos que zero. Uma em credito mostra o credito.
     */
    fun toPay(total: BigDecimal, paymentTotal: BigDecimal?): BigDecimal =
        if (paymentTotal == null || total.signum() <= 0 || paymentTotal >= total) total else paymentTotal.max(BigDecimal.ZERO)

    /** O credito de um estorno cobre a fatura inteira: nada a pagar nem a debitar. */
    fun covered(total: BigDecimal, paymentTotal: BigDecimal?): Boolean =
        total.signum() >= 0 && paymentTotal != null && paymentTotal.signum() <= 0

    /** O total das proximas faturas do Inicio: a soma do que cada linha mostra. */
    fun nextInvoicesToPay(invoices: List<NextInvoiceDto>, total: BigDecimal): BigDecimal =
        invoices.fold(total) { sum, item -> sum - item.total + toPay(item.total, item.paymentTotal) }

    /**
     * Uma linha sob a fatura (invoiceHint da web): o credito, o fechamento, o debito automatico ou,
     * numa fechada sem ele, que se paga pelo banco; null sem nada a dizer.
     */
    fun invoiceHint(invoice: CardInvoiceDto, autopayAccountId: String?): String? {
        if (invoice.total.signum() < 0) return "O crédito do estorno abate a próxima fatura"
        if (covered(invoice.total, invoice.paymentTotal)) return COVERED
        if (!invoice.closed) return invoice.closingDate?.takeIf { it.isNotEmpty() }?.let { "Fecha em ${formatDateBR(it)}" }
        val autopay = invoice.autopay ?: !autopayAccountId.isNullOrEmpty()
        if (autopay && !invoice.dueDate.isNullOrEmpty()) {
            // Venceu e nao saiu: faltou saldo na conta do debito.
            if (invoice.pastDue) return "Débito automático sem saldo"
            return "Débito automático em ${formatDateBR(invoice.dueDate)}"
        }
        return PAY_AT_BANK
    }

    /** A fatura marcada "Próxima" pelo servidor e o cartao dela; null sem nenhuma. */
    fun nearest(cards: List<InvoiceCardDto>): Pair<InvoiceCardDto, CardInvoiceDto>? {
        for (card in cards) {
            val invoice = card.invoices.firstOrNull { it.nearest }
            if (invoice != null) return card to invoice
        }
        return null
    }

    /** A descricao do cabecalho de Cartoes. */
    fun headerDescription(cards: List<InvoiceCardDto>, openTotal: BigDecimal): String {
        val (card, invoice) = nearest(cards) ?: return "Faturas em aberto por cartão."
        return "Próxima fatura: ${card.cardName} ${formatInvoiceLabel(invoice.invoiceMonth, invoice.invoiceYear)} · " +
            "${formatCurrency(toPay(invoice.total, invoice.paymentTotal))} · ${formatCurrency(openTotal)} em aberto nos cartões"
    }

    /** "Fecha dia N · vence dia M" (+ " · débito automático em <conta>"). */
    fun cardSubtitle(card: InvoiceCardDto, autopayAccountName: String?): String {
        val base = "Fecha dia ${card.closingDay ?: "-"} · vence dia ${card.dueDay ?: "-"}"
        return if (!card.autopayAccountId.isNullOrEmpty()) "$base · débito automático em ${autopayAccountName ?: "—"}" else base
    }

    /** O rotulo das faturas futuras dobradas: "Fatura seguinte" / "Próximas N faturas". */
    fun futureLabel(future: List<CardInvoiceDto>): String =
        if (future.size == 1) "Fatura seguinte" else "Próximas ${future.size} faturas"

    /** A soma das faturas futuras (os totais do servidor), em centavos. */
    fun futureTotal(future: List<CardInvoiceDto>): BigDecimal =
        fromCents(future.fold(BigInteger.ZERO) { sum, item -> sum + toCents(item.total) })

    /** O texto da confirmacao de excluir uma compra: as abertas saem, as pagas ficam. */
    fun deletePurchaseMessage(openCount: Int, paidCount: Int): String {
        if (paidCount <= 0) return "Todas as parcelas dela saem das faturas."
        val openText = if (openCount == 1) "A parcela em aberto sai da fatura." else "As $openCount parcelas em aberto saem das faturas."
        val paidText = if (paidCount == 1) {
            "A parcela já paga fica: saiu com o pagamento da fatura. Para tirá-la também, desfaça esse pagamento no Extrato."
        } else {
            "As $paidCount parcelas já pagas ficam: saíram com o pagamento das faturas. Para tirá-las também, desfaça esses pagamentos no Extrato."
        }
        return "$openText $paidText"
    }

    /** "Excluir compra e parcelas" numa parcelada. */
    fun deletePurchaseLabel(installmentTotal: Int): String =
        if (installmentTotal > 1) "Excluir compra e parcelas" else "Excluir compra"

    /** O toast do estorno: "Estorno de R$ X lançado na fatura MM/AAAA." */
    fun refundNotice(amount: BigDecimal, invoiceMonth: Int?, invoiceYear: Int?): String {
        val invoice = if (invoiceMonth != null && invoiceYear != null) " na fatura ${formatInvoiceLabel(invoiceMonth, invoiceYear)}" else ""
        return "Estorno de ${formatCurrency(amount)} lançado$invoice."
    }

    /** O total da compra inteira e a divisao atual, para "De quem é?" (somas em centavos). */
    data class ShareStart(val total: BigDecimal, val form: ShareForm, val installments: Int)

    fun shareStart(rows: List<PurchaseInstallmentDto>): ShareStart {
        val total = fromCents(rows.fold(BigInteger.ZERO) { sum, row -> sum + toCents(row.amount) })
        val first = rows.firstOrNull { !it.shareMode.isNullOrEmpty() } ?: rows.firstOrNull()
        val othersTotal = fromCents(
            rows.fold(BigInteger.ZERO) { sum, row ->
                sum + toCents(Sharing.othersAmount(SharedRow(row.amount, row.shareMode, row.sharePerson, row.shareOthersAmount)))
            },
        )
        val item = first?.let {
            ShareItem(it.shareMode, it.sharePerson, if (it.shareMode == Sharing.SPLIT) othersTotal else it.shareOthersAmount)
        }
        return ShareStart(total, Sharing.shareFormFrom(item), rows.size)
    }

    /** A edicao de uma compra: so o que mudou (`payload` null = nada) ou o erro. */
    data class EditResult(val payload: Map<String, Any?>?, val error: String?)

    fun purchaseEditPayload(currentDescription: String?, currentCategoryId: String?, description: String, categoryId: String): EditResult {
        val text = description.trim()
        if (text.isEmpty()) return EditResult(null, "Informe a descrição da compra.")
        if (text.length > 500) return EditResult(null, "A descrição pode ter até 500 caracteres.")
        val payload = linkedMapOf<String, Any?>()
        if (text != currentDescription.orEmpty().trim()) payload["description"] = text
        if (categoryId.isNotEmpty() && categoryId != currentCategoryId.orEmpty()) payload["category_id"] = categoryId
        return EditResult(payload.takeIf { it.isNotEmpty() }, null)
    }

    /** As compras no debito de um cartao com fatura em aberto (o bloco "No débito" do painel dele). */
    fun debitOf(card: InvoiceCardDto, debitCards: List<DebitCardDto>): DebitCardDto? =
        debitCards.firstOrNull { it.cardId == card.cardId }

    /** Os cartoes sem fatura em aberto e com compra no debito: um painel cada, depois dos outros. */
    fun debitOnlyCards(invoiceCards: List<InvoiceCardDto>, debitCards: List<DebitCardDto>): List<DebitCardDto> {
        val withInvoices = invoiceCards.map { it.cardId }.toSet()
        return debitCards.filter { it.cardId !in withInvoices && it.purchases.isNotEmpty() }
    }

    /** "Débito · sai de Flash" (so debito) ou "Nenhuma fatura em aberto". */
    fun debitCardSubtitle(card: DebitCardDto): String =
        if (card.creditEnabled) "Nenhuma fatura em aberto" else "Débito · sai de ${card.accountName ?: "—"}"

    /** "No débito · sai de Conta BTG · 2 compras". */
    fun debitSectionLabel(card: DebitCardDto): String {
        val count = if (card.purchases.size == 1) "1 compra" else "${card.purchases.size} compras"
        return "No débito · sai de ${card.accountName ?: "—"} · $count"
    }
}
