"""O rendimento da Wise pelo saldo (dono, 2026-12-05; services/balance_yield.py).

A Wise paga juros todo dia sobre o saldo em dolar e a Pluggy nao manda a linha:
o saldo do banco sobe sem movimento. O que estes testes protegem:
- depois do pull, numa conta em outra moeda com a Conferencia sem nada em
  aberto, o que o banco tem a mais (pequeno) vira UMA receita "Rendimento" no
  mes, que cresce a cada pull e nunca duplica; no mes seguinte, outra linha;
- a Conferencia nao a lista como "so no app" e fica em 0 (senao o mesmo
  rendimento voltaria a cada pull);
- nunca grava: um deposito sem linha (acima do teto de 1% ou do que o saldo
  renderia desde o ultimo rendimento), com um movimento sem par na Conferencia,
  com uma linha pendente no pull (o banco ja a conta), numa conta em reais, sem
  Gravar sozinho;
- o banco com menos e a Conferencia limpa: a linha do mes encolhe;
- uma linha que o dono mudou de conta ou de tipo nao e mais tocada;
- nenhuma linha do banco ou aviso a toma como par;
- a receita fica fora dos totais em reais (047).
"""

import importlib
from datetime import date

import pytest

from finance_world import freeze
from open_finance_world import World, bank_tx, fake_pluggy, open_finance_module  # noqa: F401

SETTINGS = "/api/open-finance/settings"


@pytest.fixture()
def world(client, auth, fake_pluggy):
    return World(client, auth, fake_pluggy)


def rows_of(ids):
    """As linhas de rendimento da Wise deste teste (o banco e de toda a sessao)."""
    db = importlib.import_module("db")
    with db.get_db() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM transactions WHERE source_type = 'BALANCE_YIELD' AND account_id = ? ORDER BY date",
            (ids["wise"],),
        ).fetchall()]


def usd_tx(amount, day, description="Transfer sent"):
    tx = bank_tx(amount, day, description=description)
    tx["currencyCode"] = "USD"
    return tx


def wise_world(world, *, bank_balance=110.65, initial=110.27, currency="USD", auto=True):
    """A Wise (dolar) mapeada no MeuPluggy, com o saldo do app em `initial`."""
    fake = world.fake
    pluggy_item = fake.add_item("MeuPluggy")
    pluggy_account = fake.add_account(pluggy_item, "BANK", name="Wise USD", number="USD-1", balance=bank_balance)
    fake.accounts[pluggy_item][0]["currencyCode"] = currency
    body = world.connect(pluggy_item)
    item = next(entry for entry in body["items"] if entry["id"] == body["item_id"])
    of_id = item["accounts"][0]["id"]
    wise = world.account("Wise", institution="Wise", currency=currency, initial_balance=initial)
    world.map(of_id, account_id=wise)
    if auto:
        world.call("patch", SETTINGS, json={"auto_record": True})
    return {"item": body["item_id"], "pluggy_item": pluggy_item, "pluggy": pluggy_account, "of": of_id,
            "wise": wise}


def set_bank_balance(world, ids, value):
    world.fake.accounts[ids["pluggy_item"]][0]["balance"] = value


def wise_check(world, ids):
    return next(
        account for item in world.overview()["items"] for account in item["accounts"] if account["id"] == ids["of"]
    )


class TestRecords:
    def test_the_gap_becomes_one_yield_income_that_grows_in_the_month(self, world):
        ids = wise_world(world)
        world.sync(ids["item"])
        rows = rows_of(ids)
        assert [(row["account_id"], row["amount"], row["type"], row["date"], row["source_id"]) for row in rows] == [
            (ids["wise"], 0.38, "INCOME", "2026-10-27", f"{ids['wise']}:2026-10"),
        ]
        assert rows[0]["category"] == "Receita" and rows[0]["category_id"] == world.category_id("Receita")
        assert rows[0]["description"] == "Rendimento Wise"

        # Mesmo saldo: nada muda, nada duplica.
        world.sync(ids["item"])
        assert [row["amount"] for row in rows_of(ids)] == [0.38]

        # Rendeu mais 0,01: a mesma linha cresce.
        set_bank_balance(world, ids, 110.66)
        world.sync(ids["item"])
        assert [row["amount"] for row in rows_of(ids)] == [0.39]

        check = wise_check(world, ids)
        assert (check["pluggy_balance"], check["app_balance"], check["difference"]) == (110.66, 110.66, 0)
        assert check["check"]["app_only"] == []

    def test_next_month_is_another_line(self, world, monkeypatch):
        ids = wise_world(world)
        world.sync(ids["item"])
        freeze(monkeypatch, date(2026, 11, 3))
        set_bank_balance(world, ids, 110.70)
        world.sync(ids["item"])
        assert [(row["date"], row["amount"]) for row in rows_of(ids)] == [("2026-10-27", 0.38), ("2026-11-03", 0.05)]

    def test_matched_outflows_do_not_block_it(self, world):
        ids = wise_world(world, initial=171.0, bank_balance=110.65)
        world.fake.add_tx(ids["pluggy"], usd_tx(-60.73, "2026-09-28"))
        world.sync(ids["item"])
        assert [row["amount"] for row in rows_of(ids)] == [0.38]

    def test_less_in_the_bank_shrinks_the_months_line(self, world):
        ids = wise_world(world)
        world.sync(ids["item"])
        set_bank_balance(world, ids, 110.50)
        world.sync(ids["item"])
        assert [row["amount"] for row in rows_of(ids)] == [0.23]
        set_bank_balance(world, ids, 110.00)
        world.sync(ids["item"])
        assert rows_of(ids) == []

    def test_a_line_the_owner_changed_is_left_alone(self, world):
        ids = wise_world(world)
        world.sync(ids["item"])
        db = importlib.import_module("db")
        with db.get_db() as conn:
            conn.execute("UPDATE transactions SET type = 'EXPENSE' WHERE source_type = 'BALANCE_YIELD' AND account_id = ?",
                         (ids["wise"],))
        for _ in range(3):
            world.sync(ids["item"])
        assert [(row["type"], row["amount"]) for row in rows_of(ids)] == [("EXPENSE", 0.38)]

    def test_no_bank_line_or_notice_takes_it_as_its_pair(self, world, app_module):
        ids = wise_world(world)
        world.sync(ids["item"])
        db = importlib.import_module("db")
        inbox_store = importlib.import_module("services.inbox_store")
        user_id = rows_of(ids)[0]["user_id"]
        with db.get_db() as conn:
            found = inbox_store.existing_rows(
                conn, user_id, entry_type="INCOME", direction="IN", cents=38, date_text="2026-10-27",
                account_id=ids["wise"],
            )
        assert found == []

    def test_it_stays_out_of_every_reais_total(self, world):
        ids = wise_world(world)
        world.sync(ids["item"])
        home = world.call("get", "/api/home")
        assert home["summary"]["income"] == 0
        assert world.call("get", "/api/transactions") == []
        assert len(world.call("get", f"/api/transactions?account_id={ids['wise']}")) == 1


