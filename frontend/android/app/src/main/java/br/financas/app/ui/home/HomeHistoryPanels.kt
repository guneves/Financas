package br.financas.app.ui.home

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import br.financas.app.R
import br.financas.app.core.formatDateBR
import br.financas.app.core.monthLabel
import br.financas.app.core.shortMonthLabel
import br.financas.app.data.HomePanelsDto
import br.financas.app.data.InstallmentGroupDto
import br.financas.app.rules.HomeFlow
import br.financas.app.rules.HomePanelsRules
import br.financas.app.rules.HomeRules
import br.financas.app.ui.charts.BarSeries
import br.financas.app.ui.charts.DonutChart
import br.financas.app.ui.charts.GapLineChart
import br.financas.app.ui.charts.LineSeries
import br.financas.app.ui.charts.SignedBarChart
import br.financas.app.ui.components.AlertMessage
import br.financas.app.ui.components.AlertTone
import br.financas.app.ui.components.AppButton
import br.financas.app.ui.components.AppIcons
import br.financas.app.ui.components.Badge
import br.financas.app.ui.components.EmptyState
import br.financas.app.ui.components.Panel
import br.financas.app.ui.components.PrivacyText
import br.financas.app.ui.theme.LocalPalette
import java.math.BigDecimal

// Os quatro paineis de historico do Inicio (pages/Dashboard.jsx), com os numeros de
// GET /api/home/panels (services/home_panels.py). Nenhum valor e somado aqui.

private val axisLabel: (Double) -> String = { HomeFlow.compactAxis(BigDecimal.valueOf(it)) }

@Composable
private fun categoryColor(index: Int, size: Int): Color {
    val palette = LocalPalette.current
    val color = HomePanelsRules.categoryColorIndex(index, size)
    return if (color in 0..7) palette["series-$color"] else palette["zinc-400"]
}

/**
 * O DeltaBadge da web: seta e %, verde quando o gasto caiu, rosa quando subiu. [colors] (fundo,
 * tinta) troca o tom: o ritmo usa o do [PaceTone].
 */
@Composable
internal fun DeltaBadge(value: Double?, colors: Pair<Color, Color>? = null) {
    if (value == null || !value.isFinite()) return
    val palette = LocalPalette.current
    val (fill, ink) = colors ?: when (HomePanelsRules.deltaTone(value)) {
        HomePanelsRules.DeltaTone.GOOD -> palette["emerald-50"] to palette["emerald-700"]
        HomePanelsRules.DeltaTone.BAD -> palette["rose-50"] to palette["rose-700"]
        HomePanelsRules.DeltaTone.FLAT -> palette["zinc-100"] to palette["zinc-600"]
    }
    Surface(shape = RoundedCornerShape(50), color = fill) {
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp)) {
            Icon(
                if (HomePanelsRules.deltaUp(value)) AppIcons.ArrowUpRight else AppIcons.ArrowDownRight,
                contentDescription = null,
                tint = ink,
                modifier = Modifier.size(14.dp),
            )
            Text(HomePanelsRules.deltaText(value), color = ink, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
        }
    }
}

// ---- Despesas por categoria ----

@Composable
internal fun CategoriesPanel(panels: HomePanelsDto, hidden: Boolean, onOpenLink: (String) -> Unit) {
    val palette = LocalPalette.current
    val money = { value: BigDecimal? -> PrivacyText.money(value, hidden) }
    val items = panels.categories
    Panel {
        Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            PanelTitleLink(stringResource(R.string.home_categories_title)) { onOpenLink("/planejamento/orcamento") }
            Text(stringResource(R.string.home_categories_description), color = palette.muted, fontSize = 13.sp)
            if (items.isEmpty()) {
                EmptyState(
                    title = stringResource(R.string.home_categories_empty_title),
                    message = stringResource(R.string.home_categories_empty_message),
                )
                return@Column
            }
            val colors = items.indices.map { categoryColor(it, items.size) }
            var selected by remember(items) { mutableStateOf<Int?>(null) }
            Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                DonutChart(items.mapIndexed { index, item -> item.value.toDouble() to colors[index] }, selected = selected)
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    val shown = selected?.let { items.getOrNull(it) }
                    Text(
                        shown?.name ?: stringResource(R.string.home_categories_center),
                        color = palette.muted,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.width(120.dp),
                    )
                    Text(money(shown?.value ?: panels.spendingTotal), color = palette.text, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                }
            }
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                items.forEachIndexed { index, item ->
                    Column(
                        Modifier
                            .fillMaxWidth()
                            .background(if (selected == index) palette.background else Color.Transparent, RoundedCornerShape(12.dp))
                            .padding(horizontal = 4.dp, vertical = 6.dp),
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Box(Modifier.size(10.dp).background(colors[index], CircleShape))
                            Text(
                                item.name,
                                color = palette["zinc-700"],
                                fontSize = 14.sp,
                                fontWeight = FontWeight.Medium,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f).padding(start = 8.dp),
                            )
                            DeltaBadge(item.delta)
                            Text(
                                money(item.value),
                                color = palette.text,
                                fontSize = 14.sp,
                                fontWeight = FontWeight.SemiBold,
                                modifier = Modifier.padding(start = 8.dp),
                            )
                        }
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 6.dp)) {
                            Box(Modifier.weight(1f)) {
                                ProgressBar(HomePanelsRules.share(item.value, panels.spendingTotal), colors[index], height = 4)
                            }
                            Text(
                                PrivacyText.maskAmounts(HomePanelsRules.channelLabel(item.cash, item.credit, item.value), hidden),
                                color = palette.muted,
                                fontSize = 12.sp,
                                modifier = Modifier.padding(start = 8.dp),
                            )
                        }
                    }
                }
            }
        }
    }
}

