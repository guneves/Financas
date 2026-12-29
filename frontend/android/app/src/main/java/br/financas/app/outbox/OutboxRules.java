package br.financas.app.outbox;

import org.json.JSONArray;
import org.json.JSONObject;

import org.json.JSONException;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Iterator;
import java.util.Locale;
import java.util.TimeZone;
import java.util.UUID;

/**
 * Port: mudou um, muda o outro, com um teste de cada lado.
 * As regras da fila, as mesmas de frontend/src/lib/outboxRules.js (que tem os testes
 * do lado web). Mudou uma, muda a outra. Funcoes puras: os testes de JVM
 * (OutboxRulesTest) rodam no PC, sem aparelho.
 */
public final class OutboxRules {

    public enum Outcome { DONE, RETRY, STOP, ATTENTION }

    public static final String ALREADY_DELIVERED_MESSAGE =
        "Este lançamento já tinha chegado ao servidor antes da correção, com os valores antigos. "
            + "Corrija-o na tela de lançamentos e descarte este pendente.";

    public static final String PENDING = "pending";

    public static final String REFUSED_MESSAGE = "O servidor recusou este lançamento.";

    public static final String UNEXPECTED_RESPONSE_MESSAGE =
        "O servidor respondeu algo que não é o lançamento (uma rede Wi-Fi com página de login?). "
            + "Confira no extrato se ele chegou antes de tentar de novo.";

    /** retriesOnOpen: o app ainda nao tentou desde que o processo subiu. */
    static final long NEVER = -1L;

    private static final long OPEN_RETRY_MS = 60_000L;

    private OutboxRules() {}

    /** Abrir o app (ou voltar a ele) tenta mandar a fila de novo? Uma vez por minuto basta. */
    static boolean retriesOnOpen(long last, long now) {
        return last == NEVER || now - last >= OPEN_RETRY_MS;
    }

    /**
     * A rota de cada um dos quatro formularios do "+ Novo" e das duas criacoes de Investimentos
     * guardadas sem conexao (042): INVESTMENT ("Registrar operacao") e PROCEED ("Registrar
     * provento"); null para um tipo desconhecido.
     */
    public static String endpointFor(String kind) {
        if (kind == null) return null;
        switch (kind) {
            case "EXPENSE":
            case "INCOME":
                return "/api/transactions";
            case "TRANSFER":
                return "/api/transfers";
            case "CARD":
                return "/api/cc-expenses/purchases";
            case "INVESTMENT":
                return "/api/investments";
            case "PROCEED":
                return "/api/investment-proceeds";
            default:
                return null;
        }
    }

    /** So os do "+ Novo" reabrem no formulario (Corrigir); os de Investimentos so se descartam. */
    public static boolean isEditableKind(String kind) {
        return "EXPENSE".equals(kind) || "INCOME".equals(kind) || "TRANSFER".equals(kind) || "CARD".equals(kind);
    }

    /**
     * O client_id de um envio novo: UUID v4, como o crypto.randomUUID() da web. Cabe no padrao
     * do servidor (^[A-Za-z0-9][A-Za-z0-9_.:-]{7,63}$).
     */
    public static String newClientId() {
        return UUID.randomUUID().toString();
    }

    /**
     * O item da fila, no formato que lib/outboxRules.js buildItem() grava: client_id, user_id,
     * kind, payload (com o client_id dentro), status, last_error, created_at. Um client_id que
     * ja veio no payload e mantido (e ele que torna o reenvio seguro). Tipo desconhecido:
     * IllegalArgumentException, como o throw do endpointFor do JS.
     */
    public static JSONObject buildItem(String kind, JSONObject payload, String userId, long nowMillis) throws JSONException {
        if (endpointFor(kind) == null) throw new IllegalArgumentException("Tipo de lancamento desconhecido: " + kind);
        String existing = payload == null ? "" : payload.optString("client_id", "");
        String clientId = existing.isEmpty() ? newClientId() : existing;
        JSONObject body = copy(payload);
        body.put("client_id", clientId);
        JSONObject item = new JSONObject();
        item.put("client_id", clientId);
        item.put("user_id", userId == null ? "" : userId);
        item.put("kind", kind);
        item.put("payload", body);
        item.put("status", PENDING);
        item.put("last_error", "");
        item.put("created_at", isoInstant(nowMillis));
        return item;
    }

