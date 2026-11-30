package br.financas.app.notify;

import org.json.JSONException;
import org.json.JSONObject;

import java.text.Normalizer;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.TimeZone;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Os parsers das notificacoes dos bancos (mobile-docs/steps-to-production.md, Fase 6, passo 4),
 * sem Android. Testados na JVM (NotifyParsersTest) contra a captura do dono de 2026-10-17.
 *
 * Le uma notificacao guardada (NotifyRules.Captured) e devolve so os campos que o servidor
 * aceita em POST /api/inbox/detections (services/inbox.py, parse_detection): tipo, valor em
 * centavos, estabelecimento, cartao, parcelas e, num Pix ou transferencia, quem esta do outro
 * lado (nome, os digitos visiveis do CPF mascarado, a instituicao). O texto nunca sai daqui.
 *
 * Regras de todo parser (o plano da Fase 6):
 * - fragmentos (`R$ <valor>`, `em <local>`, `para <nome>`), nunca a frase inteira: uma
 *   preposicao trocada nao quebra a leitura;
 * - os tipos negativos primeiro (negada, estorno, cancelada), antes de "compra" ou "aprovada"
 *   marcarem o texto como compra;
 * - o valor e o da frase do movimento, nao o primeiro `R$`: o texto pode trazer saldo ou limite;
 * - valor sem estabelecimento ainda e deteccao, com o estabelecimento vazio.
 *
 * Onde o texto mora muda de banco para banco: o BB e o Itau usam bigText/text; o BTG deixa os
 * dois vazios e poe tudo em android.infoText (layout proprio). O texto lido junta titulo, texto,
 * texto longo, infoText e as linhas de uma notificacao em lista.
 *
 * O Samsung Wallet so trata pagamento com cartao (dono, 2026-10-17): dele saem compras e
 * negadas, nunca Pix, transferencia ou estorno. Quando o banco tambem notifica a compra, o
 * servidor fica com a do banco (o pareamento de services/inbox.py). Na captura de 2026-10-22 o
 * formato e outro: o titulo e o nome do cartao ("BTG Pactual Banking", "Card used for Meal and
 * Voucher" = o Flash) e o texto e so "<LUGAR> R$ <valor>", com um espaco sem quebra (U+00A0)
 * depois do R$. O nome do cartao vai como card_name; o servidor tira dele o emissor.
 */
public final class NotifyParsers {

    public static final String CREDIT_PURCHASE = "CREDIT_PURCHASE";
    public static final String DEBIT_PURCHASE = "DEBIT_PURCHASE";
    /** Compra que nao diz credito nem debito: o dono decide no Aprovar. */
    public static final String PURCHASE = "PURCHASE";
    public static final String PIX_OUT = "PIX_OUT";
    public static final String PIX_IN = "PIX_IN";
    public static final String TRANSFER_OUT = "TRANSFER_OUT";
    public static final String TRANSFER_IN = "TRANSFER_IN";
    public static final String REFUND = "REFUND";
    public static final String DECLINED = "DECLINED";

    /** O que o parser leu de uma notificacao. */
    public static final class Parsed {
        public String kind;
        public long amountCents;
        public String currency = "BRL";
        public String merchant;
        public String cardLast4;
        public int installments = 1;
        public String counterparty;
        public String counterpartyDoc;
        public String counterpartyBank;
        /** O nome do cartao que a notificacao mostra (o titulo do Samsung Wallet). */
        public String cardName;
        /** Compra no exterior ou em outra moeda: o R$ e a estimativa do banco. */
        public boolean international;
    }

    private static final Pattern AMOUNT = Pattern.compile("R\\$\\s*(\\d{1,3}(?:\\.\\d{3})*|\\d+),(\\d{2})");
    private static final Pattern CARD_LAST4 = Pattern.compile("(?:final|terminado em|\\*{2,4})\\s*(\\d{4})\\b");
    private static final Pattern INSTALLMENTS = Pattern.compile("(?:em\\s+)?(\\d{1,2})\\s*(?:x\\b|parcelas)");
    /** "3x de R$ 50,00": o valor da parcela, nao o da compra. */
    private static final Pattern PER_INSTALLMENT = Pattern.compile(
        "(\\d{1,2})\\s*[xX]\\s*(?:de\\s+)?(R\\$\\s*(?:\\d{1,3}(?:\\.\\d{3})*|\\d+),\\d{2})");
    /** CPF mascarado: ***.378.195-** ou XXX.378.195-XX. Os seis do meio sao o que se ve. */
    private static final Pattern MASKED_CPF = Pattern.compile("[\\dXx*•]{3}\\.(\\d{3})\\.(\\d{3})-[\\dXx*•]{2}");
    /** O Samsung Wallet de 2026-10: "CANTINA DO VALE R$ 14,20", uma linha so. */
    private static final Pattern SAMSUNG_LINE = Pattern.compile(
        "^(.+?)\\s+R\\$\\s*(?:\\d{1,3}(?:\\.\\d{3})*|\\d+),\\d{2}\\s*$");
    /** "Que ótimo! Fulano R Silva, CPF/CNPJ ***.123.456-** , enviou um Pix" (BB, Pix recebido). */
    private static final Pattern NAME_BEFORE_DOC = Pattern.compile(
        "(?:^|[!?:]\\s+|\\.\\s+|\\n)([a-z][^,!?:.\\n]{1,80}?),\\s*(?:cpf|cnpj)\\b");
    private static final Pattern INSTITUTION = Pattern.compile(
        "institui[cç][aã]o:?\\s+([^,\\n]+?)(?=,|\\s+[aà]s\\s+\\d|\\.?\\s*$|\\n)",
        Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE);

    // Palavras perto do valor que dizem que ele e o do movimento.
    private static final Pattern MOVEMENT_WORDS = Pattern.compile(
        "(compra|pix|valor|enviou|enviad|recebeu|recebid|transfer|ted|estorn|pagamento|debito|credito|de|no|em)\\s*$");
    // ... e as que dizem que nao e (saldo, limite).
    private static final Pattern BALANCE_WORDS = Pattern.compile("(saldo|limite|disponivel|fatura atual)[^.]{0,25}$");

    /** "Pagamento da fatura aprovado": a Pluggy traz o pagamento da fatura, nunca o aviso. */
    private static final Pattern INVOICE = Pattern.compile("\\bfatura\\b");
    private static final Pattern PAID = Pattern.compile("\\b(pagamento|pago|paga|quitada)\\b");
    /** A ordem, o provento, a aplicacao: o que a corretora avisa e nao e Pix/TED. */
    private static final Pattern INVESTMENT_WORDS = Pattern.compile(
        "\\b(aplicac(ao|oes)|resgates?|cdbs?|lcis?|lcas?|tesouro\\s+direto|fundos?\\s+de\\s+investimento"
            + "|ordem\\s+de\\s+(compra|venda)|proventos?|dividendos?|jcp)\\b");
    private static final Pattern FOREIGN_WORDS = Pattern.compile("\\b(internacional|exterior|usd|eur)\\b");

    private NotifyParsers() {}

    static final String FLASH_PACKAGE = "br.com.flashapp";
    /** O beneficio que caiu (deposito, recarga, creditado), sem a palavra "compra"; "saldo disponivel" nao conta. */
    private static final Pattern BENEFIT_DEPOSIT = Pattern.compile(
        "\\b(deposit\\w*|recarga|creditad[ao]s?|recebeu|recebid[ao]|caiu|chegou)\\b");

    /** Aviso do Flash de que o beneficio caiu (nunca uma compra). */
    static boolean isBenefitDeposit(String folded) {
        return BENEFIT_DEPOSIT.matcher(folded).find() && !folded.matches("(?s).*\\bcompra.*");
    }

    /** Pagamento de fatura (qualquer app): nao e movimento, nem compra. */
    static boolean isInvoicePayment(String folded) {
        return INVOICE.matcher(folded).find() && PAID.matcher(folded).find();
    }

    static boolean hasInvestmentWords(String folded) {
        return INVESTMENT_WORDS.matcher(folded).find();
    }

    /** "Compra internacional", "no exterior", US$, USD, EUR, € ou £ no texto. */
    static boolean isInternational(String text, String folded) {
        return FOREIGN_WORDS.matcher(folded).find() || folded.contains("us$") || text.contains("€")
            || text.contains("£");
    }

    private static boolean isTransferKind(String kind) {
        return PIX_OUT.equals(kind) || PIX_IN.equals(kind) || TRANSFER_OUT.equals(kind) || TRANSFER_IN.equals(kind);
    }

    /** A notificacao como deteccao, ou null quando ela nao fala de um movimento de dinheiro. */
    public static Parsed parse(NotifyRules.Captured row) {
        if (row == null || row.packageName == null) return null;
        String text = textOf(row);
        if (text.isEmpty()) return null;
        String folded = fold(text);

        boolean samsung = NotifyPairing.SAMSUNG_WALLET.equals(row.packageName);
        // So o cartao do Flash no Samsung Wallet (dono, 2026-10-30).
        if (samsung && !NotifyRules.accepts(row, false)) return null;
        // Antes de kindOf(): "Pagamento da fatura aprovado" casaria com "aprovad" e viraria compra.
        if (isInvoicePayment(folded)) return null;
        String kind = kindOf(folded);
        // O Samsung de 2026-10 nao diz "compra": o texto e so lugar e valor.
        String samsungLine = samsung ? samsungLineMerchant(row) : null;
        if (kind == null && samsungLine != null) kind = PURCHASE;
        if (kind == null) return null;
        if (samsung && !isCardKind(kind)) return null;
        // O deposito do beneficio no app do Flash ("credito de R$ 500 disponivel") nao e compra:
        // a compra na funcao credito do Flash e a de sempre (abaixo).
        if (FLASH_PACKAGE.equals(row.packageName) && isCardKind(kind) && !DECLINED.equals(kind)
            && isBenefitDeposit(folded)) return null;
        // O Flash e so debito (dono, 2026-11-30, PR #109): "credito" na maquina tira do mesmo saldo. A
        // compra e a de sempre do Flash; o servidor faz a mesma troca para o APK ja instalado. (No
        // Samsung, so o cartao do Flash chega aqui: accepts() acima.)
        if (CREDIT_PURCHASE.equals(kind) && (samsung || FLASH_PACKAGE.equals(row.packageName))) kind = PURCHASE;
        // A corretora so fala da transferencia de ou para um banco; a ordem e o provento vem da Pluggy.
        if (NotifyRules.BROKERAGE_PACKAGE.equals(row.packageName)
            && (!isTransferKind(kind) || hasInvestmentWords(folded))) return null;

        // "Compra em 3x de R$ 50,00": o R$ e o da parcela. Sem outro valor no texto, a compra e
        // parcelas x parcela; com outro (o total), vale ele. Antes a compra ficava em R$ 50
        // dividido em 3. Ainda sem captura real com esse formato: confira na primeira.
        int perInstallmentAt = -1;
        int perInstallmentCount = 0;
        long perInstallmentCents = 0;
        if (isCardKind(kind)) {
            Matcher per = PER_INSTALLMENT.matcher(text);
            if (per.find()) {
                int count = Integer.parseInt(per.group(1));
                Long each = amountOf(per.group(2), fold(per.group(2)));
                if (count >= 2 && count <= 72 && each != null) {
                    perInstallmentAt = per.start(2);
                    perInstallmentCount = count;
                    perInstallmentCents = each;
                }
            }
        }
        Long cents = amountOf(text, folded, perInstallmentAt);
        if (cents == null && perInstallmentCount > 0) cents = perInstallmentCents * perInstallmentCount;
        if (cents == null || cents <= 0) return null;

        Parsed parsed = new Parsed();
        parsed.kind = kind;
        parsed.amountCents = cents;
        parsed.cardLast4 = group(CARD_LAST4, folded, 1);
        parsed.international = isInternational(text, folded);
        if (isCardKind(kind) || REFUND.equals(kind)) {
            if (samsungLine != null) {
                parsed.merchant = samsungLine;
                parsed.cardName = samsungCardName(row);
            } else {
                parsed.merchant = merchantOf(text, folded);
            }
            if (parsed.merchant == null && samsung) parsed.merchant = samsungMerchant(row);
            Matcher installments = INSTALLMENTS.matcher(folded);
            if (perInstallmentCount > 0) {
                parsed.installments = perInstallmentCount;
            } else if (installments.find()) {
                int count = Integer.parseInt(installments.group(1));
                if (count >= 2 && count <= 72) parsed.installments = count;
            }
        } else {
            boolean out = PIX_OUT.equals(kind) || TRANSFER_OUT.equals(kind);
            parsed.counterparty = counterpartyOf(text, folded, out);
            Matcher cpf = MASKED_CPF.matcher(text);
            if (cpf.find()) parsed.counterpartyDoc = cpf.group(1) + cpf.group(2);
            Matcher institution = INSTITUTION.matcher(text);
            if (institution.find()) parsed.counterpartyBank = clean(institution.group(1));
        }
        return parsed;
    }

    /** O corpo de POST /api/inbox/detections para esta notificacao (um item da lista). */
    public static JSONObject toDetection(NotifyRules.Captured row, Parsed parsed, TimeZone zone) {
        try {
            JSONObject out = new JSONObject();
            out.put("key", row.dedupKey());
            out.put("app", row.packageName);
            out.put("kind", parsed.kind);
            out.put("amount_cents", parsed.amountCents);
            out.put("currency", parsed.currency);
            out.put("posted_ms", row.postedAt);
            if (row.when > 0) out.put("when_ms", row.when);
            out.put("utc_offset_minutes", zone.getOffset(row.postedAt) / 60000);
            putIf(out, "merchant", parsed.merchant);
            putIf(out, "card_last4", parsed.cardLast4);
            putIf(out, "card_name", parsed.cardName);
            if (parsed.installments > 1) out.put("installments", parsed.installments);
            putIf(out, "counterparty", parsed.counterparty);
            putIf(out, "counterparty_doc", parsed.counterpartyDoc);
            putIf(out, "counterparty_bank", parsed.counterpartyBank);
            if (parsed.international) out.put("international", true);
            return out;
        } catch (JSONException error) {
            throw new IllegalStateException("Deteccao invalida", error);
        }
    }

    // -----------------------------------------------------------------------------------------

    /** Titulo, texto (o longo quando veio), infoText e linhas, sem repetir o mesmo trecho. */
    static String textOf(NotifyRules.Captured row) {
        Set<String> parts = new LinkedHashSet<>();
        add(parts, row.title);
        add(parts, NotifyRules.bestText(row.text, row.bigText));
        add(parts, row.extras.get("android.infoText"));
        add(parts, row.extras.get("android.textLines"));
        add(parts, row.extras.get("android.summaryText"));
        return String.join("\n", parts);
    }

    private static void add(Set<String> parts, String value) {
        if (value == null) return;
        // O espaco sem quebra (U+00A0, U+202F) vira espaco: o Samsung o poe depois do R$.
        String trimmed = value.replace('\u00A0', ' ').replace('\u202F', ' ').trim();
        if (!trimmed.isEmpty()) parts.add(trimmed);
    }

    /** Minusculo e sem acento, letra por letra: o indice de cada letra e o mesmo do original. */
    static String fold(String text) {
        StringBuilder out = new StringBuilder(text.length());
        for (int index = 0; index < text.length(); index++) {
            char letter = text.charAt(index);
            if (letter < 128) {
                out.append(Character.toLowerCase(letter));
                continue;
            }
            String plain = Normalizer.normalize(String.valueOf(letter), Normalizer.Form.NFD);
            out.append(Character.toLowerCase(plain.charAt(0)));
        }
        return out.toString();
    }

    static String kindOf(String folded) {
        // Negativos primeiro: "compra negada" nao e compra; "estorno da compra" nao e compra.
        if (folded.matches("(?s).*\\b(negad[ao]|recusad[ao]|nao (foi )?(autorizad|aprovad)|nao concluid).*")) return DECLINED;
        if (folded.matches("(?s).*\\b(estorn|reembols|devolvid|devolucao).*")) return REFUND;
        if (folded.matches("(?s).*\\b(cancelad|agendad|agendamento|lembrete|vence (hoje|amanha)|fatura (fechou|fechada|disponivel)).*")) return null;

        boolean pix = folded.matches("(?s).*\\bpix\\b.*");
        boolean transfer = folded.matches("(?s).*\\b(transferencia|ted|doc)\\b.*");
        // "Sua transferência de R$ 5,08 foi confirmada." (BTG): quem confirma e quem mandou.
        boolean out = folded.matches("(?s).*\\b(enviad[ao]|enviou|voce fez|realizad[ao]|feito|efetuad[ao]|pagou|confirmad[ao])\\b.*");
        boolean in = folded.matches("(?s).*\\b(recebid[ao]|recebeu|recebemos|caiu|chegou|creditad[ao])\\b.*");
        if (pix || transfer) {
            if (in && !out) return pix ? PIX_IN : TRANSFER_IN;
            if (out && !in) return pix ? PIX_OUT : TRANSFER_OUT;
            // Os dois ("Pix recebido... enviado por"): o titulo decide pela primeira palavra.
            int inAt = firstIndex(folded, "receb");
            int outAt = firstIndex(folded, "envi");
            if (inAt >= 0 || outAt >= 0) {
                boolean firstIn = outAt < 0 || (inAt >= 0 && inAt < outAt);
                return firstIn ? (pix ? PIX_IN : TRANSFER_IN) : (pix ? PIX_OUT : TRANSFER_OUT);
            }
            return null;
        }
        if (folded.matches("(?s).*\\b(compra|pagamento aprovado|transacao aprovada|autorizad[ao]|aprovad[ao]).*")) {
            boolean credit = folded.matches("(?s).*\\bcredito\\b.*");
            boolean debit = folded.matches("(?s).*\\bdebito\\b.*");
            if (credit && !debit) return CREDIT_PURCHASE;
            if (debit && !credit) return DEBIT_PURCHASE;
            return PURCHASE;
        }
        return null;
    }

    private static boolean isCardKind(String kind) {
        return CREDIT_PURCHASE.equals(kind) || DEBIT_PURCHASE.equals(kind) || PURCHASE.equals(kind)
            || DECLINED.equals(kind);
    }

    private static int firstIndex(String folded, String word) {
        return folded.indexOf(word);
    }

    /**
     * O valor do movimento: o unico `R$` do texto, ou o primeiro que vem logo depois de uma
     * palavra do movimento e nao de "saldo"/"limite".
     */
    static Long amountOf(String text, String folded) {
        return amountOf(text, folded, -1);
    }

    /** O mesmo, sem o `R$` que comeca em `skipAt` (o valor da parcela); null se nao sobra nenhum. */
    static Long amountOf(String text, String folded, int skipAt) {
        List<long[]> found = new ArrayList<>();
        Matcher matcher = AMOUNT.matcher(text);
        while (matcher.find()) {
            if (matcher.start() == skipAt) continue;
            long reais = Long.parseLong(matcher.group(1).replace(".", ""));
            long cents = reais * 100 + Long.parseLong(matcher.group(2));
            found.add(new long[] { matcher.start(), cents });
        }
        if (found.isEmpty()) return null;
        // Sobrando um so depois de tirar a parcela, ele ainda pode ser o limite: passa pelo filtro.
        if (found.size() == 1 && skipAt < 0) return found.get(0)[1];
        Long fallback = null;
        for (long[] amount : found) {
            String before = folded.substring(Math.max(0, (int) amount[0] - 40), (int) amount[0]).trim();
            if (BALANCE_WORDS.matcher(before).find()) continue;
            if (MOVEMENT_WORDS.matcher(before).find()) return amount[1];
            if (fallback == null) fallback = amount[1];
        }
        return fallback;
    }

    /** "em <local> foi autorizada", "em <local> às 14:30", "Local: <local>", depois do valor. */
    static String merchantOf(String text, String folded) {
        Matcher local = Pattern.compile("(?:local|estabelecimento|loja):\\s*([^\\n.,;]+)").matcher(folded);
        if (local.find()) return clean(text.substring(local.start(1), local.end(1)));
        Matcher amount = AMOUNT.matcher(text);
        int from = amount.find() ? amount.end() : 0;
        Matcher at = Pattern.compile(
            "\\b(?:em|no|na)\\s+(?!\\d+\\s*(?:x|parcelas)\\b)(?!seu cart|sua conta|cartao|conta\\b)(.+?)"
                + "(?=\\s+foi\\b|\\s+(?:as|em)\\s+\\d|\\s+no\\s+(?:cartao|credito|debito)|\\s+com\\s+(?:o\\s+)?cartao"
                + "|,\\s|\\.\\s|\\.?\\s*$|\\n|\\s+-\\s)")
            .matcher(folded);
        if (at.find(from)) {
            String value = clean(text.substring(at.start(1), at.end(1)));
            if (value != null && !value.matches("(?i)(credito|debito|cr[ée]dito|d[ée]bito)")) return value;
        }
        return null;
    }

    /** O lugar de "CANTINA DO VALE R$ 14,20" (o texto do Samsung de 2026-10), ou null. */
    static String samsungLineMerchant(NotifyRules.Captured row) {
        String body = NotifyRules.bestText(row.text, row.bigText);
        if (body == null) return null;
        Matcher line = SAMSUNG_LINE.matcher(body.replace('\u00A0', ' ').replace('\u202F', ' ').trim());
        return line.matches() ? clean(line.group(1)) : null;
    }

    /** O titulo do Samsung e o nome do cartao; "Samsung Wallet" (os pontos, a instalacao) nao. */
    private static String samsungCardName(NotifyRules.Captured row) {
        String title = clean(row.title);
        if (title == null || fold(title).contains("samsung")) return null;
        return title;
    }

    /** O Samsung Wallet costuma por o lugar no titulo; "Samsung Wallet" nao e lugar. */
    private static String samsungMerchant(NotifyRules.Captured row) {
        String title = clean(row.title);
        if (title == null || fold(title).contains("samsung") || title.contains("R$")) return null;
        return title;
    }

    /**
     * Quem esta do outro lado: "para <nome>" numa saida; "de <nome>" numa entrada (o "de" que
     * nao e "de R$" nem "um Pix de" vazio). O nome para no CPF, na virgula ou no "no valor".
     */
    static String counterpartyOf(String text, String folded, boolean out) {
        String word = out ? "para" : "de";
        Matcher matcher = Pattern.compile(
            "\\b" + word + "\\s+(?!r\\$)(?!voce\\b)(?!sua conta\\b)(?!conta\\b)([^,\\n]+?)"
                + "(?=,|\\s+cpf|\\s+cnpj|\\s+[\\dx*•]{3}\\.|\\s+no valor|\\s+(?:as|em)\\s+\\d|\\s+institui|\\.\\s|\\.?\\s*$|\\n)")
            .matcher(folded);
        while (matcher.find()) {
            String value = clean(text.substring(matcher.start(1), matcher.end(1)));
            if (value == null) continue;
            String plain = fold(value);
            // "Pix de R$ 0,01 enviado da conta Corrente para..." tem um "de" antes do valor.
            if (plain.startsWith("r$") || plain.matches("^\\d.*")) continue;
            return value;
        }
        // Sem "para"/"de": o nome logo antes do CPF ("Que ótimo! Fulano, CPF/CNPJ ..., enviou").
        Matcher beforeDoc = NAME_BEFORE_DOC.matcher(folded);
        while (beforeDoc.find()) {
            String value = clean(text.substring(beforeDoc.start(1), beforeDoc.end(1)));
            if (value != null && !fold(value).matches("^(voce|sua|seu)\\b.*")) return value;
        }
        return null;
    }

    private static String group(Pattern pattern, String text, int index) {
        Matcher matcher = pattern.matcher(text);
        return matcher.find() ? matcher.group(index) : null;
    }

    private static String clean(String value) {
        if (value == null) return null;
        String out = value.replaceAll("\\s+", " ").trim().replaceAll("[\\s.,;:-]+$", "").trim();
        return out.isEmpty() ? null : out;
    }

    private static void putIf(JSONObject out, String key, String value) throws JSONException {
        if (value != null && !value.isEmpty()) out.put(key, value);
    }
}
