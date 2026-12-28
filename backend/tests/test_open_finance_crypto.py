"""A compra de Bitcoin da BTG vira a compra na carteira (dono, 2026-12-04).

Do real (BTG, 27/11 e 03/12/2026): a Pluggy nao da posicao nem operacao de cripto,
so duas linhas no extrato da corretora no mesmo segundo, "COMPRA DE CRIPTOATIVO -
BITCOIN" (99,01) e "COBRANCA CORRETAGEM CRIPTOATIVO - BITCOIN" (0,99).
O que estes testes protegem:
- a compra entra no BTC sozinha, com a taxa da mesma hora e a quantidade estimada
  pela cotacao mais perto, sem caixa (o extrato ja e o caixa: o dinheiro sai uma vez);
- duas compras no mesmo dia ficam cada uma com a sua taxa;
- a compra que o dono ja digitou e ligada, nunca duplicada;
- sem cotacao perto, espera o "Lancar"; apagada no Extrato, nunca volta.
"""

import importlib
import uuid

import pytest

from open_finance_world import World, bank_tx, fake_pluggy, open_finance_module  # noqa: F401
from test_auto_record import rows_of
from test_open_finance_auto import auto_on, meupluggy

BUY = "COMPRA DE CRIPTOATIVO - BITCOIN"
FEE = "COBRANÇA CORRETAGEM CRIPTOATIVO - BITCOIN"


@pytest.fixture()
def world(client, auth, fake_pluggy):
    return World(client, auth, fake_pluggy)


@pytest.fixture()
def crypto():
    return importlib.import_module("services.open_finance_crypto")


@pytest.fixture()
def corretora(world):
    made = meupluggy(world)
    auto_on(world)
    world.made = made
    return made["btg:0002/2-2X"]


def line(amount, moment, text):
    """Uma linha do extrato com hora (`moment` em UTC, como a Pluggy manda)."""
    tx = bank_tx(amount, moment[:10], text)
    tx["date"] = f"{moment}.000Z"
    return tx


def statement(world, of_broker, *lines):
    ids = [world.fake.add_tx(of_broker, tx) for tx in lines]
    world.sync(world.made["items"]["btg"])
    return ids


def holding(world, user, quotes=()):
    """O dono ja tem BTC (a compra de outubro) e as cotacoes de mercado gravadas."""
    world.call("post", "/api/investments", json={
        "asset_class": "OTHER", "ticker_or_name": "BTC", "quantity": 0.001, "average_price": 400000.0,
        "metadata": {"purchase_date": "2026-10-01", "cash_account_id": None},
    })
    [asset] = rows_of("assets", "user_id = ? AND ticker = 'BTC'", (user["id"],))
    db = importlib.import_module("db")
    with db.get_db() as conn:
        for quoted_at, price in quotes:
            conn.execute(
                "INSERT INTO price_quotes (id, user_id, asset_id, price, quoted_at, source) VALUES (?, ?, ?, ?, ?, 'market')",
                (str(uuid.uuid4()), user["id"], asset["id"], price, quoted_at),
            )
    return asset


def btc_buys(user):
    return rows_of(
        "investment_transactions",
        "user_id = ? AND asset_id IN (SELECT id FROM assets WHERE ticker = 'BTC') ORDER BY transaction_date, quantity",
        (user["id"],),
    )


def operations(user):
    return rows_of("open_finance_investment_operations", "user_id = ? AND pluggy_type = 'CRYPTO' ORDER BY amount", (user["id"],))


