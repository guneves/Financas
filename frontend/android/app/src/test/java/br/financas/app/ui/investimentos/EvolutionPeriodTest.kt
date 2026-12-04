package br.financas.app.ui.investimentos

import android.app.Application
import android.content.ComponentName
import android.content.Intent
import android.content.IntentFilter
import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.lifecycle.Lifecycle
import br.financas.app.data.AppGraph
import br.financas.app.outbox.Session
import br.financas.app.testing.FakeAndroidKeyStore
import br.financas.app.ui.theme.FinancasTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.ExternalResource
import org.junit.rules.RuleChain
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows
import org.robolectric.annotation.GraphicsMode
import org.robolectric.annotation.SQLiteMode
import org.robolectric.annotation.Config
import java.time.YearMonth
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit

/**
 * A Evolucao do Patrimonio de Posicao, a tela de verdade (PosicaoScreen + PosicaoViewModel +
 * repositorio + OkHttp) contra um servidor falso: trocar o periodo tem de trocar as barras, e
 * continuar trocando depois de sair e voltar a tela, de reabrir a pagina, de um periodo lento ou
 * de uma falha. O grafico diz o que desenha na descricao de acessibilidade
 * ("Evolução do patrimônio: 60 meses, de dez/21 a nov/26").
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, qualifiers = "w411dp-h4000dp")
@SQLiteMode(SQLiteMode.Mode.LEGACY)
@GraphicsMode(GraphicsMode.Mode.LEGACY)
class EvolutionPeriodTest {

    private val compose = createAndroidComposeRule<ComponentActivity>()

    /**
     * A activity que hospeda a tela, registrada aqui: o ui-test-manifest so entraria no debug, e
     * o deploy roda os testes da release (deploy.yml, testReleaseUnitTest).
     */
    @get:Rule
    val rules: RuleChain = RuleChain.outerRule(HostActivityRule()).around(compose)

    private class HostActivityRule : ExternalResource() {
        override fun before() {
            val app = RuntimeEnvironment.getApplication()
            val component = ComponentName(app, ComponentActivity::class.java)
            val packages = Shadows.shadowOf(app.packageManager)
            packages.addActivityIfNotPresent(component)
            packages.addIntentFilterForActivity(
                component,
                IntentFilter(Intent.ACTION_MAIN).apply { addCategory(Intent.CATEGORY_LAUNCHER) },
            )
        }
    }

    private val server = MockWebServer()
    private val historyRequests = CopyOnWriteArrayList<Int>()

    /** Como o servidor responde o historico de um periodo (meses); o resto responde normal. */
    private val historyBehavior = ConcurrentHashMap<Int, (Int) -> MockResponse>()

    private lateinit var app: Application

    @Before
    fun setUp() {
        FakeAndroidKeyStore.install()
        resetAppGraph()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val url = request.requestUrl!!
                return when (url.encodedPath) {
                    "/api/investments/history" -> {
                        val months = url.queryParameter("months")!!.toInt()
                        historyRequests.add(months)
                        historyBehavior[months]?.invoke(months) ?: history(months)
                    }
                    "/api/investments/portfolio" -> json(PORTFOLIO)
                    "/api/investments/settlement" -> MockResponse().setResponseCode(404).setBody("""{"error":"sem corretora"}""")
                    "/api/accounts", "/api/investments", "/api/corporate-actions" -> json("[]")
                    else -> json("{}")
                }
            }
        }
        server.start()
        app = RuntimeEnvironment.getApplication()
        Session.save(app, server.url("/").toString().trimEnd('/'), "token-de-teste", "user-1")
    }

    @After
    fun tearDown() {
        server.shutdown()
        resetAppGraph()
    }

    @Test
    fun trocarOPeriodoTrocaAsBarrasMesmoDepoisDeMexerNoApp() {
        var viewModel by mutableStateOf(PosicaoViewModel(app))
        var open by mutableStateOf(true)
        compose.setContent {
            FinancasTheme(dark = false) { if (open) PosicaoScreen(viewModel, onBack = {}, onTab = {}) }
        }

        // Abre no padrao, 1 ano.
        waitForChart(12)

        tap("5A")
        waitForChart(60)

        // Sai da tela e volta (outro app, outra aba de Investimentos): a tela rele tudo.
        compose.activityRule.scenario.moveToState(Lifecycle.State.CREATED)
        compose.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
        compose.waitForIdle()
        waitForChart(60)

        tap("6M")
        waitForChart(6)

        // Sai da pagina e abre de novo, como a navegacao faz: a tela sai da composicao e volta
        // com um ViewModel novo. O periodo escolhido fica guardado.
        compose.runOnUiThread { open = false }
        compose.waitForIdle()
        compose.runOnUiThread {
            viewModel = PosicaoViewModel(app)
            open = true
        }
        waitForChart(6)

        tap("2A")
        waitForChart(24)
        tap("1A")
        waitForChart(12)
        tap("3A")
        waitForChart(36)

        assertEquals(listOf(12, 60, 6, 24, 12, 36), historyRequests.distinctConsecutive())
    }

    @Test
    fun umPeriodoLentoMostraQueEstaCarregandoEDepoisTroca() {
        historyBehavior[24] = { months -> history(months).setBodyDelay(1500, TimeUnit.MILLISECONDS) }
        compose.setContent { FinancasTheme(dark = false) { PosicaoScreen(PosicaoViewModel(app), onBack = {}, onTab = {}) } }
        waitForChart(12)

        tap("2A")
        // Enquanto o novo nao chega: o indicador aparece e as barras de 1 ano seguem (apagadas).
        waitUntilExists(hasContentDescription("Carregando o período"))
        waitForChart(24)
        compose.waitUntil(5_000) { compose.onAllNodes(hasContentDescription("Carregando o período")).fetchSemanticsNodes().isEmpty() }
    }

    @Test
    fun umPeriodoQueFalhaAvisaEmVezDeMostrarOAnteriorEDaParaTentarDeNovo() {
        historyBehavior[36] = { MockResponse().setResponseCode(500).setBody("""{"error":"Nao foi possivel carregar o historico de investimentos."}""") }
        historyBehavior[60] = { MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START) }
        compose.setContent { FinancasTheme(dark = false) { PosicaoScreen(PosicaoViewModel(app), onBack = {}, onTab = {}) } }
        waitForChart(12)

        // Erro do servidor: aviso, e nao as barras de 1 ano debaixo de "3A".
        tap("3A")
        waitUntilExists(hasText("Não foi possível carregar a evolução neste período."))
        assertNoChart()

        // Sem conexao: o mesmo.
        tap("5A")
        waitUntilExists(hasText("Não foi possível carregar a evolução neste período."))
        assertNoChart()

        // O servidor volta: "Tentar de novo" traz o periodo escolhido.
        historyBehavior.remove(60)
        tap("Tentar de novo")
        waitForChart(60)
    }

    /** O topo e os grupos de Posicao: um botao so antes dos numeros, o resto no "⋯"; o grupo abre pela linha. */
    @Test
    fun atualizarEExportarFicamNoMenuEOGrupoAbrePelaLinha() {
        compose.setContent { FinancasTheme(dark = false) { PosicaoScreen(PosicaoViewModel(app), onBack = {}, onTab = {}) } }
        waitForChart(12)

        // Fechado, o grupo so diz quantas posicoes; tocar na linha abre as posicoes.
        assertEquals(0, compose.onAllNodes(hasContentDescription("Mais ações para PETR4")).fetchSemanticsNodes().size)
        tap("AÇÕES")
        waitUntilExists(hasContentDescription("Mais ações para PETR4"))

        assertEquals(0, compose.onAllNodes(hasText("Atualizar cotações")).fetchSemanticsNodes().size)
        compose.onNode(hasContentDescription("Mais ações")).performClick()
        compose.waitForIdle()
        waitUntilExists(hasText("Atualizar cotações"))
        waitUntilExists(hasText("Exportar"))
    }

    private fun tap(label: String) {
        compose.onNodeWithText(label).performClick()
        compose.waitForIdle()
    }

    private fun waitForChart(months: Int) {
        waitUntilExists(hasContentDescription("Evolução do patrimônio: $months meses,", substring = true))
        // E nenhum outro periodo desenhado ao mesmo tempo.
        assertEquals(
            1,
            compose.onAllNodes(hasContentDescription("Evolução do patrimônio:", substring = true)).fetchSemanticsNodes().size,
        )
    }

    private fun assertNoChart() {
        assertEquals(0, compose.onAllNodes(hasContentDescription("Evolução do patrimônio:", substring = true)).fetchSemanticsNodes().size)
    }

    private fun waitUntilExists(matcher: androidx.compose.ui.test.SemanticsMatcher) {
        try {
            compose.waitUntil(10_000) { compose.onAllNodes(matcher).fetchSemanticsNodes().isNotEmpty() }
        } catch (error: androidx.compose.ui.test.ComposeTimeoutException) {
            throw AssertionError("Nao apareceu: ${matcher.description}. Na tela: ${screenState()}", error)
        }
    }

    /** O que o grafico e os avisos mostram agora, e os periodos pedidos (a mensagem de uma falha). */
    private fun screenState(): String {
        val charts = compose.onAllNodes(hasContentDescription("Evolução do patrimônio:", substring = true))
            .fetchSemanticsNodes().map { it.config.getOrElseNullable(androidx.compose.ui.semantics.SemanticsProperties.ContentDescription) { null } }
        val loading = compose.onAllNodes(hasContentDescription("Carregando o período")).fetchSemanticsNodes().size
        val failed = compose.onAllNodes(hasText("Não foi possível", substring = true)).fetchSemanticsNodes().size
        return "graficos=$charts carregando=$loading avisos=$failed pedidos=$historyRequests"
    }

    private fun List<Int>.distinctConsecutive(): List<Int> =
        fold(mutableListOf()) { acc, value -> acc.also { if (it.lastOrNull() != value) it.add(value) } }

    /** O AppGraph e um singleton do processo: cada teste (Application nova) comeca do zero. */
    private fun resetAppGraph() {
        val field = AppGraph::class.java.getDeclaredField("instance")
        field.isAccessible = true
        field.set(null, null)
    }

    private fun json(body: String) = MockResponse().setHeader("Content-Type", "application/json").setBody(body)

    /** [months] meses ate o atual, no formato do servidor ("11/26"), com o patrimonio subindo. */
    private fun history(months: Int): MockResponse {
        val now = YearMonth.now()
        val points = (months - 1 downTo 0).map { back ->
            val month = now.minusMonths(back.toLong())
            val applied = 10_000 + (months - back) * 1_000
            """{"month":"%02d/%02d","month_key":"%s","patrimonio":%d,"patrimonioBruto":%d,"valorAplicado":%d,"ganhoCapitalBruto":%d}"""
                .format(month.monthValue, month.year % 100, month, applied + 400, applied + 500, applied, 500)
        }
        return json("""{"evolution":[${points.joinToString(",")}],"historical_prices":{}}""")
    }

    private companion object {
        const val PORTFOLIO = """{"total_invested":4000,"current_balance":5000,"current_net_balance":5000,
            "gross_portfolio_profitability":25,
            "assets":[{"id":"a1","asset_id":"a1","ticker":"PETR4","name":"PETR4","class":"STOCKS","market_kind":"ACAO",
            "category":"ACOES","category_label":"Ações","quantity":100,"average_price":40,"current_price":50,
            "total_invested":4000,"current_value":5000,"net_value":5000}]}"""
    }
}
