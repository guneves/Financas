package br.financas.app.ui.home

import br.financas.app.data.AccountDto
import br.financas.app.data.ApiJson
import br.financas.app.data.HomeDto
import br.financas.app.data.HomeMonthDto
import br.financas.app.data.HomeSummaryDto
import br.financas.app.data.NextInvoiceDto
import br.financas.app.rules.PendingItem
import br.financas.app.rules.PendingPayload
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.math.BigDecimal

class HomeLogicTest {
    private fun money(text: String) = BigDecimal(text)

    private val nbsp = " "

    private val home = HomeDto(
        month = "2026-10",
        consolidatedBalance = money("1500"),
        accounts = listOf(
            AccountDto(id = "main", name = "Itaú", type = "CHECKING", isDefault = true, balance = money("1000"), balanceBrl = money("1000")),
            AccountDto(id = "save", name = "Poupança", type = "SAVINGS", balance = money("500"), balanceBrl = money("500")),
            AccountDto(id = "corr", name = "Corretora", type = "BROKERAGE", balance = money("9000"), balanceBrl = money("9000")),
            AccountDto(id = "old", name = "Antiga", archivedAt = "2026-01-01", balance = money("0"), balanceBrl = money("0")),
            AccountDto(id = "usd", name = "Wise", currency = "USD", balance = money("10"), balanceBrl = null),
        ),
        summary = HomeSummaryDto(income = money("3000"), expense = money("1000"), result = money("2000")),
        flow = listOf(
            HomeMonthDto("2026-09", income = money("2000"), balance = money("1200")),
            HomeMonthDto("2026-10", income = money("3000"), expense = money("1000"), net = money("2000"), balance = money("1500")),
        ),
    )

    private fun expense(amount: String, account: String = "main", status: String = "pending") = PendingItem(
        clientId = "c-$amount",
        kind = "EXPENSE",
        status = status,
        payload = PendingPayload(amount = money(amount), accountId = account, date = "2026-10-12"),
    )

    @Test
    fun withoutPendingItemsTheServerNumbersStay() {
        val view = HomeLogic.view(home, emptyList())
        assertEquals(0, money("1500").compareTo(view.consolidatedBalance))
        assertFalse(view.estimated)
        assertEquals(5, view.accounts.size)
    }

    @Test
    fun aPendingExpenseLowersItsAccountTheBalanceAndTheMonth() {
        val view = HomeLogic.view(home, listOf(expense("100")))
        assertTrue(view.estimated)
        assertEquals(0, money("1400").compareTo(view.consolidatedBalance))
        val main = view.accounts.first { it.id == "main" }
        assertEquals(0, money("900").compareTo(main.balanceBrl))
        assertTrue(main.estimated)
        assertEquals(0, money("1100").compareTo(view.summary.expense))
        assertEquals(0, money("1400").compareTo(view.flow.last().balance))
        // Um recusado nao conta.
        assertFalse(HomeLogic.view(home, listOf(expense("100", status = "needs_attention"))).estimated)
        assertEquals(1, HomeLogic.pendingInBalance(listOf(expense("1"), expense("2", status = "needs_attention"))))
        // Operacao e provento na fila nao fazem do saldo uma estimativa.
        assertEquals(1, HomeLogic.pendingInBalance(listOf(expense("3"), expense("4").copy(kind = "INVESTMENT"), expense("5").copy(kind = "PROCEED"))))
    }

    @Test
    fun theStripHasTheActiveBankingAccountsOnly() {
        val view = HomeLogic.view(home, emptyList())
        // A Conta global fica fora do "Saldo em conta" e do sheet de pagamento (2026-10-30).
        assertEquals(listOf("main", "save"), HomeLogic.stripAccounts(view.accounts).map { it.id })
        assertEquals(listOf("main", "save", "corr"), HomeLogic.activeAccounts(view.accounts).map { it.id })
        assertTrue(HomeLogic.hasGlobalAccount(view.accounts))
        assertFalse(HomeLogic.hasGlobalAccount(view.accounts.filter { !it.isGlobal }))
        // Sem cambio hoje: null ("sem câmbio hoje").
        assertNull(view.accounts.first { it.id == "usd" }.balanceBrl)
    }

    private fun invoice(card: String, month: Int, payable: Boolean, total: String) = NextInvoiceDto(
        cardId = card, cardName = card, invoiceMonth = month, invoiceYear = 2026, payable = payable, closed = payable, total = money(total),
    )

