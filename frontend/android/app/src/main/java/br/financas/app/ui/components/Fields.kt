package br.financas.app.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.DatePicker
import androidx.compose.material3.DatePickerDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberDatePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.sp
import androidx.compose.ui.unit.isSpecified
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.layout.Layout
import br.financas.app.core.formatDateBR
import br.financas.app.core.parseLocalDate
import br.financas.app.ui.theme.LocalPalette
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset

/** O Field de components/ui.jsx: o rotulo (e a dica abaixo dele) sobre o campo. */
@Composable
fun Field(
    label: String,
    modifier: Modifier = Modifier,
    hint: String? = null,
    content: @Composable () -> Unit,
) {
    val palette = LocalPalette.current
    Column(modifier = modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        // O aviso vai abaixo do rotulo, nao ao lado: numa Row o aviso (sem peso) era medido
        // primeiro, ficava com a largura toda e o rotulo quebrava letra por letra.
        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                text = label,
                style = MaterialTheme.typography.labelLarge,
                fontWeight = FontWeight.SemiBold,
                color = palette["zinc-700"],
            )
            if (hint != null) {
                Text(
                    text = hint,
                    style = MaterialTheme.typography.labelMedium,
                    color = palette.muted,
                )
            }
        }
        content()
    }
}

private val FieldShape = RoundedCornerShape(14.dp)

/**
 * Um campo de texto do app (o app-input da web), 56 dp de altura, cores do tema. [imeAction] e
 * [onImeAction]: a tecla de acao do teclado (Proximo por padrao; Concluido no ultimo campo, que
 * grava). [passwordVisible] mostra a senha digitada; [trailingIcon] vai a direita (o olho).
 */
@Composable
fun AppTextField(
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    placeholder: String? = null,
    keyboardType: KeyboardType = KeyboardType.Text,
    textStyle: TextStyle = MaterialTheme.typography.bodyLarge,
    focusRequester: FocusRequester? = null,
    contentDescription: String? = null,
    password: Boolean = false,
    imeAction: ImeAction = ImeAction.Next,
    onImeAction: (() -> Unit)? = null,
    passwordVisible: Boolean = false,
    trailingIcon: (@Composable () -> Unit)? = null,
) {
    val palette = LocalPalette.current
    var fieldModifier = modifier.fillMaxWidth().heightIn(min = 56.dp)
    if (focusRequester != null) fieldModifier = fieldModifier.focusRequester(focusRequester)
    if (contentDescription != null) fieldModifier = fieldModifier.semantics { this.contentDescription = contentDescription }
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        modifier = fieldModifier,
        singleLine = true,
        textStyle = textStyle.copy(color = palette.text),
        placeholder = if (placeholder != null) {
            { Text(placeholder, style = textStyle, color = palette["zinc-400"]) }
        } else {
            null
        },
        keyboardOptions = KeyboardOptions(
            keyboardType = if (password) KeyboardType.Password else keyboardType,
            imeAction = imeAction,
        ),
        // Sem [onImeAction], a tecla faz o padrao (Proximo passa ao campo seguinte).
        keyboardActions = if (onImeAction != null) KeyboardActions(onAny = { onImeAction() }) else KeyboardActions.Default,
        visualTransformation = if (password && !passwordVisible) PasswordVisualTransformation() else VisualTransformation.None,
        trailingIcon = trailingIcon,
        shape = FieldShape,
        colors = OutlinedTextFieldDefaults.colors(
            focusedBorderColor = palette.accent,
            unfocusedBorderColor = palette["zinc-300"],
            focusedContainerColor = palette.surface,
            unfocusedContainerColor = palette.surface,
            cursorColor = palette.accent,
        ),
    )
}

/** Uma opcao de [SelectField]: o valor enviado e o texto mostrado. */
data class SelectOption(val value: String, val label: String)

/**
 * O app-select da web: mostra a opcao escolhida e abre a lista. [placeholder] ("Selecione...")
 * e a primeira opcao, de valor "", como o <option value=""> do HTML; null = sem ela.
 */
