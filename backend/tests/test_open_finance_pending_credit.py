"""O salario que a portabilidade levou (dono, 2026-11-30).

O Itau trazia o salario de R$ 1.680 como credito pendente (Trazer pendentes,
052) e o app gravava a receita no Itau. Com a portabilidade ativa, o dinheiro
caiu direto no BTG: o BTG ficou certo, e o Itau com R$ 1.680 que nunca entrou.

O que estes testes protegem:

- numa conta, nenhuma entrada pendente (salario, TED, Pix) vira receita pelo
  Open Finance, em data nenhuma (`skipped_pending_credit`); a saida pendente
  continua entrando na hora;
- a notificacao do Pix recebido continua gravando na hora, e o Open Finance
  (pendente, depois liquidado, com a mesma id ou outra) nunca a duplica;
- a entrada pendente que um pull antigo ja gravou sai sozinho, se intocado; o
  mexido fica apontado (`vanished`), para a prova do saldo;
- quando o credito liquida (POSTED), grava uma vez so;
- a portabilidade que o banco de origem mostra como credito + debito
  "PORTABILIDADE" do mesmo valor: os dois ficam fora do app, nas duas ordens,
  e a receita ja gravada do credito sai;
- no banco de destino, a entrada "PORTABILIDADE SALARIO" sozinha e receita;
- no cartao, nada muda.
"""

import importlib
from datetime import date

import pytest

from identity_check import assert_identity
from open_finance_world import World, bank_tx, card_tx, connected, fake_pluggy, open_finance_module  # noqa: F401
from test_auto_record import notifications_on
from test_inbox import ITAU, detection, ms, send
from test_open_finance_auto import auto_on, pin_today


@pytest.fixture()
def world(client, auth, fake_pluggy):
    return World(client, auth, fake_pluggy)


@pytest.fixture()
def rules(app_module):
    return importlib.import_module("services.open_finance_inbox")


def salary(status="PENDING", tx_id=None, day="2026-11-30"):
    return bank_tx(1680, day, "SALARIO EMPRESA X LTDA", category_id="01010000", tx_id=tx_id, status=status)


def portability(day="2026-11-30", tx_id=None):
    return bank_tx(-1680, day, "TED PORTABILIDADE SALARIO", category_id="05020000", tx_id=tx_id,
                   payment_method="TED", counterparty="Guilherme", doc="12345678901")


def old_normalize(monkeypatch):
    """O pull de antes desta regra: o credito pendente entrava como receita."""
    normalize = importlib.import_module("services.open_finance_inbox").normalize_transaction
    sync_module = importlib.import_module("services.open_finance")

    def before(raw, *args, today=None, **kwargs):
        if str(raw.get("status")) == "PENDING" and raw["amount"] > 0:
            raw = {**raw, "status": "POSTED"}
        return normalize(raw, *args, **kwargs)

    monkeypatch.setattr(sync_module.open_finance_inbox, "normalize_transaction", before)
    return lambda: monkeypatch.setattr(sync_module.open_finance_inbox, "normalize_transaction", normalize)


def on_day(world, monkeypatch, invoices_module, day=date(2026, 11, 30)):
    item_id, _p, made = connected(world)
    pluggy_account, _of, mine = made["bank"]
    auto_on(world)
    pin_today(monkeypatch, invoices_module, day)
    return item_id, pluggy_account, mine