    @Test
    fun theNextInvoicesGiveTheMonths() {
        val invoices = listOf(invoice("nu", 11, true, "300"), invoice("itau", 12, false, "200"), invoice("bb", 11, true, "50.5"))
        assertEquals(listOf("2026-11", "2026-12"), HomeLogic.nextInvoiceMonths(invoices))
    }

    @Test
    fun theHomeResponseIsReadWithExactMoney() {
        val json = """
            {"today":"2026-10-20","month":"2026-10","consolidated_balance":1234.56,
             "accounts":[{"id":"a","name":"Itaú","type":"CHECKING","is_default":true,"balance":1234.56,"balance_brl":1234.56}],
             "summary":{"income":0.1,"expense":0.2,"result":-0.1,"invested":0,"redeemed":0,"investment_net":0,
                        "others_paid":0,"others_received":0,"others_net":0},
             "flow":[{"month":"2026-10","income":0.1,"expense":0.2,"invested":0,"redeemed":0,"others_paid":0,
                      "others_received":0,"net":-0.1,"balance":1234.56}],
             "next_invoices":[{"card_id":"nu","card_name":"Nubank","invoice_month":11,"invoice_year":2026,
                               "due_date":"2026-11-10","closing_date":"2026-11-03","closed":false,"payable":false,
                               "total":99.9,"item_count":2}],
             "next_invoices_total":99.9,"next_closing_date":"2026-11-03","novo_campo":1}
        """.trimIndent()
        val home = ApiJson.decodeFromString(HomeDto.serializer(), json)
        assertEquals(BigDecimal("0.1"), home.summary.income)
        assertEquals(BigDecimal("1234.56"), home.consolidatedBalance)
        assertEquals("2026-11-03", home.nextClosingDate)
        assertEquals(11, home.nextInvoices.single().invoiceMonth)
        assertFalse(home.nextInvoices.single().payable)
        assertEquals(BigDecimal("-0.1"), home.flow.single().net)
    }

    @Test
    fun theDismissedKeysSurviveAsJson() {
        val keys = listOf("fatura-vencida:nu|2026-10", "recorrencias:3@x2")
        assertEquals(keys, AttentionDismissals.decode(AttentionDismissals.encode(keys)))
        assertEquals(listOf("a"), AttentionDismissals.decode("""["a", 3, null]"""))
        assertTrue(AttentionDismissals.decode("quebrado").isEmpty())
        assertTrue(AttentionDismissals.decode(null).isEmpty())
    }

    @Test
    fun anActionMessageOutlivesARefetch() {
        // "Lançar" com recorrencia bloqueada: a releitura limpa so o erro da leitura.
        assertEquals("bloqueada", HomeLogic.bannerDetail("bloqueada", ""))
        assertEquals("bloqueada", HomeLogic.bannerDetail("bloqueada", "falhou a leitura"))
        assertEquals("falhou a leitura", HomeLogic.bannerDetail("", "falhou a leitura"))
        assertEquals("", HomeLogic.bannerDetail("", ""))
    }

    @Test
    fun theTileSaysClosedOnlyWhenEveryInvoiceClosed() {
        // BB fechou dia 26, o BTG fecha dia 1: o total do quadro ainda nao esta todo fechado.
        assertFalse(HomeLogic.allInvoicesClosed(listOf(invoice("btg", 12, false, "727.63"), invoice("bb", 12, true, "550"))))
        assertTrue(HomeLogic.allInvoicesClosed(listOf(invoice("btg", 12, true, "727.63"), invoice("bb", 12, true, "550"))))
        assertFalse(HomeLogic.allInvoicesClosed(listOf(invoice("btg", 12, false, "727.63"))))
        assertFalse(HomeLogic.allInvoicesClosed(emptyList()))
    }

    @Test
    fun theNextInvoiceTileNeedsAnInvoice() {
        // Sem cartao (nenhuma proxima fatura): nada de "Próxima fatura R$ 0,00".
        assertFalse(HomeLogic.showNextInvoice(emptyList()))
        assertTrue(HomeLogic.showNextInvoice(listOf(invoice("btg", 12, false, "0"))))
    }