    /**
     * Um item da fila corrigido ("Corrigir" em Pendentes), como editedItem() do JS: o mesmo
     * client_id (trocar duplicaria um envio que ja chegou), o payload novo com ele dentro, de
     * volta a pendente, sem erro, e edited = true para o envio conferir o que o servidor gravou
     * (deliveredDiffers). user_id e created_at ficam os do item.
     */
    public static JSONObject editedItem(JSONObject current, String kind, JSONObject payload) throws JSONException {
        String clientId = current.optString("client_id");
        String nextKind = kind == null || kind.isEmpty() ? current.optString("kind") : kind;
        if (endpointFor(nextKind) == null) throw new IllegalArgumentException("Tipo de lancamento desconhecido: " + nextKind);
        JSONObject next = copy(current);
        JSONObject body = copy(payload);
        body.put("client_id", clientId);
        next.put("kind", nextKind);
        next.put("payload", body);
        next.put("status", PENDING);
        next.put("last_error", "");
        next.put("edited", true);
        return next;
    }

    /** O toISOString() do JS: UTC, milissegundos, "Z" ("2026-10-22T14:03:11.512Z"). */
    public static String isoInstant(long millis) {
        SimpleDateFormat format = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        return format.format(new Date(millis));
    }

    // Copia rasa (o { ...payload } do JS).
    private static JSONObject copy(JSONObject source) throws JSONException {
        JSONObject target = new JSONObject();
        if (source == null) return target;
        Iterator<String> keys = source.keys();
        while (keys.hasNext()) {
            String key = keys.next();
            target.put(key, source.get(key));
        }
        return target;
    }

    /**
     * O que uma tentativa faz com o item. {@code status} e o HTTP da resposta; {@code network}
     * diz que o pedido nao chegou ao servidor.
     *   DONE      — 2xx: gravou (201) ou ja tinha gravado (200).
     *   RETRY     — nao chegou, 5xx, 408, 429: fica pendente, a rodada para.
     *   STOP      — 401: tudo fica como esta ate o dono entrar de novo.
     *   ATTENTION — 400, 409...: precisa do dono; os proximos seguem.
     */
    public static Outcome outcomeOf(boolean network, int status) {
        return outcomeOf(network, false, status);
    }

    /**
     * Com o 401 do proxy de autenticacao ([proxyAuth], DeviceKey): o pedido nao chegou ao app
     * (a chave falta ou esta errada), entao RETRY, nunca STOP — o login fica (lib/outboxRules.js,
     * `proxyAuth`).
     */
    public static Outcome outcomeOf(boolean network, boolean proxyAuth, int status) {
        if (network || proxyAuth) return Outcome.RETRY;
        if (status >= 200 && status < 300) return Outcome.DONE;
        if (status == 401) return Outcome.STOP;
        if (status >= 500 || status == 408 || status == 429 || status == 0) return Outcome.RETRY;
        return Outcome.ATTENTION;
    }

    /**
     * Uma criacao bem-sucedida devolve o lancamento (objeto) ou, na compra no cartao, as
     * parcelas (lista). Outra coisa com 2xx nao prova que o item chegou.
     */
    public static boolean isCreationResponse(String kind, Object data) {
        // A operacao volta como lista (POST /api/investments sempre devolve as linhas); o
        // provento, um objeto, ou a lista da serie quando veio com `repeat`.
        if ("CARD".equals(kind) || "INVESTMENT".equals(kind)) return data instanceof JSONArray;
        if ("PROCEED".equals(kind)) return data instanceof JSONObject || data instanceof JSONArray;
        return data instanceof JSONObject;
    }