@Composable
fun SelectField(
    value: String,
    options: List<SelectOption>,
    onSelect: (String) -> Unit,
    modifier: Modifier = Modifier,
    placeholder: String? = null,
    contentDescription: String? = null,
) {
    val palette = LocalPalette.current
    var expanded by remember { mutableStateOf(false) }
    val focusManager = LocalFocusManager.current
    val selected = options.firstOrNull { it.value == value }
    Box(modifier = modifier.fillMaxWidth()) {
        Surface(
            // Tira o foco do campo de texto: o teclado fecha e nao cobre a lista nem o resto do sheet.
            onClick = {
                focusManager.clearFocus()
                expanded = true
            },
            shape = FieldShape,
            color = palette.surface,
            border = BorderStroke(1.dp, palette["zinc-300"]),
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 56.dp)
                .semantics {
                    role = Role.Button
                    if (contentDescription != null) {
                        this.contentDescription = contentDescription
                        // O rotulo toma o lugar do texto no leitor de tela: a escolha vai como estado.
                        stateDescription = selected?.label ?: placeholder.orEmpty()
                    }
                },
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 16.dp),
            ) {
                Text(
                    text = selected?.label ?: placeholder.orEmpty(),
                    style = MaterialTheme.typography.bodyLarge,
                    color = if (selected != null) palette.text else palette.muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Text(text = "\u25BE", color = palette.muted, style = MaterialTheme.typography.bodyLarge)
            }
        }
        DropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
        ) {
            val all = if (placeholder != null) listOf(SelectOption("", placeholder)) + options else options
            all.forEach { option ->
                DropdownMenuItem(
                    text = {
                        Text(
                            text = option.label,
                            color = if (option.value.isEmpty()) palette.muted else palette.text,
                            fontWeight = if (option.value == value) FontWeight.Bold else FontWeight.Normal,
                        )
                    },
                    onClick = {
                        expanded = false
                        onSelect(option.value)
                    },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
            }
        }
    }
}

/**
 * O <input type="date"> da web: mostra dd/mm/aaaa e abre o calendario. [value] e [onChange] em
 * AAAA-MM-DD (o que o servidor recebe).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DateField(
    value: String,
    onChange: (String) -> Unit,
    confirmLabel: String,
    cancelLabel: String,
    modifier: Modifier = Modifier,
    contentDescription: String? = null,
    placeholder: String? = null,
    clearLabel: String? = null,
    onClear: (() -> Unit)? = null,
) {
    val palette = LocalPalette.current
    var open by remember { mutableStateOf(false) }
    val focusManager = LocalFocusManager.current
    Row(verticalAlignment = Alignment.CenterVertically, modifier = modifier.fillMaxWidth()) {
    Surface(
        onClick = {
            focusManager.clearFocus()
            open = true
        },
        shape = FieldShape,
        color = palette.surface,
        border = BorderStroke(1.dp, palette["zinc-300"]),
        modifier = Modifier
            .weight(1f)
            .heightIn(min = 56.dp)
            .semantics {
                role = Role.Button
                if (contentDescription != null) {
                    this.contentDescription = contentDescription
                    stateDescription = formatDateBR(value, "").ifEmpty { placeholder.orEmpty() }
                }
            },
    ) {
        Box(contentAlignment = Alignment.CenterStart, modifier = Modifier.padding(horizontal = 16.dp, vertical = 16.dp)) {
            val shown = formatDateBR(value, "")
            Text(
                text = shown.ifEmpty { placeholder.orEmpty() },
                style = MaterialTheme.typography.bodyLarge,
                color = if (shown.isEmpty()) palette["zinc-400"] else palette.text,
                maxLines = 1,
            )
        }
    }
    // Uma data opcional: o X a apaga (volta ao placeholder).
    if (onClear != null && value.isNotEmpty()) {
        Surface(
            onClick = onClear,
            shape = RoundedCornerShape(12.dp),
            color = palette.background,
            modifier = Modifier.padding(start = 8.dp).size(48.dp).semantics { this.contentDescription = clearLabel ?: "" },
        ) {
            Box(contentAlignment = Alignment.Center) {
                Text("\u00D7", style = MaterialTheme.typography.titleLarge, color = palette["zinc-700"])
            }
        }
    }
    }
    if (open) {
        val initial = parseLocalDate(value) ?: LocalDate.now()
        val state = rememberDatePickerState(
            initialSelectedDateMillis = initial.atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli(),
        )
        DatePickerDialog(
            onDismissRequest = { open = false },
            confirmButton = {
                // Digitando (o lapis do calendario) uma data pela metade ou que nao existe nao ha escolha:
                // o botao espera, em vez de fechar e deixar a data de antes no campo.
                TextButton(enabled = state.selectedDateMillis != null, onClick = {
                    state.selectedDateMillis?.let { millis ->
                        onChange(Instant.ofEpochMilli(millis).atZone(ZoneOffset.UTC).toLocalDate().toString())
                    }
                    open = false
                }) { Text(confirmLabel) }
            },
            dismissButton = {
                TextButton(onClick = { open = false }) { Text(cancelLabel) }
            },
        ) {
            DatePicker(state = state)
        }
    }
}

/**
 * O SegmentedControl de components/ui.jsx: opcoes lado a lado, a escolhida em destaque.
 * 48 dp de altura, cada rotulo numa linha so e centrado na sua pilula.
 *
 * As larguras saem de [segmentWidths]: iguais quando todos os rotulos cabem assim; senao cada
 * segmento fica com a largura do seu rotulo e a sobra e dividida (com pesos iguais, "Tesouro
 * Direto" quebrava em duas linhas encostadas na borda da pilula). Se nem assim cabe, o texto
 * encolhe ate [SEGMENT_MIN_FONT].
 */