class TestPure:
    @pytest.mark.parametrize("text, pattern, ticker", [
        (BUY, "BUY_TEXT", "BTC"),
        (FEE, "FEE_TEXT", "BTC"),
        (FEE, "BUY_TEXT", None),
        ("COMPRA - CDB BANCO C6", "BUY_TEXT", None),
    ])
    def test_lines(self, crypto, text, pattern, ticker):
        assert crypto.line_crypto(text, getattr(crypto, pattern)) == ticker

    def test_the_cost_is_what_was_paid(self, crypto):
        quantity, unit_price = crypto.estimate(99.01, 330000.0)
        assert quantity == 0.00030003
        assert abs(quantity * unit_price - 99.01) < 0.000001

    def test_each_fee_goes_to_the_buy_of_its_second(self, crypto):
        dates = importlib.import_module("dates")
        at = dates.parse_iso_datetime
        buys = [
            {"id": "a", "date": "2026-12-03", "ticker": "BTC", "moment": at("2026-12-03T14:21:05Z")},
            {"id": "b", "date": "2026-12-03", "ticker": "BTC", "moment": at("2026-12-03T18:20:23Z")},
        ]
        fees = [
            {"id": "y", "date": "2026-12-03", "ticker": "BTC", "moment": at("2026-12-03T18:20:23Z"), "amount": 3.96},
            {"id": "x", "date": "2026-12-03", "ticker": "BTC", "moment": at("2026-12-03T14:21:04Z"), "amount": 1.11},
            {"id": "z", "date": "2026-12-02", "ticker": "BTC", "moment": at("2026-12-02T14:21:04Z"), "amount": 9.0},
        ]
        paired = crypto.pair_fees(buys, fees)
        assert {buy: fee["amount"] for buy, fee in paired.items()} == {"a": 1.11, "b": 3.96}


class TestRecorded:
    def test_the_buy_lands_in_btc_with_its_fee_and_no_second_cash(self, world, corretora, user):
        of_broker, _of, account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0), ("2026-10-22T19:00:00Z", 360000.0)])
        statement(
            world, of_broker,
            line(-99.01, "2026-10-21T20:02:51", BUY),
            line(-0.99, "2026-10-21T20:02:51", FEE),
        )
        world.sync(world.made["items"]["btg"])
        [_october, bought] = btc_buys(user)
        assert (bought["transaction_date"], bought["quantity"], bought["fee_amount"]) == ("2026-10-21", 0.00030003, 0.99)
        assert abs(bought["quantity"] * bought["unit_price"] - 99.01) < 0.000001
        assert '"estimated_quantity": true' in bought["metadata"] and "cash_account_id" not in bought["metadata"]
        # O caixa e so o extrato: 99,01 + 0,99 saem da Corretora uma vez.
        assert sorted(row["amount"] for row in world.transactions(account)) == [0.99, 99.01]
        [op] = operations(user)
        assert (op["state"], op["investment_id"], op["expenses"]) == ("RECORDED", bought["id"], 0.99)

    def test_two_buys_the_same_day_each_with_its_fee(self, world, corretora, user):
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-22T14:00:00Z", 330000.0), ("2026-10-22T18:00:00Z", 300000.0)])
        statement(
            world, of_broker,
            line(-111.42, "2026-10-22T14:21:05", BUY),
            line(-1.11, "2026-10-22T14:21:04", FEE),
            line(-396.04, "2026-10-22T18:20:23", BUY),
            line(-3.96, "2026-10-22T18:20:23", FEE),
        )
        bought = {round(row["quantity"] * row["unit_price"], 2): row for row in btc_buys(user)[1:]}
        assert bought[111.42]["fee_amount"] == 1.11 and bought[111.42]["quantity"] == round(111.42 / 330000, 8)
        assert bought[396.04]["fee_amount"] == 3.96 and bought[396.04]["quantity"] == round(396.04 / 300000, 8)

    def test_a_fee_that_comes_later_joins_its_buy(self, world, corretora, user):
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0)])
        statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        assert btc_buys(user)[1]["fee_amount"] == 0
        statement(world, of_broker, line(-0.99, "2026-10-21T20:02:51", FEE))
        assert btc_buys(user)[1]["fee_amount"] == 0.99

    def test_a_repeat_writes_nothing(self, world, corretora, user):
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0)])
        statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        world.sync(world.made["items"]["btg"])
        assert len(btc_buys(user)) == 2 and len(operations(user)) == 1


