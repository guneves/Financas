"""Resgate de renda fixa no servidor (POST /api/investments/redemptions) e a
exclusao do Tesouro agrupado numa transacao so (DELETE /api/investments/by-assets).

Antes, a tela fazia a conta (`allocateTreasuryRedemption()` em
lib/treasury.js) e mandava um resgate por compra. Agora:

- a divisao PEPS e a de sempre, com os mesmos casos de treasury.test.js:
  a compra mais antiga primeiro, custo proporcional ao bruto tirado dela, a
  posicao inteira e nem um centavo a mais;
- a rota acha a posicao pela carteira e grava um resgate por compra, todos
  ou nenhum; um titulo so (CDB) tem custo = preco medio x valor / bruto;
- o teto e o valor do app mais o que o titulo pode ter rendido desde a ultima
  cotacao dele (2026-12-29);
- os resgates nunca baixam mais custo do que a compra tem;
- `cash_account_id` como no POST de operacoes;
- o resgate nunca e antes da compra (2026-12-29): gravado assim, ele nao
  baixava o titulo em Bens e Direitos;
- a exclusao de varios ativos desfaz tudo se um deles nao confere.
"""

import importlib
import random

import pytest

from test_treasury import D1, D2, TODAY, buy, portfolio, prices, tesouro, treasury_assets  # noqa: F401

LOTS = [
    {"id": "b", "purchase_date": "2026-07-11", "invested": 2200, "gross": 2400},
    {"id": "a", "purchase_date": "2025-09-14", "invested": 1000, "gross": 1200},
]


@pytest.fixture()
def treasury(app_module):
    return importlib.import_module("services.treasury")


class TestThePepsSplit:
    """Os casos de treasury.test.js, um a um."""

    def test_a_redemption_takes_the_oldest_buy_first_cost_in_proportion(self, treasury):
        assert treasury.allocate_treasury_redemption(LOTS, 600) == [{"lot_id": "a", "amount": 600, "cost": 500}]
        parts = treasury.allocate_treasury_redemption(LOTS, 1800)
        assert [(part["lot_id"], part["amount"]) for part in parts] == [("a", 1200), ("b", 600)]
        assert parts[0]["cost"] == 1000
        assert parts[1]["cost"] == 550

    def test_the_whole_position_and_not_a_cent_more(self, treasury):
        ValidationError = importlib.import_module("validators").ValidationError
        assert [part["amount"] for part in treasury.allocate_treasury_redemption(LOTS, 3600)] == [1200, 2400]
        with pytest.raises(ValidationError, match="saldo bruto"):
            treasury.allocate_treasury_redemption(LOTS, 3600.01)
        with pytest.raises(ValidationError, match="valor"):
            treasury.allocate_treasury_redemption(LOTS, 0)

    def test_a_single_title_costs_average_price_times_the_share_redeemed(self, treasury):
        position = {"id": "cdb", "average_price": 1000, "current_value": 1250}
        assert treasury.redemption_parts(position, 500) == [{"lot_id": "cdb", "amount": 500, "cost": 400}]


def redeem(client, auth, **payload):
    return client.post("/api/investments/redemptions", headers=auth, json=payload)


def movements(client, auth):
    return client.get("/api/investments", headers=auth).get_json()


