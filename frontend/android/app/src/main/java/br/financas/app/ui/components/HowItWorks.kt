package br.financas.app.ui.components

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import br.financas.app.R
import br.financas.app.ui.theme.LocalPalette

/**
 * "Como funciona": a explicacao longa fica fechada atras de uma linha de 48 dp, para os numeros
 * virem primeiro. Aberta ou fechada sobrevive a troca de aba.
 */
@Composable
fun HowItWorks(text: String, modifier: Modifier = Modifier) {
    val palette = LocalPalette.current
    var open by rememberSaveable { mutableStateOf(false) }
    Column(modifier) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            modifier = Modifier
                .heightIn(min = 48.dp)
                .clickable(role = Role.Button) { open = !open }
                .expandedState(open),
        ) {
            Icon(AppIcons.Info, null, tint = palette.muted, modifier = Modifier.size(16.dp))
            Text(stringResource(R.string.plan_how_it_works), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = palette["zinc-600"])
            Icon(AppIcons.ChevronDown, null, tint = palette.muted, modifier = Modifier.size(16.dp).rotate(if (open) 180f else 0f))
        }
        if (open) Text(text, fontSize = 13.sp, color = palette["zinc-600"], modifier = Modifier.padding(bottom = 8.dp))
    }
}
