"""A Reserva (059, dono 2026-11-30): o dinheiro guardado no Tesouro Reserva.

O que estes testes protegem (services/reserve.py):
- a conta Reserva fica fora do "Saldo em conta", das despesas, das receitas e
  dos aportes; o Inicio a mostra a parte (`reserve_balance`);
- nunca e a conta padrao, nunca e a Corretora nem em outra moeda;
- a aplicacao e o resgate do Tesouro Reserva que a Pluggy manda de uma conta de
  banco, de qualquer categoria, viram uma TRANSFER banco <-> Reserva
  (`BANK_RESERVE`); sem Reserva, a primeira cria "Tesouro Reserva";
- o que a Pluggy ja tinha gravado como aporte vira a transferencia, no lugar;
- antes de RESERVE_SINCE nada muda (o Tesouro Reserva vendido em outubro);
- a operacao do Tesouro Reserva na Pluggy nunca entra na carteira.
"""

import importlib
from datetime import date

import pytest

import finance_world
from open_finance_world import World as PluggyWorld, bank_tx, connected, fake_pluggy, open_finance_module  # noqa: F401
from test_open_finance_auto import auto_on, of_tx


@pytest.fixture()
def world(client, user):
    return finance_world.World(client, user)


@pytest.fixture()
def clock(app_module, monkeypatch):
    return finance_world.freeze(monkeypatch, date(2026, 11, 30))


@pytest.fixture()
def pluggy(client, auth, fake_pluggy):
    return PluggyWorld(client, auth, fake_pluggy)


def month(home, key):
    return next(item for item in home["flow"] if item["month"] == key)


class TestText:
    @pytest.mark.parametrize("text", [
        "TES RESERV COMP", "TES RESERV VEND", "Tesouro Reserva", "APLICACAO TESOURO RESERVA",
        "Resgate Tesouro Reserva", "TESOURO RESERVA - COMPRA",
    ])
    def test_the_tesouro_reserva(self, text):
        assert importlib.import_module("services.reserve").is_reserve_text(text)

    @pytest.mark.parametrize("text", [
        "COMPRA TESOURO DIRETO", "RF LP SELIC", "RENDE FACIL", "Pix - Reserva do mes", "TESOURO SELIC 2029",
    ])
    def test_anything_else(self, text):
        assert not importlib.import_module("services.reserve").is_reserve_text(text)


class TestAccount:
    def test_a_reserve_account(self, world):
        reserva = world.account("Tesouro Reserva", "SAVINGS", is_reserve=True)
        assert reserva["is_reserve"] is True
        banco = world.account("Banco")
        assert banco["is_reserve"] is False

    def test_it_is_never_the_default(self, world, app_module):
        reserva = world.account("Reserva", "SAVINGS", is_reserve=True)
        response = world.call("patch", f"/api/accounts/{reserva['id']}", expected=400, json={"is_default": True})
        assert "Reserva" in response.get_json()["error"]

    def test_the_default_that_becomes_the_reserve_passes_the_mark(self, world, app_module):
        principal = next(account for account in world.get("/api/accounts") if account["is_default"])
        other = world.account("Banco")
        changed = world.call("patch", f"/api/accounts/{principal['id']}", json={"is_reserve": True}).get_json()
        assert (changed["is_reserve"], changed["is_default"]) == (True, False)
        assert next(account for account in world.get("/api/accounts") if account["is_default"])["id"] == other["id"]

    def test_the_corretora_is_never_the_reserve(self, world, app_module):
        world.call("post", "/api/accounts", expected=400, json={"name": "C", "type": "BROKERAGE", "is_reserve": True})
        corretora = world.account("Corretora", "BROKERAGE")
        world.call("patch", f"/api/accounts/{corretora['id']}", expected=400, json={"is_reserve": True})

    def test_back_to_a_plain_account(self, world, app_module):
        reserva = world.account("Reserva", "SAVINGS", is_reserve=True)
        changed = world.call("patch", f"/api/accounts/{reserva['id']}", json={"is_reserve": False}).get_json()
        assert changed["is_reserve"] is False


