package br.financas.app.ui.login

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LoginFormTest {

    @Test
    fun campoVazioMantemAChaveGuardada() {
        assertNull(LoginForm.deviceKeyToSave("", "guardada"))
        assertNull(LoginForm.deviceKeyToSave("   ", "guardada"))
    }

    @Test
    fun aMesmaChaveNaoRegrava() {
        assertNull(LoginForm.deviceKeyToSave(" guardada ", "guardada"))
    }

    @Test
    fun chaveNovaEGuardadaSemEspacos() {
        assertEquals("nova", LoginForm.deviceKeyToSave("  nova\n", "guardada"))
        assertEquals("primeira", LoginForm.deviceKeyToSave("primeira", ""))
    }

    @Test
    fun semChaveGuardadaNadaASalvarComCampoVazio() {
        assertNull(LoginForm.deviceKeyToSave("", ""))
    }

    @Test
    fun campoDaChaveSoAbreSemChaveOuAoTrocar() {
        // Antes de ler a guardada: nada (nao pisca aberto e fecha).
        assertFalse(LoginForm.showKeyField(known = false, hasStored = false, editing = false))
        assertTrue(LoginForm.showKeyField(known = true, hasStored = false, editing = false))
        assertFalse(LoginForm.showKeyField(known = true, hasStored = true, editing = false))
        assertTrue(LoginForm.showKeyField(known = true, hasStored = true, editing = true))
    }
}
