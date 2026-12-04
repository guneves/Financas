// Puro: nada de Android nem de Compose, roda nos testes de JVM (PlanejarLogicTest).
package br.financas.app.ui.planejar

import br.financas.app.core.MoneyInput
import br.financas.app.core.formatCurrency
import br.financas.app.core.parseMoneyInput

object PlanejarLogic {

    /**
     * O eco de um campo de dinheiro: o que [typed] vale em reais ("20000000" -> "R$ 20.000.000,00"),
     * para um zero a mais saltar aos olhos antes de gravar. So formata o que parseMoneyInput leu.
     * Null quando nao ha o que mostrar: campo vazio, valor invalido, ou o digitado ja e o formatado
     * (com ou sem o "R$").
     */
    fun typedMoneyEcho(typed: String?): String? {
        val amount = parseMoneyInput(typed) as? MoneyInput.Amount ?: return null
        val formatted = formatCurrency(amount.value)
        return if (compact(formatted) == compact(typed.orEmpty())) null else formatted
    }

    // Sem "R$" e sem espacos (o do Intl e o U+00A0): "R$ 1.500,00" e "1.500,00" sao o mesmo texto.
    private fun compact(text: String): String = text.replace("R$", "").filterNot { it.isWhitespace() || it == ' ' }
}