class TestNeverTwice:
    def test_a_typed_buy_is_linked(self, world, corretora, user):
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0)])
        [typed] = world.call("post", "/api/investments", json={
            "asset_class": "OTHER", "ticker_or_name": "BTC", "quantity": 0.0003, "average_price": 333366.67,
            "metadata": {"purchase_date": "2026-10-21", "cash_account_id": None},
        })
        statement(world, of_broker, line(-100.0, "2026-10-21T20:02:51", BUY))
        assert len(btc_buys(user)) == 2
        [op] = operations(user)
        assert (op["state"], op["investment_id"]) == ("LINKED", typed["id"])

    def test_deleted_in_the_extrato_never_comes_back(self, world, corretora, user):
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0)])
        statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        bought = btc_buys(user)[1]
        world.call("delete", f"/api/investments/{bought['id']}")
        world.sync(world.made["items"]["btg"])
        world.sync(world.made["items"]["btg"])
        assert len(btc_buys(user)) == 1
        [op] = operations(user)
        assert op["state"] == "DISMISSED"


class TestReviewCases:
    def test_a_line_reissued_with_a_new_id_keeps_the_same_buy(self, world, corretora, user):
        """A Pluggy reemite a linha com outro id: a antiga some (o caixa dela sai) e a
        nova adota a compra ja gravada, nunca uma segunda."""
        of_broker, _of, account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0)])
        [old] = statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        bought = btc_buys(user)[1]
        world.fake.drop_tx(of_broker, old)
        statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        assert [row["id"] for row in btc_buys(user)[1:]] == [bought["id"]]
        [op] = operations(user)
        assert op["state"] == "RECORDED" and op["investment_id"] == bought["id"] and old not in op["op_key"]
        assert [row["amount"] for row in world.transactions(account)] == [99.01]

    @pytest.mark.parametrize("synced", [False, True])
    def test_a_deleted_buy_stays_deleted_under_a_new_id(self, world, corretora, user, synced):
        """The owner deleted the buy: the line that the bank lists again under another
        id never brings it back (bug hunt 2026-12-28)."""
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0)])
        [old] = statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        kept, bought = btc_buys(user)
        world.call("delete", f"/api/investments/{bought['id']}", expected=(200, 204))
        if synced:
            statement(world, of_broker)
        world.fake.drop_tx(of_broker, old)
        statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        assert [row["id"] for row in btc_buys(user)] == [kept["id"]]
        assert [op["state"] for op in operations(user)] == ["DISMISSED"]

    def test_a_waiting_buy_is_not_doubled_under_a_new_id(self, world, corretora, user):
        """Without a near quote the buy waits: reissued, it still waits once."""
        of_broker, _of, _account = corretora
        holding(world, user)
        [old] = statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        world.fake.drop_tx(of_broker, old)
        [new] = statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        [op] = operations(user)
        assert op["state"] == "HELD" and new in op["op_key"]

    @pytest.mark.parametrize("day", ["2026-10-21", "2026-10-22"])
    def test_another_buy_of_the_same_amount_after_a_deleted_one_counts(self, world, corretora, user, day):
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0)])
        statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        kept, bought = btc_buys(user)
        world.call("delete", f"/api/investments/{bought['id']}", expected=(200, 204))
        statement(world, of_broker, line(-99.01, f"{day}T21:30:00", BUY))
        after = [row["id"] for row in btc_buys(user)]
        assert len(after) == 2 and kept["id"] in after and bought["id"] not in after

    def test_a_typed_buy_paid_from_another_account_waits(self, world, corretora, user):
        """Digitada com o caixa na conta corrente: o extrato tambem tira da Corretora.
        Ligar esconderia a saida dupla; o dono decide."""
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-21T19:00:00Z", 330000.0)])
        bank = world.account("Conta do teste")
        world.call("post", "/api/investments", json={
            "asset_class": "OTHER", "ticker_or_name": "BTC", "quantity": 0.0003, "average_price": 333366.67,
            "metadata": {"purchase_date": "2026-10-21", "cash_account_id": bank},
        })
        statement(world, of_broker, line(-100.0, "2026-10-21T20:02:51", BUY))
        assert len(btc_buys(user)) == 2
        [op] = operations(user)
        assert op["state"] == "HELD" and op["held_reason"].startswith("refused:")

    def test_a_late_fee_never_touches_a_buy_the_owner_launched(self, world, corretora, user):
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-01T19:00:00Z", 330000.0)])
        statement(world, of_broker, line(-99.01, "2026-10-21T20:02:51", BUY))
        [held] = operations(user)
        assert held["state"] == "HELD"
        key = held["op_key"]
        world.call("post", "/api/investments", json={
            "asset_class": "OTHER", "ticker_or_name": "BTC", "quantity": 0.0003, "average_price": 333366.67,
            "metadata": {"purchase_date": "2026-10-21", "open_finance_op_key": key, "cash_account_id": None},
        })
        statement(world, of_broker, line(-0.99, "2026-10-21T20:02:51", FEE))
        assert btc_buys(user)[1]["fee_amount"] == 0

    def test_the_rebuild_never_resets_a_crypto_operation(self, crypto):
        rebuild = importlib.import_module("services.open_finance_rebuild")
        db = importlib.import_module("db")
        with db.get_db() as conn:
            user_id = "u-rebuild"
            conn.execute("INSERT INTO users (id, email, password_hash) VALUES (?, ?, 'x')", (user_id, "rebuild@example.com"))
            conn.execute("INSERT INTO open_finance_items (id, user_id, pluggy_item_id) VALUES ('it', ?, 'p')", (user_id,))
            for key, kind in (("pluggy-inv:crypto:a", "CRYPTO"), ("pluggy-inv:b", "EQUITY")):
                conn.execute(
                    """INSERT INTO open_finance_investment_operations (id, user_id, of_item_id, op_key, pluggy_investment_id,
                       pluggy_type, op_type, trade_date, state) VALUES (?, ?, 'it', ?, 'x', ?, 'BUY', '2026-10-21', 'DISMISSED')""",
                    (key, user_id, key, kind),
                )
            found = rebuild._operations_to_reset(conn, user_id, "2026-10", set(), [])
            conn.rollback()
        assert found == ["pluggy-inv:b"]


