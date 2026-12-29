package br.financas.app.outbox;

import android.content.Context;

import androidx.annotation.NonNull;
import androidx.work.BackoffPolicy;
import androidx.work.Constraints;
import androidx.work.ExistingWorkPolicy;
import androidx.work.NetworkType;
import androidx.work.OneTimeWorkRequest;
import androidx.work.WorkManager;
import androidx.work.Worker;
import androidx.work.WorkerParameters;

import java.util.concurrent.TimeUnit;

/**
 * Envia a fila com o app fechado. So roda com rede (o Android segura o job ate ela
 * voltar); se o servidor nao responde (PC desligado, Tailscale fora), tenta de novo com
 * espera exponencial — 30 s, 1 min, 2 min... ate o teto de 5 h do WorkManager — para nao
 * manter o radio acordado. Sobrevive a reinicio do aparelho (o WorkManager persiste o job).
 */
public final class OutboxWorker extends Worker {

    private static final String UNIQUE_NAME = "financas-outbox-send";
    // Ao abrir: mais que o prazo de um Salvar (6 s), que guarda o item antes de mandar. A rodada nao
    // manda junto um lancamento cuja resposta ainda vai chegar na tela.
    private static final int RESUME_DELAY_SECONDS = 10;

    public OutboxWorker(@NonNull Context context, @NonNull WorkerParameters params) {
        super(context, params);
    }

    /** Agenda uma rodada se houver pendentes, sem esperar o resto da espera de uma que falhou. */
    public static void schedule(Context context) {
        schedule(context, 0);
    }

    /** O mesmo ao abrir o app (Outbox.resume). */
    static void scheduleOnOpen(Context context) {
        schedule(context, RESUME_DELAY_SECONDS);
    }

    private static void schedule(Context context, int delaySeconds) {
        if (OutboxStore.get(context).countPending() == 0) return;
        OneTimeWorkRequest request = new OneTimeWorkRequest.Builder(OutboxWorker.class)
            .setConstraints(new Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
            .setInitialDelay(delaySeconds, TimeUnit.SECONDS)
            .build();
        // REPLACE: com KEEP, a rodada que ja falhou varias vezes podia esperar ate 5 h, e abrir o app
        // ou lancar de novo nao adiantava nada. Trocar uma rodada em curso nao perde nem duplica: ela
        // termina (o LOCK de OutboxSender segura a nova) e o client_id torna o reenvio seguro.
        WorkManager.getInstance(context).enqueueUniqueWork(UNIQUE_NAME, ExistingWorkPolicy.REPLACE, request);
    }

    /**
     * A rodada parou sem chegar ao app: sem resposta ("offline") ou o proxy recusou a chave de
     * acesso remoto ("key", tenta de novo ate o dono colar a chave certa).
     */
    public static boolean retries(String stopped) {
        return "offline".equals(stopped) || "key".equals(stopped);
    }

    @NonNull
    @Override
    public Result doWork() {
        OutboxSender.Summary summary = OutboxSender.run(getApplicationContext(), false);
        if (retries(summary.stopped)) return Result.retry();
        if ("login".equals(summary.stopped) && summary.kept > 0) {
            // Sem login nao adianta tentar de novo: o proximo setSession agenda outra rodada.
            LoginNotifier.show(getApplicationContext(), summary.kept);
        }
        return Result.success();
    }
}
