package br.financas.app.ui.investimentos

/**
 * Os contadores das telas de Investimentos no singular ou no plural ("1 ativo", "14 ativos"), em
 * vez de "ativo(s)". Zero vai no plural ("0 registros"), como se fala. Os plurais do Android nao
 * servem: em pt o "one" cobre o 0 e, num aparelho em ingles, a regra seria a do ingles.
 */
object InvestCounts {
    private fun count(n: Int, one: String, many: String) = "$n ${if (n == 1) one else many}"

    fun records(n: Int) = count(n, "registro", "registros")

    fun assets(n: Int) = count(n, "ativo", "ativos")

    fun events(n: Int) = count(n, "evento", "eventos")

    /** O rodape do "Resultado pos-IR" em Operacoes. */
    fun realized(n: Int) = if (n == 1) "1 venda ou resgate com resultado" else "$n vendas e resgates com resultado"

    /** A dica do "Liquido no periodo" em Proventos: "3 eventos · bruto R$ 10,00". */
    fun proceedsNetHint(n: Int, gross: String) = "${events(n)} · bruto $gross"

    /** A linha de um ativo em Proventos › Por ativo. */
    fun byAssetLine(n: Int, net12m: String, yieldOnCost: String) = "${events(n)} · 12m $net12m · YOC $yieldOnCost"

    fun operationsQueued(n: Int) = if (n == 1) {
        "1 operação guardada neste aparelho, à espera do servidor. Ela entra aqui quando chegar."
    } else {
        "$n operações guardadas neste aparelho, à espera do servidor. Elas entram aqui quando chegarem."
    }

    fun proceedsQueued(n: Int) = if (n == 1) {
        "1 provento guardado neste aparelho, à espera do servidor. Ele entra aqui quando chegar."
    } else {
        "$n proventos guardados neste aparelho, à espera do servidor. Eles entram aqui quando chegarem."
    }
}