// ---- Parcelamentos abertos ----

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun InstallmentsPanel(panels: HomePanelsDto, hidden: Boolean, onOpenLink: (String) -> Unit) {
    val palette = LocalPalette.current
    val money = { value: BigDecimal? -> PrivacyText.money(value, hidden) }
    Panel {
        Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                PanelTitleLink(stringResource(R.string.home_installments_title), Modifier.weight(1f)) { onOpenLink("/lancamentos/cartoes") }
                Badge(money(panels.installmentsTotal))
            }
            Text(stringResource(R.string.home_installments_description), color = palette.muted, fontSize = 13.sp)
            if (panels.installments.isEmpty()) {
                EmptyState(
                    title = stringResource(R.string.home_installments_empty_title),
                    message = stringResource(R.string.home_installments_empty_message),
                )
                return@Column
            }
            panels.installments.forEach { item -> InstallmentCard(item, hidden) }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun InstallmentCard(item: InstallmentGroupDto, hidden: Boolean) {
    val palette = LocalPalette.current
    val money = { value: BigDecimal? -> PrivacyText.money(value, hidden) }
    Surface(shape = RoundedCornerShape(12.dp), border = BorderStroke(1.dp, palette.border), color = palette.surface) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(verticalAlignment = Alignment.Top) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(item.description.orEmpty(), color = palette.text, fontWeight = FontWeight.SemiBold, fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Badge(item.cardName ?: stringResource(R.string.home_card_fallback))
                        Badge(stringResource(R.string.home_installments_each, item.remaining, money(item.installmentAmount)))
                    }
                }
                Column(horizontalAlignment = Alignment.End, modifier = Modifier.padding(start = 12.dp)) {
                    Text(money(item.remainingAmount), color = palette.text, fontWeight = FontWeight.Bold, fontSize = 15.sp)
                    Text(stringResource(R.string.home_installments_remaining), color = palette.muted, fontSize = 11.sp, fontWeight = FontWeight.Medium)
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.weight(1f)) {
                    ProgressBar(HomePanelsRules.paidFraction(item.paid, item.totalInstallments), palette["zinc-800"], height = 6)
                }
                Text(
                    stringResource(R.string.home_installments_paid, item.paid, item.totalInstallments),
                    color = palette["zinc-600"],
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.padding(start = 12.dp),
                )
            }
        }
    }
}

