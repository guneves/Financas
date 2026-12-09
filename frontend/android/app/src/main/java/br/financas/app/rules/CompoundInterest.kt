// Porte: mudou um, muda o outro, com um teste de cada lado.
// Par: frontend/src/lib/compoundInterest.js (compoundInterest.test.js); aqui
// CompoundInterestTest.kt, os mesmos casos na mesma ordem.
// Puro: nada de Android nem de Compose, roda nos testes de JVM.
package br.financas.app.rules

import br.financas.app.core.Js
import br.financas.app.core.MoneyInput
import br.financas.app.core.parseMoneyInput
import kotlin.math.floor
import kotlin.math.pow

/**
 * Calculadora de juros compostos (Investimentos › Calculadora). Uma simulacao, nunca um valor
 * gravado: Double como na web (16-investimentos-alocacao-ir-calculadora.md).
 *
 *   VF = VP·(1+i)^n + PMT·((1+i)^n − 1)/i        aporte no fim do mes (postecipado)
 *   VF = VP·(1+i)^n + PMT·((1+i)^n − 1)/i·(1+i)  aporte no inicio do mes (antecipado)
 *
 * A taxa anual vira mensal pela taxa equivalente, (1+ia) = (1+im)^12 — a mesma de
 * services/goals.py —, nunca pela proporcional ia/12. A inflacao entra por Fisher.
 * Reajuste anual do aporte: o aporte mensal sobe g% a cada 12 meses — no ano k (1, 2, ...) cada
 * aporte e PMT·(1+g)^(k−1). Com g = 0 vale a serie uniforme acima.
 */
object CompoundInterest {
    const val MAX_MONTHS = 1200 // 100 anos
    const val MAX_RATE_PERCENT = 1000

    /**
     * O formulario como texto, como o dono digita. Unidades: "year" | "month"; timing "end" | "start";
     * [monthlyGrowth] o reajuste anual do aporte, em % (vazio e 0).
     */
    data class Form(
        val initial: String = "1000",
        val monthly: String = "500",
        val rate: String = "10",
        val rateUnit: String = "year",
        val period: String = "10",
        val periodUnit: String = "year",
        val timing: String = "end",
        val inflation: String = "",
        val monthlyGrowth: String = "",
    )

    val DEFAULT_FORM = Form()

    /** O formulario em numeros. */
    data class Input(
        val initial: Double,
        val monthly: Double,
        val months: Int,
        val monthlyRatePercent: Double,
        val annualRatePercent: Double,
        val timing: String,
        val inflationPercent: Double?,
        val monthlyGrowthPercent: Double = 0.0,
    )

    /** [readForm]: os numeros, ou o erro. */
    sealed interface Reading {
        data class Ok(val input: Input) : Reading
    }

    /** [calculate]: o resultado, ou o erro. */
    sealed interface Calculation

    /** O formulario recusado, com o texto para a tela (o `{ error }` da web). */
    data class FormError(val message: String) : Reading, Calculation

    /**
     * Uma linha da serie, no fim do mes (a 0 e o valor inicial); [real] em reais de hoje,
     * [contribution] o aporte feito no mes.
     */
    data class Row(
        val month: Int,
        val balance: Double,
        val invested: Double,
        val interest: Double,
        val interestInMonth: Double,
        val real: Double?,
        val contribution: Double = 0.0,
    )

    data class YearRow(
        val year: Int,
        val months: Int,
        val balance: Double,
        val invested: Double,
        val interest: Double,
        val investedInYear: Double,
        val interestInYear: Double,
        val real: Double?,
        /** O aporte mensal daquele ano. */
        val contribution: Double = 0.0,
    )

    data class Result(
        val input: Input,
        val schedule: List<Row>,
        val years: List<YearRow>,
        val final: Double,
        val invested: Double,
        val interest: Double,
        val real: Double?,
        /** O aporte mensal do ultimo mes, ja com os reajustes. */
        val lastContribution: Double,
        val monthlyIncomeAtEnd: Double,
        val realAnnualRatePercent: Double?,
    ) : Calculation

    /** "1.234,56" do teclado brasileiro ou "1234.56". Vazio ou ilegivel e null. */
    fun parseNumber(value: String?): Double? {
        if (value == null) return null
        val text = Js.trim(value)
        if (text.isEmpty()) return null
        val normalized = if (text.contains(',')) text.replace(".", "").replaceFirst(",", ".") else text
        return Js.number(normalized)?.takeIf { it.isFinite() }
    }