class TestNormalize:
    def test_a_pending_credit_of_today_is_skipped(self, rules):
        with pytest.raises(rules.Skip) as skip:
            rules.normalize_transaction(salary(), "BANK", include_pending=True, today="2026-11-30")
        assert str(skip.value) == rules.STATUS_SKIPPED_PENDING_CREDIT

    def test_a_past_pending_credit_is_skipped_too(self, rules):
        with pytest.raises(rules.Skip):
            rules.normalize_transaction(salary(day="2026-11-25"), "BANK", include_pending=True, today="2026-11-30")

    def test_a_pending_portability_credit_is_skipped(self, rules):
        with pytest.raises(rules.Skip):
            rules.normalize_transaction(
                bank_tx(1680, "2026-11-30", "TED PORTABILIDADE SALARIO", status="PENDING"), "BANK",
                include_pending=True, today="2026-11-30",
            )

    def test_a_pending_pix_received_is_skipped_too(self, rules):
        with pytest.raises(rules.Skip) as skip:
            rules.normalize_transaction(
                bank_tx(200, "2026-11-30", "PIX RECEBIDO", category_id="05070000", status="PENDING"), "BANK",
                include_pending=True, today="2026-11-30",
            )
        assert str(skip.value) == rules.STATUS_SKIPPED_PENDING_CREDIT

    def test_a_pending_debit_still_enters(self, rules):
        tx = rules.normalize_transaction(
            bank_tx(-45, "2026-11-30", "PIX ENVIADO", category_id="05070000", status="PENDING"), "BANK",
            include_pending=True, today="2026-11-30",
        )
        assert tx["direction"] == "OUT"

    def test_a_posted_credit_enters(self, rules):
        tx = rules.normalize_transaction(salary(status="POSTED"), "BANK", include_pending=True, today="2026-11-30")
        assert (tx["direction"], tx["amount_cents"]) == ("IN", 168000)

    def test_a_pending_card_refund_is_untouched(self, rules):
        tx = rules.normalize_transaction(
            card_tx(-30, "2026-11-30", status="PENDING"), "CREDIT", charge_sign=-1, include_pending=True,
            today="2026-11-30",
        )
        assert tx["direction"] == "IN"


