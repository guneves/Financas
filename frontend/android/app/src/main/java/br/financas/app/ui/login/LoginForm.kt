package br.financas.app.ui.login

/** As regras puras do login (testadas na JVM). */
object LoginForm {

    /**
     * A chave de acesso remoto a guardar ao Entrar, ou null para manter a guardada ([stored]). O
     * campo comeca vazio (a chave guardada nunca volta para a tela): vazio mantem a guardada, e a
     * mesma chave colada de novo nao regrava.
     */
    fun deviceKeyToSave(typed: String, stored: String): String? {
        val key = typed.trim()
        return if (key.isEmpty() || key == stored) null else key
    }

    /**
     * O campo da chave aparece aberto: sem chave guardada, ou depois de "Trocar chave de acesso"
     * (ou de o servidor recusar a guardada). [known]: a leitura da guardada ja terminou.
     */
    fun showKeyField(known: Boolean, hasStored: Boolean, editing: Boolean): Boolean =
        known && (!hasStored || editing)
}
