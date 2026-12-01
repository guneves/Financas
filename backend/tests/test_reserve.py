"""A Reserva: o Tesouro Reserva na carteira, discriminado (dono, 2026-12-01).

O que estes testes protegem (services/reserve.py):
- o texto do banco que e Tesouro Reserva (e o que nao e);
- a Selic como indexador (BCB 11): o fator e a validacao;
- a categoria RESERVA (calculada na leitura), que nunca e Tesouro Direto (o
  arquivo de precos) e fica fora das metas e da alocacao;
- a aplicacao do banco vira o caixa `BANK_RESERVE` (nunca despesa) e a compra do
  titulo "TESOURO RESERVA" na carteira; o resgate baixa as compras (PEPS);
- o Inicio mostra "Reserva" a parte do "Investido";
- o que ja estava gravado (o aporte `BANK_INVESTMENT`, a transferencia para a
  conta Reserva do PR #112, a linha COVERED) e convertido, e a conta sai;
- antes de RESERVE_SINCE nada muda; a operacao da Pluggy nunca entra na carteira.
"""

import importlib
import uuid
from datetime import datetime

import pytest

import finance_world
from open_finance_world import World as PluggyWorld, bank_tx, connected, fake_pluggy, open_finance_module  # noqa: F401
from test_open_finance_auto import auto_on, of_tx


@pytest.fixture()
def pluggy(client, auth, fake_pluggy):
    return PluggyWorld(client, auth, fake_pluggy)


def module(name):
    return importlib.import_module(name)


def reserve_movements(user_id):
    db = module("db")
    with db.get_db() as conn:
        rows = conn.execute(
            """
            SELECT it.*, a.ticker FROM investment_transactions it JOIN assets a ON a.id = it.asset_id
            WHERE it.user_id = ? AND a.ticker = 'TESOURO RESERVA' ORDER BY it.transaction_date, it.quantity DESC
            """,
            (user_id,),
        ).fetchall()
    return [{**dict(row), "metadata": db.parse_metadata_value(row["metadata"]) or {}} for row in rows]


def cash_rows(pluggy, account_id):
    return [row for row in pluggy.transactions(account_id) if row["source_type"] == "BANK_RESERVE"]


class TestText:
    @pytest.mark.parametrize("text", [
        "TES RESERV COMP", "TES RESERV VEND", "Tesouro Reserva", "APLICACAO TESOURO RESERVA",
        "Resgate Tesouro Reserva", "TESOURO RESERVA - COMPRA",
    ])
    def test_the_tesouro_reserva(self, text):
        assert module("services.reserve").is_reserve_text(text)

    @pytest.mark.parametrize("text", [
        "COMPRA TESOURO DIRETO", "RF LP SELIC", "RENDE FACIL", "Pix - Reserva do mes", "TESOURO SELIC 2029",
    ])
    def test_anything_else(self, text):
        assert not module("services.reserve").is_reserve_text(text)