class TestPendingCredit:
    def test_the_ported_salary_is_never_income_at_the_origin(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.fake.add_tx(pluggy_account, salary())
        result = world.sync(item_id)["result"]
        assert result["counts"].get("skipped_pending_credit") == 1
        assert world.transactions(mine) == [] and world.pending() == []

    def test_what_an_older_pull_recorded_leaves(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.fake.add_tx(pluggy_account, salary(tx_id="sal-1"))
        restore = old_normalize(monkeypatch)
        world.sync(item_id)
        [row] = world.transactions(mine)
        assert (row["type"], row["amount"]) == ("INCOME", 1680.0)
        restore()
        result = world.sync(item_id)["result"]
        assert result["removed"] == 1
        assert world.transactions(mine) == [] and world.pending() == []

    def test_a_touched_one_stays_flagged(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.fake.add_tx(pluggy_account, salary(tx_id="sal-3"))
        restore = old_normalize(monkeypatch)
        world.sync(item_id)
        [row] = world.transactions(mine)
        with importlib.import_module("db").get_db() as conn:
            conn.execute("UPDATE transactions SET description = 'Meu salario' WHERE id = ?", (row["id"],))
        restore()
        world.sync(item_id)
        [kept] = world.transactions(mine)
        assert kept["id"] == row["id"]
        with importlib.import_module("db").get_db() as conn:
            [of_row] = conn.execute(
                "SELECT conflict FROM open_finance_transactions WHERE pluggy_transaction_id = 'sal-3'",
            ).fetchall()
        assert of_row["conflict"] == "vanished"

    def test_when_it_posts_it_records_once(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.fake.add_tx(pluggy_account, salary(tx_id="sal-2"))
        world.sync(item_id)
        world.fake.drop_tx(pluggy_account, "sal-2")
        world.fake.add_tx(pluggy_account, salary(status="POSTED", tx_id="sal-2"))
        world.sync(item_id)
        world.sync(item_id)
        [row] = world.transactions(mine)
        assert (row["type"], row["amount"]) == ("INCOME", 1680.0)


class TestPortabilityPair:
    @pytest.mark.parametrize("order", ["together", "credit_first", "debit_first"])
    def test_credit_and_portability_debit_cancel_out(self, world, monkeypatch, invoices_module, order):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        first, second = (salary(status="POSTED"), portability())
        if order == "debit_first":
            first, second = second, first
        world.fake.add_tx(pluggy_account, first)
        if order != "together":
            world.sync(item_id)
        world.fake.add_tx(pluggy_account, second)
        world.sync(item_id)
        world.sync(item_id)
        assert world.transactions(mine) == []
        assert [item for item in world.pending() if item.get("amount") == 1680.0] == []

    def test_the_portability_credit_at_the_destination_is_income(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.fake.add_tx(pluggy_account, bank_tx(1680, "2026-11-30", "TED RECEBIDA PORTABILIDADE SALARIO",
                                                  category_id="01010000"))
        world.sync(item_id)
        [row] = world.transactions(mine)
        assert (row["type"], row["amount"]) == ("INCOME", 1680.0)

    @pytest.mark.parametrize("together", [False, True])
    def test_a_later_credit_of_the_same_value_is_income(self, world, monkeypatch, invoices_module, together):
        """O repasse ja anulou um credito: outra entrada do mesmo valor nos dias
        seguintes (o dono devolve o dinheiro ao Itau) e receita de verdade, nunca
        a segunda metade do mesmo repasse (bug hunt 2026-12-08)."""
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.fake.add_tx(pluggy_account, salary(status="POSTED", tx_id="sal-p"), portability(tx_id="port-p"))
        back = bank_tx(1680, "2026-12-01", "PIX RECEBIDO GUILHERME", category_id="05070000", tx_id="pix-back")
        if together:
            world.fake.add_tx(pluggy_account, back)
        world.sync(item_id)
        if not together:
            pin_today(monkeypatch, invoices_module, date(2026, 12, 1))
            world.fake.add_tx(pluggy_account, back)
            world.sync(item_id)
        world.sync(item_id)
        with importlib.import_module("db").get_db() as conn:
            roles = dict(conn.execute(
                "SELECT pluggy_transaction_id, role FROM open_finance_transactions WHERE pluggy_transaction_id IN "
                "('sal-p', 'port-p', 'pix-back')",
            ).fetchall())
        assert roles["sal-p"] == "COVERED" and roles["port-p"] == "COVERED"
        assert roles["pix-back"] != "COVERED"
        recorded = [row for row in world.transactions(mine) if row["amount"] == 1680.0]
        pending = [item for item in world.pending() if item.get("amount") == 1680.0]
        assert len(recorded) + len(pending) == 1

    def test_another_debit_of_the_same_value_is_not_portability(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.fake.add_tx(pluggy_account, salary(status="POSTED"),
                          bank_tx(-1680, "2026-11-30", "ALUGUEL", category_id="05010000"))
        world.sync(item_id)
        assert sorted(row["type"] for row in world.transactions(mine)) == ["EXPENSE", "INCOME"]


@pytest.mark.usefixtures("any_bank_notifications")
class TestNotifiedPix:
    """O Pix recebido que o celular avisou: grava na hora; o Open Finance que o
    traz pendente nao grava nada, e o liquidado se junta ao mesmo lancamento."""

    @pytest.mark.parametrize("posts_as", ["same_id", "new_id"])
    def test_the_notified_pix_is_not_doubled_when_it_posts(self, world, monkeypatch, invoices_module, posts_as):
        notifications_on(world.client, world.auth)
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        send(world.client, world.auth, detection(
            "PIX_IN", 20000, at=ms(2026, 11, 30, 9, 15), app=ITAU, merchant=None, counterparty="Fulano de Tal",
        ))
        [notified] = world.transactions(mine)
        assert (notified["type"], notified["amount"]) == ("INCOME", 200.0)

        pix = bank_tx(200, "2026-11-30", "PIX RECEBIDO FULANO DE TAL", category_id="05070000", tx_id="pix-pend",
                      counterparty="Fulano de Tal", doc="12345678901", status="PENDING")
        world.fake.add_tx(pluggy_account, pix)
        result = world.sync(item_id)["result"]
        assert result["counts"].get("skipped_pending_credit") == 1
        assert [row["id"] for row in world.transactions(mine)] == [notified["id"]]

        world.fake.drop_tx(pluggy_account, "pix-pend")
        posted_id = "pix-pend" if posts_as == "same_id" else "pix-posted"
        world.fake.add_tx(pluggy_account, {**pix, "id": posted_id, "status": "POSTED"})
        world.sync(item_id)
        world.sync(item_id)
        [row] = world.transactions(mine)
        assert (row["id"], row["type"], row["amount"]) == (notified["id"], "INCOME", 200.0)
        assert world.pending() == []
        with importlib.import_module("db").get_db() as conn:
            [of_row] = conn.execute(
                "SELECT role, target_id FROM open_finance_transactions WHERE pluggy_transaction_id = ?", (posted_id,),
            ).fetchall()
        assert of_row["role"] != "REMOVED"


class TestPortabilityNewId:
    """A side of the portability that comes back under another id (the pending one
    that posted) still cancels the other (bug hunt 2026-12-28)."""

    def _pair(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        credit = salary(status="POSTED", tx_id="sal-a")
        debit = {**portability(tx_id="port-a"), "status": "PENDING"}
        world.fake.add_tx(pluggy_account, credit, debit)
        world.sync(item_id)
        assert world.transactions(mine) == []
        return item_id, pluggy_account, mine, credit, debit

    @pytest.mark.parametrize("side", ["debit", "credit"])
    def test_nothing_is_recorded(self, world, monkeypatch, invoices_module, side):
        item_id, pluggy_account, mine, credit, debit = self._pair(world, monkeypatch, invoices_module)
        old = debit if side == "debit" else credit
        world.fake.drop_tx(pluggy_account, old["id"])
        world.fake.add_tx(pluggy_account, {**old, "id": "novo-id", "status": "POSTED"})
        world.sync(item_id)
        world.sync(item_id)
        assert world.transactions(mine) == []
        assert [item for item in world.pending() if item.get("amount") == 1680.0] == []

    def test_another_debit_never_takes_its_place(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine, _credit, debit = self._pair(world, monkeypatch, invoices_module)
        world.fake.drop_tx(pluggy_account, debit["id"])
        world.fake.add_tx(pluggy_account, bank_tx(-1680, "2026-11-30", "ALUGUEL", category_id="05010000"))
        world.sync(item_id)
        assert [(row["type"], row["amount"]) for row in world.transactions(mine)] == [("EXPENSE", 1680.0)]


class TestPortabilityCancelled:
    """O banco cancela a portabilidade: o repasse some e o salario fica na conta.
    O credito anulado (COVERED) ficava sem registro nenhum (bug hunt 2026-12-29)."""

    def _pair(self, world, monkeypatch, invoices_module, touched=False):
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.fake.add_tx(pluggy_account, salary(status="POSTED", tx_id="sal-c"),
                          bank_tx(-5, "2026-11-30", "CAFE", tx_id="cafe"))
        if touched:
            world.sync(item_id)
            [row] = [row for row in world.transactions(mine) if row["type"] == "INCOME"]
            with importlib.import_module("db").get_db() as conn:
                conn.execute("UPDATE transactions SET description = 'Meu salario' WHERE id = ?", (row["id"],))
        world.fake.add_tx(pluggy_account, portability(tx_id="port-c"))
        world.sync(item_id)
        return item_id, pluggy_account, mine

    def _amounts(self, world, mine):
        return sorted((row["type"], row["amount"]) for row in world.transactions(mine))

    def test_the_salary_comes_back(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = self._pair(world, monkeypatch, invoices_module)
        assert self._amounts(world, mine) == [("EXPENSE", 5.0)]
        world.fake.drop_tx(pluggy_account, "port-c")
        world.sync(item_id)
        # Um pull so sem ele nao prova nada: a pendente pode liquidar com outra id.
        assert self._amounts(world, mine) == [("EXPENSE", 5.0)]
        world.sync(item_id)
        world.sync(item_id)
        assert self._amounts(world, mine) == [("EXPENSE", 5.0), ("INCOME", 1680.0)]
        assert world.pending() == []

    @pytest.mark.parametrize("tx_id", ["port-c", "port-novo"])
    def test_and_leaves_again_if_the_transfer_returns(self, world, monkeypatch, invoices_module, tx_id):
        item_id, pluggy_account, mine = self._pair(world, monkeypatch, invoices_module)
        world.fake.drop_tx(pluggy_account, "port-c")
        world.sync(item_id)
        world.sync(item_id)
        world.fake.add_tx(pluggy_account, portability(tx_id=tx_id))
        world.sync(item_id)
        assert self._amounts(world, mine) == [("EXPENSE", 5.0)]

    def test_an_empty_pull_brings_nothing_back(self, world, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = self._pair(world, monkeypatch, invoices_module)
        for tx_id in ("port-c", "sal-c", "cafe"):
            world.fake.drop_tx(pluggy_account, tx_id)
        world.sync(item_id)
        world.sync(item_id)
        assert self._amounts(world, mine) == [("EXPENSE", 5.0)]

    def test_the_entry_the_owner_changed_is_no_longer_flagged(self, world, user, monkeypatch, invoices_module):
        item_id, pluggy_account, mine = self._pair(world, monkeypatch, invoices_module, touched=True)

        def flag():
            with importlib.import_module("db").get_db() as conn:
                return conn.execute(
                    "SELECT conflict FROM open_finance_transactions WHERE user_id = ? AND pluggy_transaction_id = 'sal-c'",
                    (user["id"],),
                ).fetchone()["conflict"]

        assert flag() == "vanished"
        world.fake.drop_tx(pluggy_account, "port-c")
        world.sync(item_id)
        world.sync(item_id)
        assert flag() is None
        assert self._amounts(world, mine) == [("EXPENSE", 5.0), ("INCOME", 1680.0)]

    @pytest.mark.parametrize("side, amounts", [
        ("port-c", [("EXPENSE", 5.0), ("EXPENSE", 1675.0), ("INCOME", 1680.0)]),
        ("sal-c", [("EXPENSE", 5.0), ("EXPENSE", 1680.0), ("INCOME", 1675.0)]),
    ])
    def test_a_side_that_changes_value_frees_the_other(self, world, monkeypatch, invoices_module, side, amounts):
        """Com outro valor eles nao se anulam: o outro lado ficava fora do app para sempre."""
        item_id, pluggy_account, mine = self._pair(world, monkeypatch, invoices_module)
        [raw] = [raw for raw in world.fake.transactions[pluggy_account] if raw["id"] == side]
        raw["amount"] = 1675 if raw["amount"] > 0 else -1675
        world.sync(item_id)
        world.sync(item_id)
        assert self._amounts(world, mine) == amounts

    def test_the_salary_the_owner_approved_is_shown_when_it_leaves(self, world, monkeypatch, invoices_module):
        """Aprovado a mao, o salario fica (e do dono), mas a Conferencia o aponta: o
        repasse saia da conta sem nada no app dizer."""
        item_id, pluggy_account, mine = on_day(world, monkeypatch, invoices_module)
        world.call("patch", "/api/open-finance/settings", json={"auto_record": False})
        world.fake.add_tx(pluggy_account, salary(status="POSTED", tx_id="sal-c"), bank_tx(-5, "2026-11-30", "CAFE"))
        world.sync(item_id)
        [item] = [item for item in world.pending() if item["amount"] == 1680]
        world.approve(item)
        world.fake.add_tx(pluggy_account, portability(tx_id="port-c"))
        world.sync(item_id)
        world.sync(item_id)
        [account] = world.overview()["items"][0]["accounts"]
        assert [row["reason"] for row in account["check"]["conflicts"]] == ["vanished"]
        assert self._amounts(world, mine) == [("INCOME", 1680.0)]

    def test_a_renewed_connection_records_neither_side(self, world, user, monkeypatch, invoices_module):
        """Os dois lados esperavam o mapeamento: o repasse ja anulado virava uma despesa."""
        item_id, pluggy_account, mine = self._pair(world, monkeypatch, invoices_module)
        rows = [{**raw, "id": f"{raw['id']}-novo"} for raw in world.fake.transactions[pluggy_account]]
        world.call("delete", f"/api/open-finance/items/{item_id}", json={"confirm": "Itaú"})
        pluggy_item = world.fake.add_item("Itaú")
        renewed = world.fake.add_account(pluggy_item, "BANK", number="9")
        world.fake.add_tx(renewed, *rows)
        body = world.connect(pluggy_item)
        [account] = next(item for item in body["items"] if item["id"] == body["item_id"])["accounts"]
        world.map(account["id"], account_id=mine)
        world.sync(body["item_id"])
        assert self._amounts(world, mine) == [("EXPENSE", 5.0)]
        assert_identity(user["id"])