class TestHeld:
    def test_without_a_near_quote_it_waits_for_the_owner(self, world, corretora, user):
        of_broker, _of, _account = corretora
        holding(world, user, [("2026-10-01T19:00:00Z", 330000.0)])
        # A lista "para voce lancar" so vem com a carteira da corretora (uma posicao qualquer).
        pluggy_item = next(key for key, rows in world.fake.accounts.items() if any(row["id"] == of_broker for row in rows))
        world.fake.add_position(pluggy_item, "ITSA4", 30, value=12.61)
        statement(
            world, of_broker,
            line(-99.01, "2026-10-21T20:02:51", BUY),
            line(-0.99, "2026-10-21T20:02:51", FEE),
        )
        assert len(btc_buys(user)) == 1
        held = world.call("get", "/api/open-finance")["investments"]["held"]
        [entry] = [row for row in held if row["pluggy_type"] == "CRYPTO"]
        assert entry["reason"] == "missing:quote" and entry["amount"] == 99.01
        prefill = entry["prefill"]
        assert (prefill["asset_class"], prefill["ticker_or_name"], prefill["cash_account_id"]) == ("OTHER", "BTC", None)
        assert prefill["metadata"]["other_costs"] == 0.99
        world.call("post", "/api/investments", json={
            "asset_class": "OTHER", "ticker_or_name": "BTC", "quantity": 0.0003, "average_price": 330033.33,
            "metadata": {**prefill["metadata"], "cash_account_id": None},
        })
        [op] = operations(user)
        assert op["state"] == "RECORDED"