class TestSelic:
    def test_the_factor_is_the_selic_plus_the_rate(self):
        fixed_income = module("services.fixed_income")
        daily = [0.0005] * 10
        assert fixed_income.fixed_income_accrual_factor("SELIC", 0, [], selic_daily=daily) == pytest.approx(1.0005 ** 10)
        with_rate = fixed_income.fixed_income_accrual_factor("SELIC", 0.01, [], selic_daily=daily)
        assert with_rate == pytest.approx(1.0005 ** 10 * 1.01 ** (10 / 252))

    def test_the_factor_until_a_day_uses_the_selic_series(self):
        fixed_income = module("services.fixed_income")
        selic = [(datetime(2026, 11, day), 0.0005) for day in range(2, 12)]
        metadata = {"rate_type": "POS", "indexer": "SELIC", "annual_rate": 0}
        factor = fixed_income.accrual_factor_until(metadata, datetime(2026, 11, 5), datetime(2026, 11, 9), {"selic": selic})
        assert factor == pytest.approx(1.0005 ** 5)
        # Sem a serie da Selic: o custo (None), nunca o CDI.
        assert fixed_income.accrual_factor_until(metadata, datetime(2026, 11, 5), datetime(2026, 11, 9), {"cdi": selic}) is None

    def test_a_selic_title_is_valid(self):
        fixed_income = module("services.fixed_income")
        fixed_income.validate_fixed_income_metadata("FIXED_INCOME", 1, module("services.reserve").RESERVE_TERMS)
        assert fixed_income.fixed_income_rate_terms({"rate_type": "POS", "indexer": "SELIC", "annual_rate": 0}) == ("SELIC", 0)

    def test_the_refresh_quotes_the_reserve_by_the_selic(self, app_module, user, monkeypatch):
        fixed_income = module("services.fixed_income")
        asked = []

        def fake_series(code, start, end=None):
            asked.append(code)
            return [(datetime(2026, 11, 20), 0.0005), (datetime(2026, 11, 23), 0.0005)]

        monkeypatch.setattr(fixed_income, "fetch_bcb_series", fake_series)
        inv = {"id": "lot", "asset_id": "asset", "asset_class": "FIXED_INCOME", "ticker_or_name": "TESOURO RESERVA",
               "quantity": 1, "average_price": 1000, "metadata": {**module("services.reserve").RESERVE_TERMS,
                                                                  "purchase_date": "2026-11-20"}}
        plan = fixed_income.start_fixed_income_refresh([inv])
        assert plan["cdi"] is None and plan["selic"] is not None
        recorded = []
        monkeypatch.setattr(fixed_income, "record_price_quote", lambda *args, **kwargs: recorded.append((args, kwargs)))
        result = fixed_income.finish_fixed_income_refresh(user["id"], plan)
        assert asked == [fixed_income.BCB_SERIES_SELIC]
        assert result["updated_assets"][0]["price"] == pytest.approx(1001.0, abs=0.01)


class TestCategory:
    def test_the_reserve_is_its_own_category(self):
        categories = module("services.asset_categories")
        terms = module("services.reserve").RESERVE_TERMS
        fields = categories.category_fields("FIXED_INCOME", "TESOURO RESERVA", terms)
        assert (fields["category"], fields["category_label"], fields["rate_kind"]) == ("RESERVA", "Reserva", "POS")
        # Pelo nome tambem (um lancado a mao), e nunca Tesouro Direto.
        assert categories.asset_category("FIXED_INCOME", "Tesouro Reserva") == "RESERVA"
        assert not module("services.treasury").is_treasury_title("FIXED_INCOME", "TESOURO RESERVA", terms)
        assert categories.asset_category("FIXED_INCOME", "Tesouro Selic 2029") == "TESOURO"


def apply_reserve(pluggy, user_id, amount=-1400, day="2026-11-20", description="TES RESERV COMP"):
    item_id, _p, made = connected(pluggy, connector_name="Banco do Brasil")
    auto_on(pluggy)
    tx = pluggy.fake.add_tx(made["bank"][0], bank_tx(amount, day, description, category_id="03010000"))
    pluggy.sync(item_id)
    return item_id, made, tx


