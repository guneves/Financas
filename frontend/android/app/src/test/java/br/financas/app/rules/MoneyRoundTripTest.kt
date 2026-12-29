package br.financas.app.rules

import br.financas.app.core.MoneyInput
import br.financas.app.core.moneyInputValue
import br.financas.app.core.parseMoneyInput
import br.financas.app.data.TransactionDto
import br.financas.app.ui.lancamentos.normalizedShare
import br.financas.app.ui.newentry.NewEntryForms
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.math.BigDecimal
import java.util.Random

/**
 * Todo campo que o app preenche com um valor guardado: salvar sem mexer grava o mesmo valor. Ha dois
 * leitores ("1.500" e 1500 em reais e 1,5 numa quantidade ou preco por cota), entao o texto preenchido
 * tem de dar no mesmo nos dois, com 0 a 8 casas.
 */
class MoneyRoundTripTest {

    private val values: List<BigDecimal> = buildList {
        val random = Random(7L)
        for (scale in 0..8) {
            for (whole in listOf(0L, 1L, 10L, 999L, 1_000L, 1_234L, 350_000L, 12_345_678L)) {
                repeat(4) {
                    val digits = BigDecimal(random.nextInt(100_000_000)).movePointLeft(8).setScale(scale, java.math.RoundingMode.DOWN)
                    add(BigDecimal(whole) + digits)
                }
            }
            // O caso que confunde: tres casas, como um milhar.
            add(BigDecimal("1.234").setScale(maxOf(scale, 3)))
            add(BigDecimal("10.500").setScale(maxOf(scale, 3)))
        }
    }.filter { it.signum() > 0 }

    private fun same(field: String, expected: BigDecimal, read: Any?) {
        val value = when (read) {
            is BigDecimal -> read
            is Double -> BigDecimal.valueOf(read)
            else -> null
        }
        assertTrue("$field: $expected voltou como $read", value != null && expected.compareTo(value) == 0)
    }

    private fun json(text: String) = Json.parseToJsonElement(text).jsonObject

    @Test
    fun theSharedFieldReadsBackWhatItWasFilledWith() {
        for (value in values) {
            same("campo em reais", value, (parseMoneyInput(moneyInputValue(value)) as MoneyInput.Amount).value)
            same("cotacao manual", value, Operations.parseQuote(moneyInputValue(value)))
            same("saldo inicial negativo", value.negate(), (Settings.parseBalanceInput(moneyInputValue(value.negate())) as MoneyInput.Amount).value)
            assertEquals("recorrente sem mudar: $value", emptyMap<String, Any?>(), Recurring.editPatch(value, "c1", moneyInputValue(value), "c1"))
            val goal = Goals.payload(Goals.GoalForm(name = "x", targetAmount = moneyInputValue(value), monthlyContribution = moneyInputValue(value), annualReturnPercent = moneyInputValue(value.negate())))
            same("meta", value, goal["target_amount"])
            same("aporte da meta", value, goal["monthly_contribution"])
            same("rentabilidade da meta", value.negate(), goal["annual_return_percent"])
        }
    }

    @Test
    fun editingAnOperationKeepsEveryNumber() {
        for (value in values) for (assetClass in listOf("STOCKS", "FIXED_INCOME")) {
            val metadata = json("""{"purchase_date":"2026-10-01","other_costs":$value,"treasury_units":$value,"fixed_income_type":"CDB","rate_type":"POST_FIXED","indexer":"CDI","cdi_percentage":100}""")
            val saved = Operations.Movement("m", assetClass, value, value, value, metadata = metadata, assetCategory = if (assetClass == "FIXED_INCOME") "TESOURO" else null)
            val body = Operations.editPayload(Operations.editForm(saved, "X", Operations.fixedIncomeMetadata(metadata)), metadata)
            same("$assetClass preco", value, body["average_price"])
            same("$assetClass custos", value, (body["metadata"] as Map<*, *>)["other_costs"])
            if (assetClass == "STOCKS") same("quantidade", value, body["quantity"]) else same("titulos", value, (body["metadata"] as Map<*, *>)["treasury_units"])
        }
        for (value in values) {
            val metadata = json("""{"sale_date":"2026-10-01","sale_price":$value}""")
            val saved = Operations.Movement("m", "STOCKS", value.negate(), value, value, metadata = metadata)
            val body = Operations.editPayload(Operations.editForm(saved, "X", FixedIncome.Metadata()), metadata)
            same("preco de venda", value, (body["metadata"] as Map<*, *>)["sale_price"])
            same("quantidade vendida", value.negate(), body["quantity"])
        }
    }