    /**
     * Um valor em reais (Valor inicial, Aporte mensal): parseMoneyInput, como todo valor digitado
     * no app — "10.000" e dez mil, nao 10 (o [parseNumber] le o ponto sem virgula como decimal,
     * certo para taxa e periodo). Um "-" na frente vale (a tela recusa o negativo); vazio ou
     * ilegivel e null.
     */
    fun parseAmount(value: String?): Double? {
        val text = Js.trim(value ?: "")
        val negative = text.startsWith("-")
        val parsed = parseMoneyInput(if (negative) text.substring(1) else text) as? MoneyInput.Amount ?: return null
        val number = parsed.value.toDouble()
        return if (negative) -number else number
    }

    fun monthlyFromAnnual(annualPercent: Double): Double = ((1 + annualPercent / 100).pow(1.0 / 12) - 1) * 100

    fun annualFromMonthly(monthlyPercent: Double): Double = ((1 + monthlyPercent / 100).pow(12) - 1) * 100

    /** Taxa real anual (Fisher), em %. */
    fun realAnnualRate(annualPercent: Double, inflationPercent: Double): Double =
        ((1 + annualPercent / 100) / (1 + inflationPercent / 100) - 1) * 100

    fun readForm(form: Form): Reading {
        val initial = parseAmount(form.initial) ?: 0.0
        val monthly = parseAmount(form.monthly) ?: 0.0
        val rate = parseNumber(form.rate) ?: 0.0
        val period = parseNumber(form.period)
        val inflation = parseNumber(form.inflation)
        val growth = parseNumber(form.monthlyGrowth) ?: 0.0

        if (initial < 0 || monthly < 0) return FormError("Valor inicial e aporte não podem ser negativos.")
        if (rate <= -100) return FormError("A taxa precisa ser maior que −100%.")
        if (rate > MAX_RATE_PERCENT) return FormError("A taxa pode ir até $MAX_RATE_PERCENT%.")
        if (inflation != null && (inflation <= -100 || inflation > MAX_RATE_PERCENT)) {
            return FormError("Inflação fora do intervalo aceito.")
        }
        if (growth <= -100) return FormError("O reajuste do aporte precisa ser maior que −100%.")
        if (growth > MAX_RATE_PERCENT) return FormError("O reajuste do aporte pode ir até $MAX_RATE_PERCENT%.")
        if (period == null || period <= 0) return FormError("Informe o período.")
        val months = if (form.periodUnit == "month") period else period * 12
        // Number.isInteger do JS: Infinity nao e inteiro.
        if (!months.isFinite() || floor(months) != months) {
            return FormError(
                if (form.periodUnit == "month") {
                    "O período em meses precisa ser inteiro."
                } else {
                    "Esse período não fecha em meses inteiros: informe em meses."
                },
            )
        }
        if (months > MAX_MONTHS) return FormError("O período pode ir até 100 anos.")

        return Reading.Ok(
            Input(
                initial = initial,
                monthly = monthly,
                months = months.toInt(),
                monthlyRatePercent = if (form.rateUnit == "month") rate else monthlyFromAnnual(rate),
                annualRatePercent = if (form.rateUnit == "month") annualFromMonthly(rate) else rate,
                timing = if (form.timing == "start") "start" else "end",
                inflationPercent = inflation,
                monthlyGrowthPercent = growth,
            ),
        )
    }

    /** O aporte do mes (1, 2, ...): o mensal reajustado uma vez a cada 12 meses. */
    fun contributionInMonth(monthly: Double, month: Int, monthlyGrowthPercent: Double = 0.0): Double {
        if (monthlyGrowthPercent == 0.0) return monthly
        return monthly * (1 + monthlyGrowthPercent / 100).pow((month - 1) / 12)
    }