    /**
     * Um item corrigido na fila guarda o mesmo client_id. Se a primeira tentativa tinha
     * chegado, o servidor devolve o lancamento antigo e ignora a correcao: compara o que
     * voltou com o que o item pede. {@code data} e um JSONObject (lancamento) ou JSONArray
     * (parcelas da compra no cartao). A categoria e a descricao tambem contam (textDiffers); no
     * par da web, ainda nao.
     */
    public static boolean deliveredDiffers(JSONObject item, Object data) {
        if (data == null) return false;
        String kind = item.optString("kind");
        if (!isEditableKind(kind)) return false;
        JSONObject payload = item.optJSONObject("payload");
        if (payload == null) return false;
        if ("CARD".equals(kind)) {
            if (!(data instanceof JSONArray)) return false;
            JSONArray rows = (JSONArray) data;
            if (rows.length() == 0) return false;
            long total = 0;
            for (int index = 0; index < rows.length(); index++) {
                JSONObject row = rows.optJSONObject(index);
                total += row == null ? 0 : cents(row.opt("amount"));
            }
            JSONObject first = rows.optJSONObject(0);
            if (first == null) return false;
            return total != cents(payload.opt("total_amount"))
                || rows.length() != toInt(payload.opt("installments"))
                || !same(first.opt("purchase_date"), payload.opt("purchase_date"))
                || !same(first.opt("card_id"), payload.opt("card_id"))
                || textDiffers(first, payload);
        }
        if (!(data instanceof JSONObject)) return false;
        JSONObject row = (JSONObject) data;
        if (cents(row.opt("amount")) != cents(payload.opt("amount")) || !same(row.opt("date"), payload.opt("date"))
            || textDiffers(row, payload)) {
            return true;
        }
        if ("TRANSFER".equals(kind)) {
            return !same(row.opt("account_id"), payload.opt("account_id"))
                || !same(row.opt("transfer_account_id"), payload.opt("transfer_account_id"));
        }
        String accountId = payload.optString("account_id", "");
        return !same(row.opt("type"), kind) || (!accountId.isEmpty() && !same(row.opt("account_id"), accountId));
    }

    // A categoria (pelo id) e a descricao que o item pede e o servidor nao gravou. Vazias no item, ou
    // fora da resposta: quem escolheu foi o servidor ("Conta A -> Conta B"), nao e diferenca.
    private static boolean textDiffers(JSONObject row, JSONObject payload) {
        String category = text(payload.opt("category_id"));
        if (!category.isEmpty() && row.has("category_id") && !category.equals(text(row.opt("category_id")))) return true;
        String description = text(payload.opt("description"));
        return !description.isEmpty() && row.has("description") && !description.equals(text(row.opt("description")));
    }

    // O texto sem os espacos das pontas, como o servidor grava (o strip() do Python).
    private static String text(Object value) {
        if (value == null || value == JSONObject.NULL) return "";
        return String.valueOf(value).replaceAll("^[\\s\\p{Z}]+|[\\s\\p{Z}]+$", "");
    }

    /**
     * Centavos inteiros, metade para cima, em decimal exato. Difere do toCents do JS
     * (Math.round sobre ponto flutuante) so com 3+ casas: 1.005 da 101 aqui e 100 la. Aqui
     * bate com o rounded_money() do servidor, que e o que deliveredDiffers compara.
     */
    static long cents(Object value) {
        if (value == null || value == JSONObject.NULL) return 0;
        try {
            return new BigDecimal(String.valueOf(value)).movePointRight(2).setScale(0, RoundingMode.HALF_UP).longValueExact();
        } catch (RuntimeException error) {
            return 0;
        }
    }

    private static int toInt(Object value) {
        if (value == null || value == JSONObject.NULL) return 0;
        try {
            return new BigDecimal(String.valueOf(value)).intValue();
        } catch (RuntimeException error) {
            return 0;
        }
    }

    // Ids e datas vem como texto ou numero dependendo da rota: compara pelo texto.
    private static boolean same(Object left, Object right) {
        String a = left == null || left == JSONObject.NULL ? "" : String.valueOf(left);
        String b = right == null || right == JSONObject.NULL ? "" : String.valueOf(right);
        return a.equals(b);
    }
}
