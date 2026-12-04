package br.financas.app.ui.lancamentos

import androidx.compose.material3.Snackbar
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.res.stringResource
import br.financas.app.R
import br.financas.app.ui.theme.LocalPalette
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Mostra os toasts de [notices] em [snackbar]. Um com `undoId` leva "Desfazer" por
 * UndoLogic.WINDOW_MS; tocado, [onUndo] pede a volta. Os outros, o toast curto de sempre.
 */
@Composable
fun NoticeEffect(notices: Flow<LancNotice>, snackbar: SnackbarHostState, onUndo: (LancNotice) -> Unit) {
    val haptic = LocalHapticFeedback.current
    val undoLabel = stringResource(R.string.lanc_undo)
    LaunchedEffect(notices, snackbar) {
        notices.collect { notice ->
            haptic.performHapticFeedback(HapticFeedbackType.LongPress)
            if (notice.undoId == null) {
                snackbar.showSnackbar(notice.message)
            } else {
                // Indefinido com prazo: o cancelamento do showSnackbar tira o toast da tela.
                val result = withTimeoutOrNull(UndoLogic.WINDOW_MS) {
                    snackbar.showSnackbar(notice.message, actionLabel = undoLabel, duration = SnackbarDuration.Indefinite)
                }
                if (result == SnackbarResult.ActionPerformed) onUndo(notice)
            }
        }
    }
}

/**
 * O SnackbarHost de Extrato e Cartoes: o fundo invertido; o "Desfazer" no verde invertido
 * (emerald-100: claro sobre o fundo escuro no tema claro, escuro sobre o claro no escuro).
 */
@Composable
fun LancSnackbarHost(snackbar: SnackbarHostState) {
    val palette = LocalPalette.current
    SnackbarHost(snackbar) { data ->
        Snackbar(
            snackbarData = data,
            containerColor = palette["zinc-900"],
            contentColor = palette["zinc-50"],
            actionColor = palette["emerald-100"],
        )
    }
}