class TestTheRedemptionRoute:
    def test_a_grouped_title_is_redeemed_oldest_buy_first(self, client, auth, prices):
        first = buy(client, auth, "Tesouro IPCA+ 2045", 1000.00, D1, rate=0.065)
        second = buy(client, auth, "Tesouro IPCA+ 2045", 2200.00, D2, rate=0.060)
        [position] = treasury_assets(portfolio(client, auth))

        response = redeem(client, auth, position_id=position["id"], amount=1800, date=TODAY.isoformat(),
                          cash_account_id=None)
        assert response.status_code == 201, response.get_json()
        parts = response.get_json()
        assert [part["metadata"]["related_id"] for part in parts] == [first, second]
        assert [part["average_price"] for part in parts] == pytest.approx([1000.00, 550.00])
        assert [part["current_price"] for part in parts] == pytest.approx([1200.00, 600.00])
        assert all(part["quantity"] == -1 and part["metadata"]["is_redemption"] for part in parts)
        assert all(part["metadata"]["redemption_date"] == TODAY.isoformat() for part in parts)

        [after] = treasury_assets(portfolio(client, auth))
        assert after["total_invested"] == pytest.approx(3200.00 - 1550.00)
        assert [lot["id"] for lot in after["lots"]] == [second]

    def test_more_than_the_gross_writes_nothing(self, client, auth, prices):
        buy(client, auth, "Tesouro IPCA+ 2045", 1000.00, D1, rate=0.065)
        buy(client, auth, "Tesouro IPCA+ 2045", 2200.00, D2, rate=0.060)
        [position] = treasury_assets(portfolio(client, auth))
        before = len(movements(client, auth))

        response = redeem(client, auth, position_id=position["id"], amount=3600.01, date=TODAY.isoformat())
        assert response.status_code == 400
        assert "saldo bruto" in response.get_json()["error"]
        assert len(movements(client, auth)) == before

    @pytest.mark.parametrize("seed", range(6))
    def test_the_value_on_screen_redeems_the_whole_title(self, client, auth, prices, seed):
        # A tela soma as compras sem arredondar; no centavo de cada uma a soma
        # era outra: recusava o valor mostrado, ou deixava um centavo aberto.
        rnd = random.Random(seed)
        bought = [round(rnd.uniform(500, 3000), 2) for _ in range(5)]
        for index, paid in enumerate(bought):
            buy(client, auth, "Tesouro IPCA+ 2045", paid, D1 if index % 2 else D2, rate=0.065)
        [position] = treasury_assets(portfolio(client, auth))
        response = redeem(client, auth, position_id=position["id"], amount=position["current_value"],
                          date=TODAY.isoformat(), cash_account_id=None)
        assert response.status_code == 201, response.get_json()
        parts = response.get_json()
        assert sum(part["current_price"] for part in parts) == pytest.approx(position["current_value"], abs=0.001)
        assert sum(part["average_price"] for part in parts) == pytest.approx(sum(bought), abs=0.001)
        assert treasury_assets(portfolio(client, auth)) == []

    def test_a_single_cdb_keeps_the_proportional_cost(self, client, auth, prices):
        response = client.post("/api/investments", headers=auth, json=[{
            "asset_class": "FIXED_INCOME", "ticker_or_name": "CDB BANCO X 2045", "quantity": 1,
            "average_price": 1000.0, "current_price": 1000.0,
            "metadata": {"fixed_income_type": "CDB", "rate_type": "PRE", "annual_rate": 12,
                         "purchase_date": D1.isoformat(), "cash_account_id": None},
        }])
        assert response.status_code == 201
        [position] = [asset for asset in portfolio(client, auth)["assets"] if asset["class"] == "FIXED_INCOME"]
        amount = 300.0
        expected_cost = position["average_price"] * (amount / position["current_value"])

        response = redeem(client, auth, position_id=position["id"], amount=amount, date=TODAY.isoformat(),
                          cash_account_id=None)
        assert response.status_code == 201, response.get_json()
        [part] = response.get_json()
        assert part["metadata"]["related_id"] == position["id"]
        assert part["average_price"] == pytest.approx(expected_cost)
        assert part["current_price"] == pytest.approx(amount)

    def test_without_the_key_the_cash_lands_in_the_corretora(self, client, auth, prices):
        corretora = client.post("/api/accounts", headers=auth, json={"name": "Corretora", "type": "BROKERAGE"}).get_json()
        buy(client, auth, "Tesouro IPCA+ 2045", 1000.00, D1, rate=0.065)
        [position] = treasury_assets(portfolio(client, auth))
        response = redeem(client, auth, position_id=position["id"], amount=600, date=TODAY.isoformat())
        assert response.status_code == 201, response.get_json()
        [part] = response.get_json()
        assert part["metadata"]["cash_account_id"] == corretora["id"]

    @pytest.mark.parametrize("payload, status", [
        ({"position_id": "nao-existe", "amount": 10, "date": TODAY.isoformat()}, 404),
        ({"amount": 10, "date": TODAY.isoformat()}, 400),
        ({"position_id": "x", "amount": 0, "date": TODAY.isoformat()}, 400),
        ({"position_id": "x", "amount": 10}, 400),
    ])
    def test_refusals(self, client, auth, prices, payload, status):
        assert redeem(client, auth, **payload).status_code == status

    def test_another_users_position_is_not_found(self, client, auth, other_user, prices):
        buy(client, auth, "Tesouro IPCA+ 2045", 1000.00, D1, rate=0.065)
        [position] = treasury_assets(portfolio(client, auth))
        response = redeem(client, other_user["headers"], position_id=position["id"], amount=100,
                          date=TODAY.isoformat())
        assert response.status_code == 404


