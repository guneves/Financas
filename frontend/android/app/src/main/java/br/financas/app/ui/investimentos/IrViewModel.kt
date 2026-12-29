package br.financas.app.ui.investimentos

import android.app.Application
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import br.financas.app.R
import br.financas.app.core.monthKey
import br.financas.app.data.AppGraph
import br.financas.app.data.ExemptionDto
import br.financas.app.data.TaxReportDto
import br.financas.app.rules.followToday
import br.financas.app.ui.planejar.ScreenLoad
import br.financas.app.ui.theme.ShellPrefs
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import java.time.LocalDate

/**
 * Investimentos › IR nativo, a parte do celular (16-…, B): o medidor da isencao de acoes do mes e
 * os meses de DARF do ano, so leitura, os numeros da apuracao do servidor. O relatorio completo
 * (bens, rendimentos, o texto do IRPF, o .xlsx) fica na pagina web.
 */
class IrViewModel(application: Application) : AndroidViewModel(application) {

    private val app = application
    private val repo = AppGraph.from(application).investimentos

    /** O mes da isencao: o de hoje, relido a cada volta (a aba fica guardada de um mes para o outro). */
    var month by mutableStateOf(monthKey())
        private set
    var currentYear by mutableStateOf(LocalDate.now().year)
        private set

    val exemption = ScreenLoad<ExemptionDto>()
    val report = ScreenLoad<TaxReportDto>()

    /** O ano-calendario: de fabrica o passado (o que se declara agora). */
    var year by mutableStateOf(currentYear - 1)
        private set

    /** O modo privado (o olho do topo), o mesmo das outras abas. */
    var hidden by mutableStateOf(ShellPrefs.valuesHidden(application) ?: false)
        private set

    /** Os anos com dado da ultima resposta: num ano sem copia e sem conexao, o seletor segue com eles. */
    var availableYears by mutableStateOf<List<Int>>(emptyList())
        private set

    private var reportJob: Job? = null

    fun toggleHidden() {
        hidden = !hidden
        ShellPrefs.saveValuesHidden(app, hidden)
    }

    fun refreshAll() {
        hidden = ShellPrefs.valuesHidden(app) ?: hidden
        dayTurned()
        viewModelScope.launch { exemption.collect(app, repo.exemption(month), R.string.inv_ir_exemption_failed, query = month) }
        readReport()
    }

    private fun dayTurned() {
        val now = monthKey()
        if (now == month) return
        month = now
        // O medidor nunca mostra as vendas de um mes com o nome de outro.
        exemption.value = null
        exemption.retrying()
        val thisYear = LocalDate.now().year
        year = followToday(year, currentYear - 1, thisYear - 1)
        currentYear = thisYear
    }

    private fun readReport() {
        reportJob?.cancel()
        reportJob = viewModelScope.launch { report.collect(app, repo.taxReport(year), R.string.inv_ir_failed, query = year) }
    }

    fun changeYear(next: Int) {
        availableYears = report.value?.availableYears ?: availableYears
        year = next
        readReport()
    }
}
