package br.financas.app.outbox;

import static org.junit.Assert.assertEquals;

import org.junit.Test;

public class OwnerLogTest {

    @Test
    public void theNotificationBelongsToWhoWasInTheAppWhenItArrived() {
        // A usou o app, saiu, e B entrou no instante 1000. O Android religa o leitor depois disso e
        // rele a bandeja: a compra das 900 e de A, a das 1100 e de B.
        String log = OwnerLog.record("", "a", "b", 1000);
        assertEquals("a", OwnerLog.ownerAt(log, "b", 900));
        assertEquals("b", OwnerLog.ownerAt(log, "b", 1000));
        assertEquals("b", OwnerLog.ownerAt(log, "b", 1100));
    }

    @Test
    public void goingBackToTheFirstAccountKeepsEachPeriod() {
        String log = OwnerLog.record(OwnerLog.record("", "a", "b", 1000), "b", "a", 2000);
        assertEquals("a", OwnerLog.ownerAt(log, "a", 500));
        assertEquals("b", OwnerLog.ownerAt(log, "a", 1500));
        assertEquals("a", OwnerLog.ownerAt(log, "a", 2500));
    }

    @Test
    public void theSameLoginAgainIsNotASwitch() {
        // Primeiro login do aparelho, e a sessao vencida do mesmo usuario: nada a anotar.
        assertEquals("", OwnerLog.record("", "", "a", 1000));
        assertEquals("", OwnerLog.record("", "a", "a", 1000));
        assertEquals("a", OwnerLog.ownerAt("", "a", 10));
    }

    @Test
    public void onlyTheLastSwitchesAreKept() {
        String log = "";
        for (int index = 1; index <= 40; index++) {
            log = OwnerLog.record(log, "u" + (index - 1), "u" + index, index * 100L);
        }
        assertEquals(OwnerLog.MAX, log.split("\n").length);
        assertEquals("u40", OwnerLog.ownerAt(log, "u40", 5000));
        assertEquals("u39", OwnerLog.ownerAt(log, "u40", 3950));
        assertEquals("u21", OwnerLog.ownerAt(log, "u40", 0));
    }
}
