package br.financas.app.ui.investimentos

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import br.financas.app.R
import br.financas.app.core.formatCurrency
import br.financas.app.core.formatPercent
import br.financas.app.core.monthLabel
import br.financas.app.data.ExemptionDto
import br.financas.app.data.TaxMonthDto
import br.financas.app.data.TaxReportDto
import br.financas.app.rules.AllocationRules
import br.financas.app.ui.components.AlertMessage
import br.financas.app.ui.components.AlertTone
import br.financas.app.ui.components.Badge
import br.financas.app.ui.components.BadgeTone
import br.financas.app.ui.components.EmptyState
import br.financas.app.ui.components.ListSkeleton
import br.financas.app.ui.components.PrivacyText
import br.financas.app.ui.components.Panel
import br.financas.app.ui.components.SelectField
import br.financas.app.ui.components.SelectOption
import br.financas.app.ui.planejar.LoadAlerts
import br.financas.app.ui.planejar.LoadFailedState
import br.financas.app.ui.planejar.PlanejarScaffold
import br.financas.app.ui.planejar.ScreenLoad
import br.financas.app.ui.theme.LocalPalette
import kotlinx.coroutines.flow.MutableSharedFlow
import java.math.BigDecimal

private fun TaxMonthDto.view() = AllocationRules.TaxMonth(month, stocks.sales, etfs.sales, reits.sales, darf, darfCarried)

/**
 * Investimentos › IR nativo (16-…, B): o medidor da isencao e os meses de DARF. Sem mascara, como
 * na web (o modo privado so esconde Bens e direitos, que ficam no relatorio completo).
 */
@Composable
fun IrScreen(viewModel: IrViewModel, onBack: () -> Unit, onTab: (InvestimentosTab) -> Unit) {
    val palette = LocalPalette.current
    val dismiss = stringResource(R.string.lanc_dismiss)
    PlanejarScaffold(
        notices = remember { MutableSharedFlow() },
        onRefresh = viewModel::refreshAll,
        topBar = {
            InvestimentosTopBar(stringResource(R.string.inv_ir_title), InvestimentosTab.IR, viewModel.hidden, onBack, viewModel::toggleHidden, onTab)
        },
    ) {
        item(key = "intro") {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(stringResource(R.string.inv_ir_description), fontSize = 14.sp, color = palette["zinc-600"])
                Text(stringResource(R.string.inv_ir_full_report), fontSize = 13.sp, color = palette.muted)
            }
        }
        item(key = "meter") { ExemptionPanel(viewModel.month, viewModel.exemption, dismiss, viewModel.hidden) }
        item(key = "year") {
            val report = viewModel.report.value
            SelectField(
                viewModel.year.toString(),
                AllocationRules.yearOptions(viewModel.year, report?.availableYears ?: viewModel.availableYears, viewModel.currentYear)
                    .map { SelectOption(it.toString(), stringResource(R.string.inv_ir_year, it)) },
                { viewModel.changeYear(it.toInt()) },
            )
        }
        item(key = "alerts") {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                LoadAlerts(viewModel.report, dismiss)
            }
        }
        val report = viewModel.report.value
        when {
            report == null && !viewModel.report.loaded -> item(key = "loading") { Panel { ListSkeleton(rows = 6, modifier = Modifier.padding(16.dp)) } }
            report == null -> if (viewModel.report.failedEmpty) item(key = "failed") { LoadFailedState(viewModel.report, viewModel::refreshAll) }
            else -> item(key = "months") { DarfPanel(report, viewModel.year, viewModel.hidden) }
        }
    }
}