class TestHome:
    def test_the_reserve_is_apart_from_the_balance(self, world, clock):
        banco = world.account("Banco", initial=3000)
        reserva = world.account("Tesouro Reserva", "SAVINGS", initial=100, is_reserve=True)
        world.transfer(1400, "2026-11-20", banco, reserva)

        home = world.home(months=2)
        assert home["consolidated_balance"] == 1600
        assert home["reserve_balance"] == 1500
        # A Reserva nao e aporte, nem despesa: so sai do saldo em contas.
        november = month(home, "2026-11")
        assert (november["invested"], november["redeemed"], november["expense"], november["income"]) == (0, 0, 0, 0)
        # O saldo do fim do mes termina no do topo (o inicial da Reserva fica fora).
        assert month(home, "2026-10")["balance"] == 3000
        assert november["balance"] == 1600

    def test_money_back_from_the_reserve(self, world, clock):
        banco = world.account("Banco", initial=0)
        reserva = world.account("Reserva", "SAVINGS", initial=1000, is_reserve=True)
        world.transfer(300, "2026-11-25", reserva, banco)
        home = world.home()
        assert (home["consolidated_balance"], home["reserve_balance"]) == (300, 700)
        assert month(home, "2026-11")["balance"] == 300
        assert month(home, "2026-11")["redeemed"] == 0

    def test_income_in_the_reserve_is_not_income(self, world, clock):
        reserva = world.account("Reserva", "SAVINGS", is_reserve=True)
        world.tx("INCOME", 12.5, "2026-11-28", reserva, "Receita", "Rendimento")
        home = world.home()
        assert home["summary"]["income"] == 0
        assert home["reserve_balance"] == 12.5

    def test_from_the_reserve_to_the_corretora_is_not_an_aporte(self, world, clock):
        reserva = world.account("Reserva", "SAVINGS", initial=1000, is_reserve=True)
        corretora = world.account("Corretora", "BROKERAGE")
        world.transfer(200, "2026-11-25", reserva, corretora)
        november = month(world.home(), "2026-11")
        assert (november["invested"], november["balance"]) == (0, 0)


def reserve_rows(pluggy, user_id):
    db = importlib.import_module("db")
    with db.get_db() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT t.*, a.name AS reserve_name FROM transactions t"
            " JOIN accounts a ON a.id IN (t.account_id, t.transfer_account_id) AND a.is_reserve = 1"
            " WHERE t.user_id = ? ORDER BY t.date", (user_id,),
        ).fetchall()]