def cdb(client, auth, *, paid=1000.0, value=1100.0, bought="2026-03-10"):
    """Um CDB com o valor de hoje digitado; devolve a posicao dele."""
    response = client.post("/api/investments", headers=auth, json=[{
        "asset_class": "FIXED_INCOME", "ticker_or_name": "CDB BANCO X", "quantity": 1,
        "average_price": paid, "current_price": value,
        "metadata": {"fixed_income_type": "CDB", "rate_type": "PRE", "annual_rate": 12,
                     "purchase_date": bought, "cash_account_id": None},
    }])
    assert response.status_code == 201, response.get_json()
    [position] = open_titles(client, auth)
    return position


def open_titles(client, auth):
    return [asset for asset in portfolio(client, auth)["assets"] if asset["class"] == "FIXED_INCOME"]


def edit(client, auth, movement, **metadata):
    return client.patch(f"/api/investments/{movement['id']}", headers=auth,
                        json={"metadata": {**movement["metadata"], **metadata}})


class TestNoMoreThanTheTitleIsWorth:
    """O resgate de um titulo fora do Tesouro nao tinha teto (2026-12-29): R$ 50
    mil de um CDB de R$ 1.100 tirava R$ 45 mil de custo de uma compra de R$ 1 mil."""

    def test_far_above_is_refused_and_writes_nothing(self, client, auth, prices):
        position = cdb(client, auth)
        response = redeem(client, auth, position_id=position["id"], amount=50000, date="2026-06-01", cash_account_id=None)
        assert response.status_code == 400
        assert "saldo bruto" in response.get_json()["error"]
        assert len(movements(client, auth)) == 1

    @pytest.mark.parametrize("value, amount", [(1100.0, 1100.0), (1100.0, 1100.07), (1100.0, 1122.0), (20.0, 21.0)])
    def test_the_bank_paid_a_little_more_and_the_title_closes(self, client, auth, prices, value, amount):
        position = cdb(client, auth, paid=value - 10, value=value)
        response = redeem(client, auth, position_id=position["id"], amount=amount, date="2026-06-01", cash_account_id=None)
        assert response.status_code == 201, response.get_json()
        [part] = response.get_json()
        # O custo e o da compra, e nem um centavo a mais: o resto e rendimento.
        assert part["average_price"] == pytest.approx(value - 10)
        assert part["current_price"] == pytest.approx(amount)
        [result] = client.get("/api/investment-realized-results", headers=auth).get_json()
        assert result["realized_profit"] == pytest.approx(amount - (value - 10))
        assert open_titles(client, auth) == []

    @pytest.mark.parametrize("value, amount", [(1100.0, 1122.01), (20.0, 21.01)])
    def test_the_limit_of_the_allowance(self, client, auth, prices, value, amount):
        # No dia da cotacao: sem tempo para o titulo ter rendido mais que ela.
        position = cdb(client, auth, paid=value - 10, value=value)
        response = redeem(client, auth, position_id=position["id"], amount=amount, date="2026-03-10", cash_account_id=None)
        assert response.status_code == 400

    @pytest.mark.parametrize("amount, status", [
        (1050.0, 201), (1150.0, 201), (1300.0, 201), (1500.0, 400), (50000.0, 400),
    ])
    def test_a_title_stuck_at_its_cost_can_still_be_redeemed(self, client, auth, prices, amount, status):
        """Sem taxa cadastrada (ou com o BCB fora) o valor para no da compra: o
        banco paga 15% a mais em nove meses, e "Lançar o resgate?" era recusado sem saida."""
        response = client.post("/api/investments", headers=auth, json=[{
            "asset_class": "FIXED_INCOME", "ticker_or_name": "CDB SEM TAXA", "quantity": 1,
            "average_price": 1000.0, "current_price": 1000.0,
            "metadata": {"purchase_date": "2025-09-10", "cash_account_id": None},
        }])
        assert response.status_code == 201
        [position] = open_titles(client, auth)
        response = redeem(client, auth, position_id=position["id"], amount=amount, date="2026-06-10", cash_account_id=None)
        assert response.status_code == status, response.get_json()
        if status == 400:
            assert len(movements(client, auth)) == 1
            return
        [part] = response.get_json()
        assert part["average_price"] == pytest.approx(1000)
        [result] = client.get("/api/investment-realized-results", headers=auth).get_json()
        assert result["realized_profit"] == pytest.approx(amount - 1000)
        assert open_titles(client, auth) == []

    def test_a_date_far_ahead_does_not_raise_the_limit(self, client, auth, prices):
        position = cdb(client, auth)
        response = redeem(client, auth, position_id=position["id"], amount=50000, date="2095-06-01", cash_account_id=None)
        assert response.status_code == 400

    def test_after_a_partial_redemption_the_limit_is_what_is_left(self, client, auth, prices):
        position = cdb(client, auth)
        assert redeem(client, auth, position_id=position["id"], amount=550, date="2026-06-01",
                      cash_account_id=None).status_code == 201
        assert redeem(client, auth, position_id=position["id"], amount=1100, date="2026-06-02",
                      cash_account_id=None).status_code == 400
        assert redeem(client, auth, position_id=position["id"], amount=550.03, date="2026-06-02",
                      cash_account_id=None).status_code == 201
        assert open_titles(client, auth) == []