@Composable
private fun ExemptionPanel(month: String, load: ScreenLoad<ExemptionDto>, dismiss: String, hidden: Boolean) {
    val palette = LocalPalette.current
    val data = load.value
    // O limite (R$ 20 mil da lei) nao e do dono: fica a vista; o resto segue o modo privado.
    val money = { value: BigDecimal? -> PrivacyText.money(value, hidden) }
    Panel {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) { PanelTitle(stringResource(R.string.inv_ir_meter_title, monthLabel(month)), stringResource(R.string.inv_ir_meter_description)) }
                if (data != null) {
                    if (data.exempt) Badge(stringResource(R.string.inv_ir_exempt), BadgeTone.SUCCESS) else Badge(stringResource(R.string.inv_ir_over), BadgeTone.DANGER)
                }
            }
            AlertMessage(load.error, AlertTone.DANGER, dismiss)
            if (data == null) {
                // Sem conexao e sem copia: o porque, no lugar de um esqueleto que nunca acaba.
                if (!load.loaded) ListSkeleton(rows = 1) else if (load.error.isEmpty()) AlertMessage(load.offlineText, AlertTone.WARNING, dismiss)
                return@Column
            }
            Text(stringResource(R.string.inv_ir_sold_of, money(data.stockSales), formatCurrency(data.limit)), color = palette["zinc-700"], fontSize = 14.sp)
            if (data.exempt) {
                Text(stringResource(R.string.inv_ir_room, money(data.remaining)), color = palette["zinc-700"], fontSize = 14.sp)
            } else {
                Text(stringResource(R.string.inv_ir_stock_tax, money(data.stockTax)), color = palette.loss, fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
            }
            val percent = data.percent ?: BigDecimal.ZERO
            val fill = when {
                !data.exempt -> palette["rose-500"]
                percent >= BigDecimal(80) -> palette["amber-500"]
                else -> palette.accent
            }
            Box(Modifier.fillMaxWidth().height(8.dp).background(palette["zinc-100"], RoundedCornerShape(50))) {
                val fraction = (percent.toFloat() / 100f).coerceIn(0f, 1f)
                if (fraction > 0f) Box(Modifier.fillMaxWidth(fraction).fillMaxHeight().background(fill, RoundedCornerShape(50)))
            }
            val notes = buildList {
                add(stringResource(R.string.inv_ir_percent_of_limit, formatPercent(percent, 1)))
                if (data.stockResult.nonZero()) add(stringResource(R.string.inv_ir_result, money(data.stockResult)))
                if (data.exempt && data.stockTax.nonZero()) add(stringResource(R.string.inv_ir_etf_tax, money(data.stockTax)))
                if (data.stockLossBalance.nonZero()) add(stringResource(R.string.inv_ir_loss, money(data.stockLossBalance)))
                if (data.reitSales.nonZero()) add(stringResource(R.string.inv_ir_reits, money(data.reitSales), money(data.reitTax)))
                if (data.darf.nonZero()) add(stringResource(R.string.inv_ir_darf, money(data.darf)))
            }
            notes.forEach { Text(it, color = palette.muted, fontSize = 12.sp) }
        }
    }
}

private fun BigDecimal?.nonZero(): Boolean = this != null && signum() != 0

@Composable
private fun DarfPanel(report: TaxReportDto, year: Int, hidden: Boolean) {
    val palette = LocalPalette.current
    val money = { value: BigDecimal? -> PrivacyText.money(value, hidden) }
    val months = report.rendaVariavel.months
    val active = AllocationRules.activeMonths(months) { it.view() }
    val hasEtfs = AllocationRules.hasEtfs(months) { it.view() }
    val totals = report.rendaVariavel.totals
    Panel {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) { PanelTitle(stringResource(R.string.inv_ir_variable), stringResource(R.string.inv_ir_variable_description)) }
                Badge(stringResource(R.string.inv_ir_darf_year, money(totals.taxDue)), if (totals.taxDue.nonZero()) BadgeTone.WARNING else BadgeTone.NEUTRAL)
            }
            if (active.isEmpty()) {
                EmptyState(stringResource(R.string.inv_ir_no_sales_title), stringResource(R.string.inv_ir_no_sales_message))
            }
            active.forEach { item ->
                HorizontalDivider(color = palette.border)
                Column(Modifier.padding(vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(AllocationRules.monthName(item.month), color = palette.text, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                        if (item.stocks.exempt && item.stocks.sales.nonZero()) Badge(stringResource(R.string.inv_ir_exempt_tag))
                        Box(Modifier.weight(1f))
                        val darf = when {
                            item.darf.nonZero() -> money(item.darf)
                            item.darfCarried.nonZero() -> stringResource(R.string.inv_ir_carried, money(item.darfCarried))
                            else -> "—"
                        }
                        Text(darf, color = palette.text, fontWeight = if (item.darf.nonZero()) FontWeight.Bold else FontWeight.Normal, fontSize = 14.sp)
                    }
                    DetailFigure(stringResource(R.string.inv_ir_stock_sales), money(item.stocks.sales))
                    DetailFigure(stringResource(R.string.inv_ir_stock_result), money(item.stocks.result))
                    if (hasEtfs) DetailFigure(stringResource(R.string.inv_ir_etfs), money(item.etfs.result))
                    DetailFigure(stringResource(R.string.inv_ir_reit_result), money(item.reits.result))
                    DetailFigure(
                        stringResource(R.string.inv_ir_loss_used),
                        money((item.stocks.lossUsed ?: BigDecimal.ZERO) + (item.reits.lossUsed ?: BigDecimal.ZERO)),
                    )
                }
            }
            HorizontalDivider(color = palette.border)
            Text(
                stringResource(
                    R.string.inv_ir_loss_balance,
                    year,
                    if (hasEtfs) stringResource(R.string.inv_ir_loss_etfs) else "",
                    money(totals.stockLossBalance),
                    money(totals.reitLossBalance),
                ),
                color = palette.muted,
                fontSize = 12.sp,
            )
        }
    }
}