class TestPluggy:
    @pytest.mark.parametrize("category_id", ["03010000", "03020000", None])
    def test_the_application_is_a_buy_of_the_reserve(self, pluggy, user, category_id):
        item_id, _p, made = connected(pluggy, connector_name="Banco do Brasil")
        auto_on(pluggy)
        bank = made["bank"][2]
        tx = pluggy.fake.add_tx(made["bank"][0], bank_tx(-1400, "2026-11-20", "TES RESERV COMP", category_id=category_id))
        pluggy.sync(item_id)

        [cash] = cash_rows(pluggy, bank)
        assert (cash["type"], cash["amount"], cash["account_id"], cash["category"]) == ("EXPENSE", 1400.0, bank, "Reserva")
        assert of_tx(user["id"], tx)["target_id"] == cash["id"]
        [buy] = reserve_movements(user["id"])
        assert (buy["quantity"], buy["unit_price"], buy["transaction_date"]) == (1.0, 1400.0, "2026-11-20")
        assert buy["metadata"]["reserve"] is True and buy["metadata"]["indexer"] == "SELIC"
        assert buy["metadata"]["reserve_cash_id"] == cash["id"]
        assert pluggy.pending() == []
        # Uma segunda puxada nao duplica nada.
        pluggy.sync(item_id)
        assert len(cash_rows(pluggy, bank)) == 1 and len(reserve_movements(user["id"])) == 1

    def test_it_is_in_the_portfolio_as_reserva(self, pluggy, user):
        apply_reserve(pluggy, user["id"])
        snapshot = module("services.portfolio").build_portfolio_snapshot(user["id"])
        [position] = snapshot["assets"]
        assert (position["category"], position["total_invested"]) == ("RESERVA", 1400.0)
        assert snapshot["reserve"]["total_invested"] == 1400.0
        portfolio = module("services.portfolio")
        assert portfolio.invested_assets(snapshot) == []
        assert portfolio.invested_net_balance(snapshot) == 0

    def test_the_month_shows_it_as_reserva_not_invested(self, pluggy, user, monkeypatch):
        apply_reserve(pluggy, user["id"])
        home = module("services.home")
        db = module("db")
        with db.get_db() as conn:
            listed = home.account_list(conn, user["id"])
            [november] = home.monthly_flow(conn, user["id"], listed, ["2026-11"])
        assert (november["invested"], november["reserved"], november["expense"]) == (0, 1400.0, 0)
        assert november["balance"] == -1400.0

    def test_the_redemption_takes_the_oldest_buys_first(self, pluggy, user):
        item_id, made, _tx = apply_reserve(pluggy, user["id"])
        pluggy.fake.add_tx(made["bank"][0], bank_tx(-600, "2026-11-25", "TES RESERV COMP", category_id="03010000"))
        pluggy.sync(item_id)
        pluggy.fake.add_tx(made["bank"][0], bank_tx(1500, "2026-11-28", "TES RESERV VEND", category_id="03010000"))
        pluggy.sync(item_id)

        [cash] = [row for row in cash_rows(pluggy, made["bank"][2]) if row["type"] == "INCOME"]
        assert cash["amount"] == 1500.0
        movements = reserve_movements(user["id"])
        buys = [row for row in movements if row["quantity"] > 0]
        redemptions = [row for row in movements if row["metadata"].get("is_redemption")]
        assert [row["unit_price"] for row in buys] == [1400.0, 600.0]
        # A de 20/11 sai inteira; da de 25/11, so os R$ 100 que faltam.
        assert {row["metadata"]["related_id"]: round(row["unit_price"], 2) for row in redemptions} == {
            buys[0]["id"]: 1400.0, buys[1]["id"]: 100.0,
        }
        home = module("services.home")
        db = module("db")
        with db.get_db() as conn:
            [november] = home.monthly_flow(conn, user["id"], home.account_list(conn, user["id"]), ["2026-11"])
        assert (november["reserved"], november["unreserved"], november["invested"], november["income"]) == (2000.0, 1500.0, 0, 0)

    def test_redeeming_more_than_the_value_closes_every_buy(self):
        parts = module("services.reserve").redemption_parts(
            [{"id": "a", "cost": 1000, "value": 1010}, {"id": "b", "cost": 500, "value": 502}], 1520,
        )
        assert [(part["lot_id"], part["cost"]) for part in parts] == [("a", 1000), ("b", 500)]
        assert sum(part["amount"] for part in parts) == 1520

    def test_before_the_reserve_nothing_changes(self, pluggy, user):
        item_id, _p, made = connected(pluggy, connector_name="BTG Pactual")
        auto_on(pluggy)
        pluggy.fake.add_tx(made["bank"][0], bank_tx(
            1114.17, "2026-10-21", "TES RESERV VEND", category_id="03010000", category="Automatic investment"))
        pluggy.sync(item_id)
        [row] = pluggy.transactions(made["bank"][2])
        assert (row["type"], row["source_type"]) == ("INCOME", "BROKER_STATEMENT")
        assert reserve_movements(user["id"]) == []

    def test_an_aporte_recorded_before_becomes_the_reserve(self, pluggy, user, monkeypatch):
        reserve = module("services.reserve")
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
        [cash] = cash_rows(pluggy, bank)
        assert cash["id"] == before["id"] and cash["category"] == "Reserva"
        assert len(reserve_movements(user["id"])) == 1

    def test_the_transfer_of_pr_112_becomes_the_reserve_and_the_account_leaves(self, pluggy, user, app_module):
        """O que o PR #112 gravou no servidor: a TRANSFER do banco para a conta
        "Tesouro Reserva" (is_reserve) criada sozinha."""
        item_id, made, tx = apply_reserve(pluggy, user["id"])
        bank = made["bank"][2]
        db = module("db")
        [cash] = cash_rows(pluggy, bank)
        account_id = str(uuid.uuid4())
        with db.get_db() as conn:
            conn.execute("DELETE FROM investment_transactions WHERE user_id = ?", (user["id"],))
            conn.execute(
                "INSERT INTO accounts (id, user_id, name, type, is_reserve) VALUES (?, ?, 'Tesouro Reserva', 'SAVINGS', 1)",
                (account_id, user["id"]),
            )
            conn.execute(
                """
                UPDATE transactions SET type = 'TRANSFER', transfer_account_id = ?, category = 'Transferencia',
                    metadata = NULL
                WHERE id = ?
                """,
                (account_id, cash["id"]),
            )
        pluggy.sync(item_id)

        [converted] = cash_rows(pluggy, bank)
        assert (converted["id"], converted["type"], converted["transfer_account_id"]) == (cash["id"], "EXPENSE", None)
        assert len(reserve_movements(user["id"])) == 1
        with db.get_db() as conn:
            account = conn.execute("SELECT is_reserve, archived_at FROM accounts WHERE id = ?", (account_id,)).fetchone()
        assert account["is_reserve"] == 0 and account["archived_at"]

    def test_a_covered_application_gets_its_cash_and_buy(self, pluggy, user, monkeypatch):
        reserve = module("services.reserve")
        item_id, _p, made = connected(pluggy, connector_name="Banco do Brasil")
        auto_on(pluggy)
        tx = pluggy.fake.add_tx(made["bank"][0], bank_tx(-1400, "2026-11-20", "TES RESERV COMP", category_id="03010000"))
        with monkeypatch.context() as patch:
            patch.setattr(reserve, "is_reserve_row", lambda row: False)
            pluggy.sync(item_id)
        assert of_tx(user["id"], tx)["role"] == "COVERED"
        assert pluggy.transactions(made["bank"][2]) == []

        pluggy.sync(item_id)
        [cash] = cash_rows(pluggy, made["bank"][2])
        assert (cash["type"], cash["amount"]) == ("EXPENSE", 1400.0)
        assert (of_tx(user["id"], tx)["role"], of_tx(user["id"], tx)["target_id"]) == ("MATCHED", cash["id"])
        assert len(reserve_movements(user["id"])) == 1

    def test_a_deleted_buy_is_not_recreated(self, pluggy, user):
        item_id, made, _tx = apply_reserve(pluggy, user["id"])
        [buy] = reserve_movements(user["id"])
        pluggy.call("delete", f"/api/investments/{buy['id']}")
        pluggy.sync(item_id)
        assert reserve_movements(user["id"]) == []


class TestGoalsAndAllocation:
    def test_the_reserve_is_out_of_goals_and_allocation(self, pluggy, user):
        apply_reserve(pluggy, user["id"])
        goal = pluggy.call("post", "/api/goals", json={
            "name": "Carteira", "kind": "PORTFOLIO", "target_amount": 10000,
        })
        assert goal["current"] == 0
        allocation = pluggy.call("get", "/api/allocation")
        assert allocation["total"] == 0


class TestPortfolioOperations:
    def test_the_tesouro_reserva_operation_never_enters_the_portfolio(self, app_module, user):
        investments = module("services.open_finance_investments")
        db = module("db")
        op = {"name": "Tesouro Reserva", "code": None, "pluggy_type": "FIXED_INCOME", "op_type": "BUY"}
        with db.get_db() as conn:
            assert investments.decide(conn, user["id"], op) == ("DISMISSED", investments.RESERVE_REASON, None)