class TestNeverRecords:
    def test_a_deposit_without_its_line_is_above_the_ceiling(self, world):
        ids = wise_world(world, bank_balance=150.27)
        world.sync(ids["item"])
        assert rows_of(ids) == []
        assert wise_check(world, ids)["difference"] == 40.0

    def test_more_than_the_balance_could_earn_since_the_last_movement(self, world):
        # Saiu US$ 60,73 em 20/10 (7 dias): 0,38 sobre ~110 seria ~18% a.a.
        ids = wise_world(world, initial=171.0, bank_balance=110.65)
        world.fake.add_tx(ids["pluggy"], usd_tx(-60.73, "2026-10-20"))
        world.sync(ids["item"])
        assert rows_of(ids) == []

    def test_a_pending_line_the_bank_already_counts(self, world):
        ids = wise_world(world, bank_balance=110.65 + 0.20)
        pending = usd_tx(0.20, "2026-10-27", description="Refund")
        pending["status"] = "PENDING"
        world.fake.add_tx(ids["pluggy"], pending)
        world.sync(ids["item"])
        assert rows_of(ids) == []

    def test_a_negative_difference(self, world):
        ids = wise_world(world, bank_balance=110.20)
        world.sync(ids["item"])
        assert rows_of(ids) == []

    def test_an_open_line_in_the_conference(self, world):
        # Uma saida que o banco lista e o app tem, e uma do app que o banco nao
        # tem (5,00): a sobra de 0,38 e a mesma, mas a Conferencia tem o que
        # explicar, entao so aponta.
        ids = wise_world(world, initial=110.27 + 60.73 + 5.0)
        world.fake.add_tx(ids["pluggy"], usd_tx(-60.73, "2026-10-20"))
        db = importlib.import_module("db")
        with db.get_db() as conn:
            conn.execute(
                "INSERT INTO transactions (id, user_id, account_id, amount, date, category, description, type) "
                "SELECT ?, user_id, id, 5.0, '2026-10-21', 'Outros', 'Digitada', 'EXPENSE' FROM accounts WHERE id = ?",
                (db.new_id(), ids["wise"]),
            )
        world.sync(ids["item"])
        assert rows_of(ids) == []
        assert wise_check(world, ids)["difference"] == 0.38

    def test_a_reais_account(self, world):
        ids = wise_world(world, currency="BRL")
        world.sync(ids["item"])
        assert rows_of(ids) == []

    def test_without_auto_record(self, world):
        ids = wise_world(world, auto=False)
        world.sync(ids["item"])
        assert rows_of(ids) == []


class TestCredibleYield:
    @pytest.fixture()
    def balance_yield(self, app_module):
        return importlib.import_module("services.balance_yield")

    def test_ceiling_is_one_percent_or_one_unit(self, balance_yield):
        empty = {"bank_only_count": 0, "app_only_count": 0, "awaiting_count": 0, "awaiting_bank_count": 0,
                 "conflicts": []}
        assert balance_yield.credible_yield(100, 110.65, empty) == 100
        assert balance_yield.credible_yield(101, 110.65, empty) == 101  # 1% de 110,65 = 1,1065
        assert balance_yield.credible_yield(111, 110.65, empty) == 0
        assert balance_yield.credible_yield(5000, 10000.0, empty) == 5000
        assert balance_yield.credible_yield(-5, 110.65, empty) == 0
        assert balance_yield.credible_yield(5, 110.65, None) == 0
        for key in ("bank_only_count", "app_only_count", "awaiting_count", "awaiting_bank_count"):
            assert balance_yield.credible_yield(5, 110.65, {**empty, key: 1}) == 0
        assert balance_yield.credible_yield(5, 110.65, {**empty, "conflicts": [{"id": "x"}]}) == 0
        # O teto do tempo: 110,65 a 6% a.a. rende ~1,8 centavo por dia.
        assert balance_yield.credible_yield(2, 110.65, empty, days=0) == 2
        assert balance_yield.credible_yield(3, 110.65, empty, days=1) == 0
        assert balance_yield.credible_yield(38, 110.65, empty, days=59) == 38
        assert balance_yield.credible_yield(38, 110.65, empty, days=7) == 0