@Composable
fun SegmentedChoice(
    items: List<SelectOption>,
    value: String,
    onChange: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val palette = LocalPalette.current
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        color = palette["zinc-100"],
    ) {
        Layout(
            modifier = Modifier.padding(4.dp),
            content = {
                items.forEach { item ->
                    val active = item.value == value
                    Surface(
                        selected = active,
                        onClick = { onChange(item.value) },
                        shape = RoundedCornerShape(12.dp),
                        color = if (active) palette.surface else palette["zinc-100"],
                        contentColor = if (active) palette.text else palette["zinc-600"],
                        modifier = Modifier.heightIn(min = 48.dp),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            SegmentLabel(item.label)
                        }
                    }
                }
            },
        ) { measurables, constraints ->
            val count = measurables.size
            if (count == 0) return@Layout layout(constraints.minWidth, constraints.minHeight) {}
            val gap = SEGMENT_GAP.roundToPx()
            val natural = measurables.map { it.maxIntrinsicWidth(Constraints.Infinity) }
            val available = if (constraints.hasBoundedWidth) constraints.maxWidth - gap * (count - 1) else natural.sum()
            val widths = segmentWidths(natural, available)
            val height = measurables.indices
                .maxOf { measurables[it].maxIntrinsicHeight(widths[it]) }
                .coerceIn(constraints.minHeight, constraints.maxHeight)
            val placeables = measurables.mapIndexed { index, measurable -> measurable.measure(Constraints.fixed(widths[index], height)) }
            val width = (widths.sum() + gap * (count - 1)).coerceIn(constraints.minWidth, constraints.maxWidth)
            layout(width, height) {
                var x = 0
                placeables.forEach { placeable ->
                    placeable.placeRelative(x, 0)
                    x += placeable.width + gap
                }
            }
        }
    }
}

private val SEGMENT_GAP = 4.dp
private val SEGMENT_MIN_FONT = 11.sp

/** Um rotulo de [SegmentedChoice]: uma linha, centrado, com folga das bordas; encolhe se nao cabe. */
@Composable
private fun SegmentLabel(text: String) {
    val style = MaterialTheme.typography.labelLarge
    val start = if (style.fontSize.isSpecified) style.fontSize else 14.sp
    var size by remember(text, start) { mutableStateOf(start) }
    Text(
        text = text,
        style = style,
        fontSize = size,
        fontWeight = FontWeight.SemiBold,
        textAlign = TextAlign.Center,
        maxLines = 1,
        softWrap = false,
        overflow = TextOverflow.Ellipsis,
        modifier = Modifier.padding(horizontal = 10.dp),
        onTextLayout = { layout ->
            if (layout.didOverflowWidth && size.value > SEGMENT_MIN_FONT.value) {
                size = (size.value - 1f).coerceAtLeast(SEGMENT_MIN_FONT.value).sp
            }
        },
    )
}

/**
 * As larguras (px) dos segmentos de [SegmentedChoice], que somam exatamente [available]:
 * iguais quando o maior rotulo ([natural], a largura de cada um) cabe na parte igual; senao a
 * largura de cada um mais a sobra dividida igualmente; se nem os rotulos cabem, proporcionais a
 * eles (o texto encolhe). O resto do arredondamento vai para o ultimo.
 */
internal fun segmentWidths(natural: List<Int>, available: Int): List<Int> {
    if (natural.isEmpty()) return emptyList()
    val count = natural.size
    val room = available.coerceAtLeast(0)
    val total = natural.sum()
    val raw = when {
        natural.max() * count <= room || total <= 0 -> List(count) { room / count }
        total <= room -> natural.map { it + (room - total) / count }
        else -> natural.map { (it.toLong() * room / total).toInt() }
    }
    return raw.toMutableList().also { it[count - 1] += room - raw.sum() }
}
