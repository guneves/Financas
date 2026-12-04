package br.financas.app.ui.login

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import br.financas.app.R
import br.financas.app.ui.components.AlertMessage
import br.financas.app.ui.components.AlertTone
import br.financas.app.ui.components.AppButton
import br.financas.app.ui.components.AppIcons
import br.financas.app.ui.components.AppTextField
import br.financas.app.ui.components.ButtonVariant
import br.financas.app.ui.components.Field
import br.financas.app.ui.components.Panel
import br.financas.app.ui.theme.LocalPalette

/**
 * Entrar (00-shell.md, "Login"): e-mail e senha, o erro do servidor como chegou. [expired]: a
 * sessao caiu por um 401, e a fila do aparelho continua guardada.
 *
 * O cartao fica no alto, nao centrado: centrado, ele pulava quando o teclado abria e o toque caia
 * no campo errado. Com a chave de acesso remoto ja guardada, o formulario e so e-mail e senha (o
 * Enter da senha entra); "Trocar chave de acesso" abre o campo da chave.
 */
@Composable
fun LoginScreen(viewModel: LoginViewModel, expired: Boolean, onSignedIn: () -> Unit) {
    val palette = LocalPalette.current
    val keyboard = LocalSoftwareKeyboardController.current
    val keyFocus = remember { FocusRequester() }
    var showPassword by rememberSaveable { mutableStateOf(false) }
    val submit: () -> Unit = {
        keyboard?.hide()
        viewModel.submit(onSignedIn)
    }
    val showKeyField = viewModel.showKeyField

    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = Modifier
            .fillMaxSize()
            .background(palette.background)
            .windowInsetsPadding(WindowInsets.safeDrawing)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
    ) {
        Spacer(Modifier.height(32.dp))
        Column(Modifier.widthIn(max = 420.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(20.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier.size(40.dp).background(palette.brand, RoundedCornerShape(12.dp)),
                ) {
                    Text("F", color = palette.brandInk, fontWeight = FontWeight.ExtraBold, fontSize = 18.sp)
                }
                Text(
                    stringResource(R.string.login_brand),
                    color = palette.text,
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 22.sp,
                    modifier = Modifier.padding(start = 12.dp),
                )
            }
            Panel {
                Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                    Text(stringResource(R.string.login_title), style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.ExtraBold, color = palette.text)
                    if (expired && viewModel.error.isEmpty()) {
                        AlertMessage(stringResource(R.string.login_session_expired), AlertTone.INFO, stringResource(R.string.home_dismiss_error))
                    }
                    AlertMessage(viewModel.error, AlertTone.DANGER, stringResource(R.string.home_dismiss_error))
                    Field(stringResource(R.string.login_email)) {
                        AppTextField(
                            value = viewModel.email,
                            onValueChange = { viewModel.email = it },
                            keyboardType = KeyboardType.Email,
                        )
                    }
                    Field(stringResource(R.string.login_password)) {
                        val eyeLabel = stringResource(if (showPassword) R.string.login_hide_password else R.string.login_show_password)
                        AppTextField(
                            value = viewModel.password,
                            onValueChange = { viewModel.password = it },
                            password = true,
                            passwordVisible = showPassword,
                            // Com o campo da chave a seguir, Proximo vai a ele; senao o Enter entra.
                            imeAction = if (showKeyField) ImeAction.Next else ImeAction.Done,
                            onImeAction = if (showKeyField) ({ focusOn(keyFocus) }) else submit,
                            trailingIcon = {
                                IconButton(onClick = { showPassword = !showPassword }) {
                                    Icon(
                                        imageVector = if (showPassword) AppIcons.EyeOff else AppIcons.Eye,
                                        contentDescription = eyeLabel,
                                        tint = palette["zinc-700"],
                                        modifier = Modifier.size(20.dp),
                                    )
                                }
                            },
                        )
                    }
                    if (showKeyField) {
                        // "Trocar chave" acabou de abrir o campo: o foco vai a ele para colar.
                        if (viewModel.hasStoredKey) {
                            LaunchedEffect(Unit) { focusOn(keyFocus) }
                        }
                        Field(stringResource(R.string.device_key_label), hint = stringResource(R.string.device_key_hint)) {
                            AppTextField(
                                value = viewModel.deviceKey,
                                onValueChange = { viewModel.deviceKey = it },
                                password = true,
                                focusRequester = keyFocus,
                                imeAction = ImeAction.Done,
                                onImeAction = submit,
                            )
                        }
                    }
                    AppButton(
                        stringResource(R.string.login_submit),
                        submit,
                        Modifier.fillMaxWidth(),
                        loading = viewModel.busy,
                    )
                    if (viewModel.keyKnown && !showKeyField) {
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                            Text(
                                stringResource(R.string.device_key_stored),
                                style = MaterialTheme.typography.bodySmall,
                                color = palette.muted,
                                modifier = Modifier.weight(1f),
                            )
                            AppButton(
                                stringResource(R.string.device_key_change),
                                { viewModel.editingKey = true },
                                variant = ButtonVariant.SUBTLE,
                            )
                        }
                    }
                }
            }
        }
    }
}

/** Passa o foco ao campo; um campo que ainda nao esta na tela e ignorado. */
private fun focusOn(target: FocusRequester) {
    try {
        target.requestFocus()
    } catch (ignored: IllegalStateException) {
        // Ainda nao composto.
    }
}
