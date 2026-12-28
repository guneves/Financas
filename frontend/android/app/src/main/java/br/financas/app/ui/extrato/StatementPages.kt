package br.financas.app.ui.extrato

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import br.financas.app.data.StatementTotalsDto
import br.financas.app.data.TransactionDto
import br.financas.app.data.TransactionPageDto
import java.math.BigDecimal

/**
 * As paginas do Extrato ja carregadas, com os totais do servidor e o filtro de que elas sao. O
 * filtro decide se uma copia guardada entra (nunca por cima de linhas do mesmo filtro, que ja sao
 * as dela ou mais novas) e com qual a pagina seguinte e pedida.
 */
class StatementPages {
    /** As linhas do servidor ja carregadas (todas as paginas); null antes da primeira. */
    var rows by mutableStateOf<List<TransactionDto>?>(null)
        private set
    var totals by mutableStateOf(StatementTotalsDto())
        private set
    var dayTotals by mutableStateOf<Map<String, BigDecimal>>(emptyMap())
        private set
    var count by mutableStateOf(0)
        private set
    private var nextCursor: String? = null
    private var params: Map<String, String>? = null

    // Sobe a cada leitura da primeira pagina, ao pedir e ao chegar: uma pagina seguinte pedida
    // antes e descartada (com o cursor da lista antiga, ela pularia as paginas do meio).
    private var generation = 0

    val hasMore: Boolean get() = nextCursor != null

    /** O pedido da pagina seguinte: o cursor e o filtro das linhas que estao na tela. */
    data class Next(val params: Map<String, String>, val cursor: String, val generation: Int)

    fun next(): Next? {
        return Next(params ?: return null, nextCursor ?: return null, generation)
    }

    /** Uma leitura nova da primeira pagina comecou. */
    fun reading() {
        generation += 1
    }

    /** A copia guardada: so quando nao ha linhas deste filtro na tela. */
    fun cached(params: Map<String, String>, page: TransactionPageDto) {
        if (rows == null || params != this.params) first(params, page)
    }

    /** A primeira pagina: troca tudo. */
    fun first(params: Map<String, String>, page: TransactionPageDto) {
        generation += 1
        this.params = params
        rows = page.items
        nextCursor = page.nextCursor
        count = page.count
        totals = page.totals
        dayTotals = page.dayTotals
    }

    /** A pagina seguinte, se a lista ainda e a de quando [asked] saiu. */
    fun append(asked: Next, page: TransactionPageDto) {
        if (asked.generation != generation) return
        // Nunca a mesma linha duas vezes (a lista usa o id como chave).
        val seen = rows.orEmpty().map { it.id }.toHashSet()
        rows = rows.orEmpty() + page.items.filter { it.id !in seen }
        nextCursor = page.nextCursor
        count = page.count
        dayTotals = dayTotals + page.dayTotals
    }

    /** Sem rede e sem copia destes filtros: as linhas (e os totais) de outro filtro saem da tela. */
    fun missing(params: Map<String, String>) {
        if (params == this.params) return
        first(params, TransactionPageDto())
        this.params = null
    }

    /** Uma linha editada ou excluida, na hora; a leitura nova confirma. */
    fun change(edit: (List<TransactionDto>) -> List<TransactionDto>) {
        rows = rows?.let(edit)
    }

    /** O servidor recusou a mudanca feita na hora: a copia guardada volta a valer. */
    fun distrust() {
        params = null
    }
}
