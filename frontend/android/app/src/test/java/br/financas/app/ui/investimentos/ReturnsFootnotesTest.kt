package br.financas.app.ui.investimentos

import br.financas.app.rules.ReturnsRules
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * As notas debaixo do grafico de Rentabilidade: a de um indice a vista que falta mes fica curta e
 * a vista; a de um indice indisponivel vai para o "Como funciona"; o CDI nao entra.
 */
class ReturnsFootnotesTest {

    private fun item(code: String, available: Boolean, note: String?, complete: Boolean = available) =
        ReturnsRules.Comparison(code, code, available, complete, note = note)

    @Test
    fun separaOQueFaltaDoQueEstaIndisponivelSemRepetirORotulo() {
        val notes = ReturnsFootnotes.of(
            listOf(
                item("CDI", false, ReturnsRules.CDI_NOTE),
                item("IPCA", true, "IPCA a partir de 11/26 ainda não divulgado pelo IBGE.", complete = false),
                item("IBOV", true, null),
                item("IFIX", false, "Os provedores gratuitos não têm o histórico do IFIX."),
                item("IDIV", false, "  "),
            ),
        )
        assertEquals(listOf("IPCA a partir de 11/26 ainda não divulgado pelo IBGE."), notes.inline)
        assertEquals(listOf("IFIX: Os provedores gratuitos não têm o histórico do IFIX."), notes.more)
    }

    @Test
    fun semNotasNadaAparece() {
        val notes = ReturnsFootnotes.of(listOf(item("CDI", true, null), item("IPCA", true, null)))
        assertEquals(emptyList<String>(), notes.inline)
        assertEquals(emptyList<String>(), notes.more)
    }
}
