package br.financas.app.ui.components

import androidx.annotation.StringRes
import androidx.compose.runtime.Composable
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.sp

/** Regras puras de texto da tela: singular/plural sem "(s)" e o teto da escala da fonte. */
object TextLogic {
    /**
     * O singular so com 1 (ou -1): "1 conta", "0 contas", "3 contas". Nao usa o <plurals> do
     * Android de proposito: em portugues ele trata o 0 como singular ("0 conta").
     */
    fun <T> pickPlural(count: Int, one: T, other: T): T = if (count == 1 || count == -1) one else other

    /**
     * O tamanho em sp que, com a fonte do sistema em [fontScale], aparece como [size] vezes no
     * maximo [maxScale]: a barra de baixo cresce com a fonte do sistema, mas so ate caber.
     */
    fun cappedSp(size: Float, fontScale: Float, maxScale: Float): Float {
        if (fontScale <= 0f) return size
        return size * minOf(fontScale, maxScale) / fontScale
    }
}

/** O texto de uma contagem: a string [one] com 1, a [other] com qualquer outro numero; as duas com %1$d. */
@Composable
fun countText(count: Int, @StringRes one: Int, @StringRes other: Int): String =
    stringResource(TextLogic.pickPlural(count, one, other), count)

/** [size] com a escala da fonte do sistema limitada a [maxScale] (ver [TextLogic.cappedSp]). */
@Composable
fun cappedFontSize(size: Float, maxScale: Float): TextUnit =
    TextLogic.cappedSp(size, LocalDensity.current.fontScale, maxScale).sp
