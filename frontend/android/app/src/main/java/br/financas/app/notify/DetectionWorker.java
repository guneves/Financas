package br.financas.app.notify;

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
 * Manda as deteccoes para o Aprovar com o app fechado, como OutboxWorker faz com a fila de
 * lancamentos: so com rede, espera exponencial quando o servidor nao responde, e sobrevive a
 * reinicio do aparelho. Uma deteccao nova (ou abrir o app) recomeca a espera: tenta logo.
 */
public final class DetectionWorker extends Worker {

    private static final String UNIQUE_NAME = "financas-notify-detections";
    // Varias notificacoes seguidas (a bandeja ao religar) viram uma rodada so.
    private static final int BURST_SECONDS = 5;

    public DetectionWorker(@NonNull Context context, @NonNull WorkerParameters params) {
        super(context, params);
    }

    /** Agenda uma rodada se houver deteccoes na fila. */
    public static void schedule(Context context) {
        if (DetectionQueue.get(context).count() == 0) return;
        OneTimeWorkRequest request = new OneTimeWorkRequest.Builder(DetectionWorker.class)
            .setConstraints(new Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
            .setInitialDelay(BURST_SECONDS, TimeUnit.SECONDS)
            .build();
        // REPLACE: a rodada que ja falhou pode estar esperando ate 5 h, e com APPEND_OR_REPLACE a
        // deteccao nova ficaria atras dela. Trocar uma rodada em curso nao perde nem duplica: ela
        // termina o lote (o LOCK de DetectionSender segura a nova) e a chave torna o reenvio seguro.
        WorkManager.getInstance(context).enqueueUniqueWork(UNIQUE_NAME, ExistingWorkPolicy.REPLACE, request);
    }

    @NonNull
    @Override
    public Result doWork() {
        String stopped = DetectionSender.run(getApplicationContext());
        // "key": o proxy recusou a chave de acesso remoto; tenta de novo, a fila fica.
        if ("offline".equals(stopped) || "key".equals(stopped)) return Result.retry();
        // "login": o proximo setSession agenda outra rodada.
        return Result.success();
    }
}