// ---- Ritmo de gastos ----

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun PacePanel(panels: HomePanelsDto, hidden: Boolean) {
    val palette = LocalPalette.current
    val money = { value: BigDecimal? -> PrivacyText.money(value, hidden) }
    val pace = panels.pace
    val monthKeys = pace.months.map { it.month }
    val averageLabel = HomePanelsRules.paceAverageLabel(monthKeys)
    // Rosa so bem acima da media (HomeLogic.paceTone); um pouco acima, ambar.
    val tone = HomeLogic.paceTone(pace.currentToDate, pace.averageToDate)
    val badgeColors = when (tone) {
        PaceTone.ALARM -> palette["rose-50"] to palette["rose-700"]
        PaceTone.ABOVE -> palette["amber-50"] to palette["amber-800"]
        PaceTone.ON_AVERAGE -> palette["zinc-100"] to palette["zinc-600"]
        PaceTone.BELOW -> palette["emerald-50"] to palette["emerald-700"]
    }
    Panel {
        Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(stringResource(R.string.home_pace_title), color = palette.text, fontWeight = FontWeight.Bold, fontSize = 16.sp, modifier = Modifier.weight(1f))
                Column(horizontalAlignment = Alignment.End) {
                    Text(stringResource(R.string.home_pace_to_date), color = palette.muted, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        DeltaBadge(pace.vsAverage, badgeColors.takeIf { pace.months.isNotEmpty() })
                        Text(money(pace.currentToDate), color = palette.text, fontWeight = FontWeight.Bold, fontSize = 17.sp)
                    }
                }
            }
            Text(stringResource(R.string.home_pace_description), color = palette.muted, fontSize = 13.sp)
            if (panels.spendingTotal.signum() <= 0 && pace.months.isEmpty()) {
                EmptyState(
                    title = stringResource(R.string.home_pace_empty_title),
                    message = stringResource(R.string.home_pace_empty_message),
                )
                return@Column
            }
            if (pace.months.isNotEmpty()) {
                val difference = (pace.currentToDate - pace.averageToDate).abs()
                val lead = when (tone) {
                    PaceTone.ON_AVERAGE -> stringResource(R.string.home_pace_on_average)
                    PaceTone.BELOW -> stringResource(R.string.home_pace_below, money(difference))
                    PaceTone.ABOVE, PaceTone.ALARM -> stringResource(R.string.home_pace_above, money(difference))
                }
                // Uma linha curta com a cor do tom; a media do mes inteiro, neutra, embaixo.
                Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(
                        stringResource(R.string.home_pace_sentence, lead, pace.todayDay),
                        color = when (tone) {
                            PaceTone.ALARM -> palette.loss
                            PaceTone.ABOVE -> palette["amber-800"]
                            PaceTone.BELOW -> palette["emerald-700"]
                            PaceTone.ON_AVERAGE -> palette["zinc-700"]
                        },
                        fontSize = 14.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Text(
                        stringResource(R.string.home_pace_month_average, money(pace.averageMonth)),
                        color = palette.muted,
                        fontSize = 13.sp,
                    )
                }
                val average = stringResource(R.string.home_pace_average_until, averageLabel, pace.todayDay) to money(pace.averageToDate)
                val perMonth = if (pace.months.size > 1) {
                    pace.months.map { month ->
                        stringResource(R.string.home_pace_month_until, shortMonthLabel(month.month), pace.todayDay) to money(month.toDate)
                    }
                } else {
                    emptyList()
                }
                // Duas por linha, todas do mesmo tamanho.
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    (listOf(average) + perMonth).chunked(2).forEach { pair ->
                        Row(Modifier.height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            pair.forEach { (label, value) -> InlineStat(label, value, Modifier.weight(1f).fillMaxHeight()) }
                            if (pair.size == 1) Spacer(Modifier.weight(1f))
                        }
                    }
                }
            }
            val currentColor = palette["series-0"]
            val averageColor = palette["zinc-400"]
            FlowRow(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                LegendDot(currentColor, stringResource(R.string.home_pace_this_month, shortMonthLabel(panels.month)), line = true)
                if (pace.months.isNotEmpty()) LegendDot(averageColor, averageLabel, line = true)
            }
            val rows = pace.rows
            var selected by remember(rows) { mutableStateOf<Int?>(rows.indexOfFirst { it.day == pace.todayDay }.takeIf { it >= 0 }) }
            GapLineChart(
                labels = rows.map { HomePanelsRules.paceAxisLabel(it.day) },
                series = listOf(
                    LineSeries(rows.map { it.average?.toDouble() }, averageColor),
                    LineSeries(rows.map { it.current?.toDouble() }, currentColor, width = 2.5.dp),
                ),
                // Modo privado: o eixo sem rotulos (usePrivateAxisFormatter).
                tickLabel = if (hidden) ({ _: Double -> "" }) else axisLabel,
                selected = selected,
                onSelect = { selected = it },
            )
            selected?.let { rows.getOrNull(it) }?.let { row ->
                Surface(shape = RoundedCornerShape(12.dp), color = palette.background) {
                    Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(stringResource(R.string.home_pace_day, row.day), color = palette.text, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                        row.current?.let { value ->
                            Row {
                                Text(stringResource(R.string.home_pace_this_month_short), color = palette["zinc-600"], fontSize = 13.sp, modifier = Modifier.weight(1f))
                                Text(money(value), color = palette.text, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                            }
                        }
                        row.average?.let { value ->
                            Row {
                                Text(averageLabel, color = palette["zinc-600"], fontSize = 13.sp, modifier = Modifier.weight(1f))
                                Text(money(value), color = palette.text, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                            }
                        }
                    }
                }
            }
        }
    }
}