class TestPluggy:
    @pytest.mark.parametrize("category_id", ["03010000", "03020000", None])
    def test_the_application_is_a_transfer_to_the_reserve(self, pluggy, user, category_id):
        item_id, _p, made = connected(pluggy, connector_name="Banco do Brasil")
        auto_on(pluggy)
        bank_pluggy, bank = made["bank"][0], made["bank"][2]
        tx = pluggy.fake.add_tx(bank_pluggy, bank_tx(-1400, "2026-11-20", "TES RESERV COMP", category_id=category_id))
        pluggy.sync(item_id)

        [row] = reserve_rows(pluggy, user["id"])
        assert (row["type"], row["amount"], row["source_type"], row["account_id"]) == ("TRANSFER", 1400.0, "BANK_RESERVE", bank)
        assert row["reserve_name"] == "Tesouro Reserva"
        assert of_tx(user["id"], tx)["target_id"] == row["id"]
        assert pluggy.pending() == []
        # Uma segunda puxada nao duplica nada.
        pluggy.sync(item_id)
        assert len(reserve_rows(pluggy, user["id"])) == 1

    def test_the_redemption_comes_back_to_the_bank(self, pluggy, user):
        item_id, _p, made = connected(pluggy, connector_name="Banco do Brasil")
        auto_on(pluggy)
        reserva = pluggy.call("post", "/api/accounts", json={"name": "Minha reserva", "type": "SAVINGS", "is_reserve": True})
        pluggy.fake.add_tx(made["bank"][0], bank_tx(250, "2026-11-25", "TES RESERV VEND", category_id="03010000"))
        pluggy.sync(item_id)
        [row] = reserve_rows(pluggy, user["id"])
        assert (row["type"], row["account_id"], row["transfer_account_id"]) == ("TRANSFER", reserva["id"], made["bank"][2])

    def test_before_the_reserve_nothing_changes(self, pluggy, user):
        item_id, _p, made = connected(pluggy, connector_name="BTG Pactual")
        auto_on(pluggy)
        pluggy.fake.add_tx(made["bank"][0], bank_tx(
            1114.17, "2026-10-21", "TES RESERV VEND", category_id="03010000", category="Automatic investment"))
        pluggy.sync(item_id)
        [row] = pluggy.transactions(made["bank"][2])
        assert (row["type"], row["source_type"]) == ("INCOME", "BROKER_STATEMENT")
        assert reserve_rows(pluggy, user["id"]) == []

    def test_an_aporte_recorded_before_becomes_the_transfer(self, pluggy, user, monkeypatch):
        reserve = importlib.import_module("services.reserve")
        item_id, _p, made = connected(pluggy, connector_name="Banco do Brasil")
        auto_on(pluggy)
        bank = made["bank"][2]
        pluggy.fake.add_tx(made["bank"][0], bank_tx(-1400, "2026-11-20", "TESOURO RESERVA", category_id="03020000"))
        # Como era antes desta regra: o fundo do banco, um aporte.
        with monkeypatch.context() as patch:
            patch.setattr(reserve, "is_reserve_row", lambda row: False)
            pluggy.sync(item_id)
        [before] = pluggy.transactions(bank)
        assert (before["type"], before["source_type"]) == ("EXPENSE", "BANK_INVESTMENT")

        pluggy.sync(item_id)
        [row] = reserve_rows(pluggy, user["id"])
        assert row["id"] == before["id"]
        assert (row["type"], row["source_type"], row["account_id"], row["category"]) == (
            "TRANSFER", "BANK_RESERVE", bank, "Transferencia")
        home = importlib.import_module("services.home")
        db = importlib.import_module("db")
        with db.get_db() as conn:
            listed = home.account_list(conn, user["id"])
            [november] = home.monthly_flow(conn, user["id"], listed, ["2026-11"])
        assert november["invested"] == 0
        assert home.reserve_balance(listed) == 1400

    def test_a_covered_application_gets_its_transfer(self, pluggy, user, monkeypatch):
        reserve = importlib.import_module("services.reserve")
        item_id, _p, made = connected(pluggy, connector_name="Banco do Brasil")
        auto_on(pluggy)
        tx = pluggy.fake.add_tx(made["bank"][0], bank_tx(-1400, "2026-11-20", "TES RESERV COMP", category_id="03010000"))
        with monkeypatch.context() as patch:
            patch.setattr(reserve, "is_reserve_row", lambda row: False)
            pluggy.sync(item_id)
        assert of_tx(user["id"], tx)["role"] == "COVERED"
        assert pluggy.transactions(made["bank"][2]) == []

        pluggy.sync(item_id)
        [row] = reserve_rows(pluggy, user["id"])
        assert (row["type"], row["amount"]) == ("TRANSFER", 1400.0)
        assert (of_tx(user["id"], tx)["role"], of_tx(user["id"], tx)["target_id"]) == ("MATCHED", row["id"])


class TestPortfolio:
    def test_the_tesouro_reserva_never_enters_the_portfolio(self, app_module, user):
        module = importlib.import_module("services.open_finance_investments")
        db = importlib.import_module("db")
        op = {"name": "Tesouro Reserva", "code": None, "pluggy_type": "FIXED_INCOME", "op_type": "BUY"}
        with db.get_db() as conn:
            assert module.decide(conn, user["id"], op) == ("DISMISSED", module.RESERVE_REASON, None)
