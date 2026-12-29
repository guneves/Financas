package br.financas.app.outbox;

/**
 * As trocas de usuario neste aparelho: "<desde, epoch em ms> <usuario>" por linha, da mais antiga a
 * mais nova. Diz de quem era o app num instante passado: uma notificacao de banco ainda na bandeja,
 * relida quando o Android religa o leitor, e de quem estava no app quando ela chegou, nao de quem
 * entrou depois. Vazio enquanto so um usuario entrou. Puro: OwnerLogTest.
 */
final class OwnerLog {

    /** Trocas guardadas: uma notificacao nao fica na bandeja por tantas. */
    static final int MAX = 20;

    private OwnerLog() {}

    /** O registro depois de {@code user} entrar; {@code previous} e o dono ate agora ("" = ninguem). */
    static String record(String log, String previous, String user, long now) {
        if (previous.isEmpty() || previous.equals(user)) return log;
        String next = (log.isEmpty() ? "0 " + previous : log) + "\n" + now + " " + user;
        String[] lines = next.split("\n");
        if (lines.length <= MAX) return next;
        StringBuilder kept = new StringBuilder();
        for (int index = lines.length - MAX; index < lines.length; index++) {
            if (kept.length() > 0) kept.append('\n');
            kept.append(lines[index]);
        }
        return kept.toString();
    }

    /** De quem era o app em {@code when}; sem trocas anotadas, {@code current}. */
    static String ownerAt(String log, String current, long when) {
        if (log.isEmpty()) return current;
        String owner = null;
        for (String line : log.split("\n")) {
            int space = line.indexOf(' ');
            // A primeira linha vale para tudo o que veio antes dela.
            if (owner == null || Long.parseLong(line.substring(0, space)) <= when) owner = line.substring(space + 1);
        }
        return owner;
    }
}
