package br.financas.app.ui.components

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.SheetState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.layout
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import br.financas.app.R
import br.financas.app.ui.theme.LocalPalette

/**
 * O Sheet de components/ui.jsx: titulo, o conteudo rolando e o rodape (Cancelar/Salvar) sempre
 * a vista, acima do teclado. Fecha pelo voltar, pelo fundo e arrastando ([onDismiss]).
 *
 * Com o teclado aberto o conteudo costuma nao caber: ele rola entre o titulo e o rodape (cada
 * campo com a sua altura) e uma linha marca a borda enquanto ha mais para cima ou para baixo;
 * sem ela, os rotulos do fim pareciam campos achatados sob o Salvar. O sheet nao sobe atras da
 * barra de status. [scrollState]: para a tela rolar ao topo (um erro que aparece la em cima).
 *
 * [error]: o erro do Salvar, logo acima do rodape, sempre a vista (no alto do conteudo ele ficava
 * escondido de quem rolou ate o fim e tocou Salvar: parecia que o botao nao fazia nada).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AppSheet(
    title: String,
    sheetState: SheetState,
    onDismiss: () -> Unit,
    footer: @Composable () -> Unit,
    scrollState: ScrollState = rememberScrollState(),
    error: String = "",
    onDismissError: (() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val palette = LocalPalette.current
    val topInset = WindowInsets.safeDrawing.only(WindowInsetsSides.Top).getTop(LocalDensity.current)
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = palette.surface,
        contentColor = palette.text,
    ) {
        Column(
            Modifier
                .fillMaxWidth()
                .maxHeightMinus(topInset)
                .padding(horizontal = 20.dp),
        ) {
            Text(
                text = title,
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.ExtraBold,
                color = palette.text,
            )
            ScrollEdge(visible = scrollState.canScrollBackward, atTop = false)
            Column(
                modifier = Modifier
                    .weight(1f, fill = false)
                    .verticalScroll(scrollState),
                content = content,
            )
            ScrollEdge(visible = scrollState.canScrollForward, atTop = true)
            AlertMessage(
                message = error,
                dismissLabel = stringResource(R.string.lanc_dismiss),
                onDismiss = onDismissError,
                modifier = Modifier.padding(bottom = 12.dp),
            )
            footer()
            Spacer(Modifier.height(16.dp))
        }
    }
}

/**
 * Os 16 dp entre o conteudo e o titulo/rodape; [visible]: ha conteudo escondido daquele lado, e
 * uma linha fina (na borda do conteudo: [atTop] = no alto do espaco) mostra que ele continua.
 */
@Composable
private fun ScrollEdge(visible: Boolean, atTop: Boolean) {
    val palette = LocalPalette.current
    Box(Modifier.fillMaxWidth().height(16.dp)) {
        if (visible) {
            Box(
                Modifier
                    .align(if (atTop) Alignment.TopCenter else Alignment.BottomCenter)
                    .fillMaxWidth()
                    .height(1.dp)
                    .background(palette.border),
            )
        }
    }
}

/** Tira [px] da altura maxima: o sheet alto para abaixo da barra de status, nao atras dela. */
private fun Modifier.maxHeightMinus(px: Int): Modifier = layout { measurable, constraints ->
    val bounded = constraints.hasBoundedHeight && px > 0
    val limited = if (bounded) {
        constraints.copy(maxHeight = (constraints.maxHeight - px).coerceAtLeast(constraints.minHeight))
    } else {
        constraints
    }
    val placeable = measurable.measure(limited)
    layout(placeable.width, placeable.height) { placeable.placeRelative(0, 0) }
}