    @Test
    fun theOperationThatWaitsOpensWithTheValuesItCameWith() {
        for (value in values) for (assetClass in listOf("STOCKS", "FIXED_INCOME")) {
            // A renda fixa traz o custo dentro do valor aplicado.
            val average = if (assetClass == "FIXED_INCOME") value + BigDecimal("2.5") else value
            val prefill = InvestmentPrefill.Prefill("operation", assetClass, false, "X", value, average, null, json("""{"purchase_date":"2026-10-20","other_costs":2.5,"fixed_income_type":"CDB","rate_type":"POST_FIXED","indexer":"CDI","cdi_percentage":100}"""))
            val body = Operations.buyPayload(InvestmentPrefill.launchForm(prefill, "2026-11-04")!!, null, existing = false)
            // current_price e o preco lido do campo, sem os custos que entram no medio.
            same("$assetClass preco", value, body["current_price"])
            if (assetClass == "STOCKS") same("quantidade", value, body["quantity"])
            same("custos", BigDecimal("2.5"), (body["metadata"] as Map<*, *>)["other_costs"])
        }
        for (value in values) {
            val form = Operations.LaunchForm(mode = "SELL", tickerOrName = "X", date = "2026-10-20", quantity = "1", price = Operations.saleUnitPrice(value), otherCosts = "", cashLink = PortfolioAccount.CashLink(false, "", false))
            val body = Operations.sellPayload(form, Operations.SaleAsset("STOCKS", "X", BigDecimal.TEN, value, value))
            same("preco sugerido na venda", value, (body["metadata"] as Map<*, *>)["sale_price"])
        }
    }

    @Test
    fun editingAProceedKeepsEveryNumber() {
        for (value in values) {
            val form = ProceedsForm.editForm("a", "JCP", null, "2026-10-01", null, "2026-10-10", value, value, value, value, null, "2026-11-01")
            val body = ProceedsForm.payload(form, null, editing = true)
            for (key in listOf("amount_per_unit", "eligible_quantity", "gross_amount")) same(key, value, body[key])
            if (body["tax_amount"] != null) same("tax_amount", value, body["tax_amount"])
        }
    }

    @Test
    fun aQueuedEntryAndASavedOneReopenWithTheSameAmount() {
        for (value in values) {
            val item = JSONObject("""{"amount":$value,"total_amount":$value}""")
            same("fila, despesa", value, (parseMoneyInput(NewEntryForms.formsFromItem("EXPENSE", item, emptyList()).bank!!.amount) as MoneyInput.Amount).value)
            same("fila, transferencia", value, (parseMoneyInput(NewEntryForms.formsFromItem("TRANSFER", item, emptyList()).transfer!!.amount) as MoneyInput.Amount).value)
            same("fila, cartao", value, (parseMoneyInput(NewEntryForms.formsFromItem("CARD", item, emptyList()).card!!.totalAmount) as MoneyInput.Amount).value)
            val row = TransactionDto(id = "t", type = "EXPENSE", amount = value, date = "2026-10-01")
            same("extrato", value, (parseMoneyInput(ExtratoRules.transactionEditForm(row).amount) as MoneyInput.Amount).value)
        }
        for (value in values.filter { it.scale() <= 2 }) {
            val share = Sharing.shareFormFrom(ShareItem("SPLIT", "Ana", value))
            same("parte do outro", value, normalizedShare(share).shareOthersAmount?.toBigDecimal())
        }
    }
}
