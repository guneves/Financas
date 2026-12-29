// Puro: nada de Android nem de Compose, roda nos testes de JVM (PrivacyTextTest).
package br.financas.app.ui.components

import br.financas.app.core.formatCurrency
import br.financas.app.core.formatSignedCurrency
import br.financas.app.ui.home.HomeLogic
import java.math.BigDecimal

/**
 * O modo privado ("Ocultar valores", o olho do topo) em texto: o usePrivateFormatter de
 * lib/privacy.js. Com [hidden], todo valor sai como "R$ ••••••"; campos editaveis e o eco do que
 * se digita nao passam por aqui (o dono precisa ver o que digita).
 */
object PrivacyText {
    const val MASKED: String = HomeLogic.MASKED_CURRENCY

    /** O MASKED_TEXT de lib/privacy.js: o que nao e dinheiro (as cotas, que com a cotacao dao o valor). */
    const val MASKED_TEXT: String = "••••••"

    /** Uma quantidade ja escrita ("10"), ou a mascara. */
    fun quantity(text: String, hidden: Boolean): String = if (hidden) MASKED_TEXT else text

    /** "R$ 1.234,56", ou a mascara. */
    fun money(value: BigDecimal?, hidden: Boolean): String = if (hidden) MASKED else formatCurrency(value)

    /** "+R$ 8.500,00" / "−R$ 1.048,22" (ver formatSignedCurrency), ou a mascara (sem sinal: o sinal ja diz algo). */
    fun signed(value: BigDecimal?, hidden: Boolean, sign: Int? = null): String =
        if (hidden) MASKED else formatSignedCurrency(value, sign)

    /**
     * Um texto pronto que traz valores dentro (as frases de rules/ como "Recebido R$ 10,00 de
     * R$ 20,00 esperados"): com [hidden], cada valor em reais vira a mascara e o resto fica.
     * "R$ —" (sem numero) fica como esta.
     */
    fun maskAmounts(text: String, hidden: Boolean): String = if (hidden) AMOUNT.replace(text) { MASKED } else text // lambda: o "$" da mascara nao e grupo

    // O sinal (+, - ou o U+2212), o "R$", o espaco (comum ou o U+00A0 do Intl) e o numero pt-BR.
    private val AMOUNT = Regex("[+\\-−]?R\\$[  ]?\\d[\\d.]*(,\\d+)?")
}