    @Test
    fun theWaitingMovementsAreAnAttentionItem() {
        assertNull(HomeLogic.waitingAttention(0))
        assertNull(HomeLogic.waitingAttention(-1))
        assertEquals("", HomeLogic.waitingText(0))
        assertEquals("1 movimento espera você decidir", HomeLogic.waitingText(1))
        assertEquals("4 movimentos esperam você decidir", HomeLogic.waitingText(4))
        val four = HomeLogic.waitingAttention(4)!!
        assertEquals(4, four.count)
        assertEquals("4 movimentos esperam você decidir", four.title)
        assertEquals(HomeLogic.waitingKey(4), four.key)
        // A chave muda com a contagem: dispensado com 4, volta quando chega o quinto.
        assertTrue(HomeLogic.waitingKey(4) != HomeLogic.waitingKey(5))
        assertNull(HomeLogic.shownWaitingAttention(4, listOf("x", HomeLogic.waitingKey(4))))
        assertEquals(5, HomeLogic.shownWaitingAttention(5, listOf(HomeLogic.waitingKey(4)))?.count)
        assertNull(HomeLogic.shownWaitingAttention(0, emptyList()))
        // O sino conta o aviso (um, nao um por movimento), dispensado ou nao.
        assertEquals(2, HomeLogic.bellCount(1, 4))
        assertEquals(1, HomeLogic.bellCount(1, 0))
        assertEquals(1, HomeLogic.bellCount(0, 1))
        assertEquals("/lancamentos/extrato?ver=contas", HomeLogic.WAITING_ROUTE)
        // A chave e a da web; o aviso entra depois dos vermelhos.
        assertEquals("aguardando:4", HomeLogic.waitingKey(4))
        assertEquals(0, HomeLogic.waitingPosition(emptyList()))
        assertEquals(0, HomeLogic.waitingPosition(listOf("warning", "info")))
        assertEquals(2, HomeLogic.waitingPosition(listOf("danger", "danger", "warning")))
        assertEquals(1, HomeLogic.waitingPosition(listOf("danger")))
        // O alto do "Não gravou sozinho": neutro, sem culpar a cotação do dia.
        assertEquals("", HomeLogic.waitingNotice(0))
        assertEquals("1 movimento espera você decidir.", HomeLogic.waitingNotice(1))
        assertEquals("3 movimentos esperam você decidir.", HomeLogic.waitingNotice(3))
        assertFalse(HomeLogic.waitingNotice(3).contains("cotação"))
    }

    @Test
    fun thePaceIsRoseOnlyWellAboveTheAverage() {
        // O caso da tela: R$ 18,07 acima de R$ 414,14 no dia 3 (4,4%) e ambar, nao rosa.
        assertEquals(PaceTone.ABOVE, HomeLogic.paceTone(money("432.21"), money("414.14")))
        // 10% exatos ainda e ambar; passou de 10%, rosa.
        assertEquals(PaceTone.ABOVE, HomeLogic.paceTone(money("110"), money("100")))
        assertEquals(PaceTone.ALARM, HomeLogic.paceTone(money("110.01"), money("100")))
        // Abaixo e na media (menos de meio centavo).
        assertEquals(PaceTone.BELOW, HomeLogic.paceTone(money("90"), money("100")))
        assertEquals(PaceTone.ON_AVERAGE, HomeLogic.paceTone(money("100.004"), money("100")))
        assertEquals(PaceTone.ON_AVERAGE, HomeLogic.paceTone(money("0"), money("0")))
        // Sem media nao ha base para o alarme.
        assertEquals(PaceTone.ABOVE, HomeLogic.paceTone(money("50"), money("0")))
    }

    @Test
    fun theOfflineBannerIsTheExtratoOne() {
        // Com a copia mostrada: o aviso com a hora dela.
        assertEquals(HomeLogic.OfflineBanner.Stored(123L), HomeLogic.offlineBanner(offline = true, loadError = "", cachedAt = 123L))
        // Sem copia (a tela tinha a leitura de antes): "Sem conexão com o servidor."
        assertEquals(HomeLogic.OfflineBanner.NoCopy, HomeLogic.offlineBanner(offline = true, loadError = "", cachedAt = null))
        // Com rede, ou com a caixa de erro ja dizendo, nenhum.
        assertNull(HomeLogic.offlineBanner(offline = false, loadError = "", cachedAt = 123L))
        assertNull(HomeLogic.offlineBanner(offline = true, loadError = "Sem conexão com o servidor.", cachedAt = null))
    }
}