    /** Mes a mes: saldo, total aportado e juros acumulados no fim do mes. A linha 0 e o valor inicial. */
    fun compoundSchedule(
        initial: Double,
        monthly: Double,
        months: Int,
        monthlyRatePercent: Double,
        timing: String = "end",
        inflationPercent: Double? = null,
        monthlyGrowthPercent: Double = 0.0,
    ): List<Row> {
        val rate = monthlyRatePercent / 100
        val deflator = inflationPercent?.let { (1 + it / 100).pow(1.0 / 12) }
        val rows = mutableListOf(Row(0, initial, initial, 0.0, 0.0, if (deflator != null) initial else null))
        var balance = initial
        var invested = initial
        for (month in 1..months) {
            val contribution = contributionInMonth(monthly, month, monthlyGrowthPercent)
            if (timing == "start") {
                balance += contribution
                invested += contribution
            }
            val interestInMonth = balance * rate
            balance += interestInMonth
            if (timing != "start") {
                balance += contribution
                invested += contribution
            }
            rows.add(
                Row(
                    month = month,
                    balance = balance,
                    invested = invested,
                    interest = balance - invested,
                    interestInMonth = interestInMonth,
                    real = deflator?.let { balance / it.pow(month) },
                    contribution = contribution,
                ),
            )
        }
        return rows
    }

    fun compoundSchedule(input: Input): List<Row> =
        compoundSchedule(
            input.initial, input.monthly, input.months, input.monthlyRatePercent, input.timing, input.inflationPercent,
            input.monthlyGrowthPercent,
        )

    /** A forma fechada do valor futuro (aporte constante, sem reajuste), para conferir a serie. */
    fun futureValue(initial: Double, monthly: Double, months: Int, monthlyRatePercent: Double, timing: String = "end"): Double {
        val rate = monthlyRatePercent / 100
        val growth = (1 + rate).pow(months)
        val annuity = if (rate == 0.0) months.toDouble() else (growth - 1) / rate
        return initial * growth + monthly * annuity * (if (timing == "start") 1 + rate else 1.0)
    }

    /** Um resumo por ano (o ultimo pode ser parcial): saldo no fim, aportes e juros do ano, e o aporte mensal do ano. */
    fun yearlyRows(schedule: List<Row>): List<YearRow> {
        val years = mutableListOf<YearRow>()
        val last = schedule.size - 1
        var end = 12
        while (end - 12 < last) {
            val to = schedule[minOf(end, last)]
            val from = schedule[end - 12]
            years.add(
                YearRow(
                    year = end / 12,
                    months = to.month - from.month,
                    balance = to.balance,
                    invested = to.invested,
                    interest = to.interest,
                    investedInYear = to.invested - from.invested,
                    interestInYear = to.interest - from.interest,
                    real = to.real,
                    contribution = to.contribution,
                ),
            )
            end += 12
        }
        return years
    }

    /** Tudo o que a tela mostra, a partir do formulario; o erro de [readForm] quando ha. */
    fun calculate(form: Form): Calculation {
        val input = when (val reading = readForm(form)) {
            is FormError -> return reading
            is Reading.Ok -> reading.input
        }
        val schedule = compoundSchedule(input)
        val final = schedule.last()
        return Result(
            input = input,
            schedule = schedule,
            years = yearlyRows(schedule),
            final = final.balance,
            invested = final.invested,
            interest = final.interest,
            real = final.real,
            lastContribution = final.contribution,
            // Quanto o saldo final renderia no mes seguinte, a mesma taxa.
            monthlyIncomeAtEnd = final.balance * (input.monthlyRatePercent / 100),
            realAnnualRatePercent = input.inflationPercent?.let { realAnnualRate(input.annualRatePercent, it) },
        )
    }

    /** "Hoje", "Ano 3" ou "Mês 7" para o eixo e a tabela. */
    /**
     * Os pontos do grafico (chartPoints de Calculadora.jsx, inline la): ate 5 anos um por mes;
     * acima, um por ano, mais o ultimo. Devolve as linhas do [schedule] escolhidas.
     */
    fun chartPoints(schedule: List<Row>): List<Row> {
        val last = schedule.size - 1
        val step = if (last > 60) 12 else 1
        return schedule.filter { it.month % step == 0 || it.month == last }
    }

    fun periodLabel(month: Int): String = when {
        month == 0 -> "Hoje"
        month % 12 == 0 -> "Ano ${month / 12}"
        else -> "Mês $month"
    }

    /** "1 ano", "10 anos", "7 meses", "2 anos e 6 meses". */
    fun durationText(months: Int): String {
        val years = months / 12
        val rest = months % 12
        val parts = mutableListOf<String>()
        if (years != 0) parts.add("$years ${if (years == 1) "ano" else "anos"}")
        if (rest != 0) parts.add("$rest ${if (rest == 1) "mês" else "meses"}")
        return parts.joinToString(" e ")
    }
}