def set_cost(client, auth, movement, cost):
    return client.patch(f"/api/investments/{movement['id']}", headers=auth, json={"average_price": cost})


class TestNeverMoreCostThanThePurchase:
    """A "Base de custo resgatada" da edição não tinha limite (2026-12-29)."""

    def test_an_edit_stops_at_what_is_left_of_the_purchase(self, client, auth, prices):
        position = cdb(client, auth)
        [first] = redeem(client, auth, position_id=position["id"], amount=330, date="2026-05-20",
                         cash_account_id=None).get_json()
        [second] = redeem(client, auth, position_id=position["id"], amount=330, date="2026-05-20",
                          cash_account_id=None).get_json()
        assert set_cost(client, auth, second, 45000).status_code == 409
        assert set_cost(client, auth, second, 700.02).status_code == 409
        assert open_titles(client, auth)[0]["total_invested"] == 400
        # Levar o custo que resta e o jeito de fechar um titulo ja todo resgatado.
        assert set_cost(client, auth, second, 700).status_code == 200
        assert open_titles(client, auth) == []
        assert set_cost(client, auth, first, 299).status_code == 200

    def test_an_old_record_like_that_is_still_editable(self, client, auth, prices, db_module):
        position = cdb(client, auth)
        [redemption] = redeem(client, auth, position_id=position["id"], amount=550, date="2026-05-20",
                              cash_account_id=None).get_json()
        with db_module.get_db() as conn:
            conn.execute("UPDATE investment_transactions SET unit_price = 45000 WHERE id = ?", (redemption["id"],))
        assert edit(client, auth, redemption, other_costs=1).status_code == 200
        assert set_cost(client, auth, redemption, 40000).status_code == 200
        assert set_cost(client, auth, redemption, 500).status_code == 200

    @pytest.mark.parametrize("seed", range(10))
    def test_the_cost_taken_and_the_cost_left_are_the_purchase(self, client, auth, prices, seed):
        rnd = random.Random(seed)
        paid = round(rnd.uniform(100, 9000), 2)
        position = cdb(client, auth, paid=paid, value=round(paid * rnd.uniform(0.95, 1.4), 2))
        while True:
            open_ = open_titles(client, auth)
            taken = sum(row["average_price"] for row in movements(client, auth) if row["quantity"] < 0)
            left = open_[0]["total_invested"] if open_ else 0
            assert taken + left == pytest.approx(paid, abs=0.011)
            if not open_:
                break
            value = open_[0]["current_value"]
            total = value < 50 or rnd.random() < 0.25
            amount = value if total else round(rnd.uniform(0.01, value), 2)
            payload = {"position_id": position["id"], "amount": amount, "date": "2026-06-01", "cash_account_id": None}
            [part] = redeem(client, auth, **payload).get_json()
            if rnd.random() < 0.4:
                # Excluir e refazer da o mesmo resgate.
                assert client.delete(f"/api/investments/{part['id']}", headers=auth).status_code == 200
                assert open_titles(client, auth) == open_
                [again] = redeem(client, auth, **payload).get_json()
                assert again["average_price"] == part["average_price"]


