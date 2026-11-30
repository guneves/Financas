"""O lancamento futuro de uma conta (dono, 2026-11-29).

O Itau mostrou R$ 1.680 de receita antes de o salario cair: a empresa manda a
folha ao banco dias antes, e o Open Finance traz o credito agendado como
PENDING com a data do pagamento. "Trazer pendentes" (052) gravava isso como
receita ja recebida.

O que estes testes protegem:

- numa conta, a pendente com data depois de hoje pula (`skipped_future`): nao
  vira lancamento nem item do Aprovar;
- a SAIDA pendente de hoje (o Pix processando) continua entrando na hora; a
  ENTRADA pendente nunca (test_open_finance_pending_credit.py);
- a que um pull antigo ja gravou sai sozinha, se intocada;
- quando a data chega, a mesma id volta liquidada e grava uma vez so;
- no cartao, a pendente nunca e "futura" (e a compra da fatura aberta).
"""

import importlib
from datetime import date

import pytest

from open_finance_world import World, bank_tx, card_tx, connected, fake_pluggy, open_finance_module  # noqa: F401
from test_open_finance_auto import auto_on, pin_today


@pytest.fixture()
def world(client, auth, fake_pluggy):
    return World(client, auth, fake_pluggy)


@pytest.fixture()
def rules(app_module):
    return importlib.import_module("services.open_finance_inbox")


def salary(status="PENDING", tx_id=None, day="2026-11-30"):
    return bank_tx(1680, day, "SALARIO EMPRESA X LTDA", category_id="01010000", tx_id=tx_id, status=status)


class TestNormalize:
    def test_a_future_pending_bank_row_is_skipped(self, rules):
        with pytest.raises(rules.Skip) as skip:
            rules.normalize_transaction(salary(), "BANK", include_pending=True, today="2026-11-29")
        assert str(skip.value) == rules.STATUS_SKIPPED_FUTURE

    def test_a_pending_debit_of_today_still_enters(self, rules):
        tx = rules.normalize_transaction(
            bank_tx(-45, "2026-11-29", "PIX FULANO", status="PENDING"), "BANK", include_pending=True, today="2026-11-29",
        )
        assert (tx["direction"], tx["amount_cents"]) == ("OUT", 4500)

    def test_a_posted_row_is_never_future(self, rules):
        tx = rules.normalize_transaction(salary(status="POSTED"), "BANK", include_pending=True, today="2026-11-29")
        assert tx["date"] == "2026-11-30"

    def test_a_card_pending_row_is_never_future(self, rules):
        tx = rules.normalize_transaction(
            card_tx(90, "2026-12-05", status="PENDING"), "CREDIT", charge_sign=-1, include_pending=True,
            today="2026-11-29",
        )
        assert tx["amount_cents"] == 9000

    def test_without_today_a_future_debit_enters(self, rules):
        tx = rules.normalize_transaction(bank_tx(-90, "2026-11-30", "BOLETO", status="PENDING"), "BANK",
                                         include_pending=True)
        assert tx["date"] == "2026-11-30"


class TestPull:
    def test_the_scheduled_salary_is_not_income_yet(self, world, monkeypatch, invoices_module):
        item_id, _p, made = connected(world)
        pluggy_account, _of, mine = made["bank"]
        auto_on(world)
        world.fake.add_tx(pluggy_account, salary())
        pin_today(monkeypatch, invoices_module, date(2026, 11, 29))
        result = world.sync(item_id)["result"]
        assert result["counts"].get("skipped_future") == 1
        assert world.transactions(mine) == [] and world.pending() == []

    def test_what_an_older_pull_recorded_leaves(self, world, monkeypatch, invoices_module):
        item_id, _p, made = connected(world)
        pluggy_account, _of, mine = made["bank"]
        auto_on(world)
        world.fake.add_tx(pluggy_account, salary(tx_id="sal-1"))
        # O pull de antes desta regra: a pendente de 30/11 entrou como receita.
        normalize = importlib.import_module("services.open_finance_inbox").normalize_transaction
        monkeypatch.setattr(
            importlib.import_module("services.open_finance").open_finance_inbox, "normalize_transaction",
            lambda raw, *a, today=None, **k: normalize({**raw, "status": "POSTED"}, *a, **k),
        )
        pin_today(monkeypatch, invoices_module, date(2026, 11, 29))
        world.sync(item_id)
        [row] = world.transactions(mine)
        assert (row["type"], row["amount"]) == ("INCOME", 1680.0)
        monkeypatch.setattr(
            importlib.import_module("services.open_finance").open_finance_inbox, "normalize_transaction", normalize,
        )
        result = world.sync(item_id)["result"]
        assert result["removed"] == 1
        assert world.transactions(mine) == [] and world.pending() == []

    def test_on_the_day_it_posts_once(self, world, monkeypatch, invoices_module):
        item_id, _p, made = connected(world)
        pluggy_account, _of, mine = made["bank"]
        auto_on(world)
        world.fake.add_tx(pluggy_account, salary(tx_id="sal-2"))
        pin_today(monkeypatch, invoices_module, date(2026, 11, 29))
        world.sync(item_id)
        assert world.transactions(mine) == []
        world.fake.drop_tx(pluggy_account, "sal-2")
        world.fake.add_tx(pluggy_account, salary(status="POSTED", tx_id="sal-2"))
        pin_today(monkeypatch, invoices_module, date(2026, 11, 30))
        world.sync(item_id)
        world.sync(item_id)
        [row] = world.transactions(mine)
        assert (row["type"], row["amount"], row["date"]) == ("INCOME", 1680.0, "2026-11-30")

    def test_a_pending_pix_of_today_is_recorded_at_once(self, world, monkeypatch, invoices_module):
        item_id, _p, made = connected(world)
        pluggy_account, _of, mine = made["bank"]
        auto_on(world)
        world.fake.add_tx(pluggy_account, bank_tx(-45, "2026-11-29", "PIX FULANO", category_id="05070000",
                                                  counterparty="Fulano de Tal", doc="12345678901", status="PENDING"))
        pin_today(monkeypatch, invoices_module, date(2026, 11, 29))
        world.sync(item_id)
        [row] = world.transactions(mine)
        assert (row["type"], row["amount"]) == ("EXPENSE", 45.0)
