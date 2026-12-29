package br.financas.app.rules

/**
 * O padrao "de hoje" de uma tela (o mes, o ano, a data de um formulario) quando o dia vira. As abas
 * guardam o ViewModel enquanto o app vive (NativeActivity, openTab), e ele passa dias no fundo: o
 * padrao de quando a tela abriu ([before]) da lugar ao de agora ([now]); o que o dono escolheu
 * ([shown] diferente do padrao) fica. Na web a pagina nasce de novo a cada visita.
 */
fun <T> followToday(shown: T, before: T, now: T): T = if (shown == before) now else shown