class TestNeverBeforeThePurchase:
    def test_the_redemption_is_refused_and_writes_nothing(self, client, auth, prices):
        position = cdb(client, auth)
        response = redeem(client, auth, position_id=position["id"], amount=550, date="2026-03-09", cash_account_id=None)
        assert response.status_code == 400
        assert "10/03/2026" in response.get_json()["error"]
        assert len(movements(client, auth)) == 1

    def test_on_the_day_of_the_purchase_it_passes_and_leaves_bens_e_direitos(self, client, auth, prices):
        position = cdb(client, auth)
        response = redeem(client, auth, position_id=position["id"], amount=550, date="2026-03-10", cash_account_id=None)
        assert response.status_code == 201, response.get_json()
        [item] = client.get("/api/tax-report?year=2026", headers=auth).get_json()["bens_e_direitos"]
        assert item["cost"] == pytest.approx(500)

    def test_no_edit_puts_one_before_the_other(self, client, auth, prices):
        position = cdb(client, auth)
        [redemption] = redeem(client, auth, position_id=position["id"], amount=550, date="2026-05-20",
                              cash_account_id=None).get_json()
        [purchase] = [row for row in movements(client, auth) if row["quantity"] > 0]
        assert edit(client, auth, redemption, redemption_date="2026-03-09").status_code == 409
        response = edit(client, auth, purchase, purchase_date="2026-05-21")
        assert response.status_code == 409
        assert "20/05/2026" in response.get_json()["error"]
        assert edit(client, auth, purchase, purchase_date="2026-05-20").status_code == 200
        assert edit(client, auth, redemption, redemption_date="2026-05-25").status_code == 200

    def test_an_old_record_like_that_is_still_editable(self, client, auth, prices, db_module):
        position = cdb(client, auth)
        [redemption] = redeem(client, auth, position_id=position["id"], amount=550, date="2026-05-20",
                              cash_account_id=None).get_json()
        with db_module.get_db() as conn:
            conn.execute(
                "UPDATE investment_transactions SET transaction_date = '2026-01-05',"
                " metadata = json_set(metadata, '$.redemption_date', '2026-01-05') WHERE id = ?", (redemption["id"],),
            )
        old = {**redemption, "metadata": {**redemption["metadata"], "redemption_date": "2026-01-05"}}
        assert edit(client, auth, old, other_costs=1).status_code == 200
        assert edit(client, auth, old, redemption_date="2026-05-20").status_code == 200


def delete_assets(client, auth, **payload):
    return client.delete("/api/investments/by-assets", headers=auth, json=payload)


class TestTheGroupedDelete:
    def two_assets(self, client, auth):
        buy(client, auth, "Tesouro IPCA+ 2045", 1000.00, D1, rate=0.065)
        buy(client, auth, "TESOURO IPCA+ 2045 (NTNB PRINC)", 2200.00, D2, rate=0.060)
        [position] = treasury_assets(portfolio(client, auth))
        assert len(position["asset_ids"]) == 2
        return position

    def test_every_asset_of_the_title_goes_at_once(self, client, auth, prices):
        position = self.two_assets(client, auth)
        response = delete_assets(client, auth, asset_ids=position["asset_ids"], asset_class="FIXED_INCOME")
        assert response.status_code == 200, response.get_json()
        assert response.get_json()["deleted"] == 2
        assert treasury_assets(portfolio(client, auth)) == []
        assert movements(client, auth) == []

    @pytest.mark.parametrize("bad, status", [("nao-existe", 404), (None, 409)])
    def test_one_refusal_keeps_them_all(self, client, auth, prices, bad, status):
        position = self.two_assets(client, auth)
        if bad is None:
            # Outro ativo do dono, de outra classe: a guarda recusa.
            other = client.post("/api/investments", headers=auth, json=[{
                "asset_class": "OTHER", "ticker_or_name": "OBRA DE ARTE", "quantity": 1,
                "average_price": 10, "current_price": 10,
                "metadata": {"purchase_date": D1.isoformat(), "cash_account_id": None},
            }])
            assert other.status_code == 201, other.get_json()
            bad = other.get_json()[0]["asset_id"]
        response = delete_assets(client, auth, asset_ids=[*position["asset_ids"], bad], asset_class="FIXED_INCOME")
        assert response.status_code == status
        assert len(treasury_assets(portfolio(client, auth))[0]["lots"]) == 2

    def test_another_users_assets_are_not_found(self, client, auth, other_user, prices):
        position = self.two_assets(client, auth)
        response = delete_assets(client, other_user["headers"], asset_ids=position["asset_ids"],
                                 asset_class="FIXED_INCOME")
        assert response.status_code == 404
        assert len(treasury_assets(portfolio(client, auth))) == 1

    @pytest.mark.parametrize("payload", [{"asset_class": "FIXED_INCOME"}, {"asset_ids": [], "asset_class": "FIXED_INCOME"},
                                         {"asset_ids": ["x"]}])
    def test_refused_without_ids_or_class(self, client, auth, payload):
        assert delete_assets(client, auth, **payload).status_code == 400
