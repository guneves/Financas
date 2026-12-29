"""Eventos corporativos: desdobramento, grupamento e bonificacao (Fase 6, 017).

O que estes testes fixam:

- desdobramento e grupamento reescalam quantidade e preco das operacoes
  anteriores a data ex, sem mudar o total nem o caixa ligado;
- depois do desdobramento as cotas novas podem ser vendidas, e o FIFO usa o
  custo por cota ajustado;
- bonificacao cria as cotas novas com o custo atribuido e sem caixa;
- as guardas: nada lancado antes do ultimo evento, a operacao da bonificacao
  nao se edita nem se exclui sozinha, eventos em ordem de data, e so o ultimo
  evento, sem operacao depois dele, pode ser desfeito;
- desfazer volta exatamente ao que era;
- renda fixa nao tem evento, e nada de outro usuario e visto ou alterado.
"""

import importlib
import random
from datetime import timedelta

import pytest


@pytest.fixture(autouse=True)
def no_market(app_module, monkeypatch):
    """Registrar um evento busca a cotacao nova no mercado; aqui, sem rede."""
    monkeypatch.setattr(
        importlib.import_module("routes.investments"), "refresh_market_prices",
        lambda *args, **kwargs: {"updated_count": 0},
    )


def default_account_id(client, auth):
    return next(
        item["id"] for item in client.get("/api/accounts", headers=auth).get_json() if item["is_default"]
    )


def post_movement(client, auth, *, quantity, price, date, ticker="PETR4", sale=False, account_id=None):
    metadata = {"sale_date": date, "sale_price": price} if sale else {"purchase_date": date}
    if account_id:
        # So a operacao que pede o extrato tem lancamento ligado.
        metadata["cash_account_id"] = account_id
    return client.post(
        "/api/investments",
        headers=auth,
        json={
            "asset_class": "STOCKS",
            "ticker_or_name": ticker,
            "quantity": -quantity if sale else quantity,
            "average_price": price,
            "current_price": price,
            "metadata": metadata,
        },
    )


def buy(client, auth, **kwargs):
    response = post_movement(client, auth, **kwargs)
    assert response.status_code in (200, 201), response.get_data(as_text=True)
    body = response.get_json()
    return body[0] if isinstance(body, list) else body


def create_action(client, auth, asset_id, **fields):
    payload = {"asset_id": asset_id, "action_type": "SPLIT", "ex_date": "2026-02-01", "ratio_from": 1, "ratio_to": 2}
    payload.update(fields)
    return client.post("/api/corporate-actions", headers=auth, json=payload)


def movements(client, auth):
    return client.get("/api/investments", headers=auth).get_json()


def position(client, auth, ticker="PETR4"):
    portfolio = client.get("/api/investments/portfolio?refresh_prices=false", headers=auth).get_json()
    return next(asset for asset in portfolio["assets"] if asset.get("ticker") == ticker)


def cash_entries(client, auth):
    return [
        item for item in client.get("/api/transactions", headers=auth).get_json()
        if item.get("source_type") == "INVESTMENT_TRANSACTION"
    ]


class TestSplit:
    def test_a_split_doubles_quantity_and_halves_the_price(self, client, auth):
        account_id = default_account_id(client, auth)
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10", account_id=account_id)
        response = create_action(client, auth, purchase["asset_id"])
        assert response.status_code == 201, response.get_data(as_text=True)
        assert response.get_json()["price_refreshed"] is False

        row = next(item for item in movements(client, auth) if item["id"] == purchase["id"])
        assert row["quantity"] == pytest.approx(200)
        assert row["average_price"] == pytest.approx(5.0)
        assert row["metadata"]["corporate_adjustments"][0]["quantity_before"] == 100
        # O caixa da compra nao muda: continua 1.000, na mesma conta.
        assert row["metadata"]["cash_account_id"] == account_id
        assert [entry["amount"] for entry in cash_entries(client, auth)] == [pytest.approx(1000.0)]
        assert position(client, auth)["quantity"] == pytest.approx(200)

    def test_the_new_shares_can_be_sold_with_the_adjusted_cost(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        create_action(client, auth, purchase["asset_id"])
        response = post_movement(client, auth, quantity=200, price=6.0, date="2026-03-01", sale=True)
        assert response.status_code in (200, 201), response.get_data(as_text=True)

        sale = next(item for item in movements(client, auth) if item["quantity"] < 0)
        assert sale["realized_cost_basis"] == pytest.approx(1000.0)
        assert sale["realized_profit"] == pytest.approx(200.0)

    def test_a_reverse_split_groups_shares(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=1.0, date="2026-01-10")
        response = create_action(client, auth, purchase["asset_id"], action_type="REVERSE_SPLIT", ratio_from=10, ratio_to=1)
        assert response.status_code == 201, response.get_data(as_text=True)
        assert position(client, auth)["quantity"] == pytest.approx(10)
        assert position(client, auth)["average_price"] == pytest.approx(10.0)

    def test_three_buys_grouped_three_to_one_are_whole_shares(self, client, auth):
        # 10 / 3 com 6 casas, tres vezes, dava 9,999999: a venda das 10 era recusada.
        for day in ("05", "06", "07"):
            purchase = buy(client, auth, quantity=10, price=3.0, date=f"2026-01-{day}")
        create_action(client, auth, purchase["asset_id"], action_type="REVERSE_SPLIT", ratio_from=3, ratio_to=1)
        assert position(client, auth)["quantity"] == 10
        sale = post_movement(client, auth, quantity=10, price=9.0, date="2026-03-01", sale=True)
        assert sale.status_code == 201, sale.get_data(as_text=True)

    def test_a_position_sold_out_before_the_event_does_not_block_new_buys(self, client, auth):
        # As compras somavam 0,999999 e a venda 1: "venda sem lastro" em toda operacao nova.
        for day in ("05", "06", "07"):
            purchase = buy(client, auth, quantity=1, price=3.0, date=f"2026-01-{day}")
        post_movement(client, auth, quantity=3, price=3.0, date="2026-01-08", sale=True)
        buy(client, auth, quantity=30, price=3.0, date="2026-01-09")
        create_action(client, auth, purchase["asset_id"], action_type="REVERSE_SPLIT", ratio_from=3, ratio_to=1)
        buy(client, auth, quantity=5, price=9.0, date="2026-03-01")
        assert position(client, auth)["quantity"] == 15

    @pytest.mark.parametrize("seed", range(8))
    def test_any_history_keeps_its_total_and_comes_back_exactly(self, client, auth, seed):
        rnd = random.Random(seed)
        held = 0
        for day in range(1, 13):
            sale = held > 0 and rnd.random() < 0.4
            quantity = rnd.randint(1, held) if sale else rnd.randint(1, 50)
            response = post_movement(
                client, auth, quantity=quantity, price=round(rnd.uniform(2, 60), 2), date=f"2026-01-{day:02d}", sale=sale,
            )
            assert response.status_code == 201, response.get_data(as_text=True)
            held += -quantity if sale else quantity
        held += buy(client, auth, quantity=7, price=9.0, date="2026-01-20")["quantity"]
        before = movements(client, auth)
        group, ratio = rnd.random() < 0.6, rnd.choice((3, 6, 7, 12, 15, 30))
        action = create_action(
            client, auth, before[0]["asset_id"], action_type="REVERSE_SPLIT" if group else "SPLIT",
            ratio_from=ratio if group else 1, ratio_to=1 if group else ratio,
        ).get_json()
        assert position(client, auth)["quantity"] == pytest.approx(held / ratio if group else held * ratio, abs=6e-7)
        later = buy(client, auth, quantity=5, price=9.0, date="2026-03-01")
        assert client.delete(f"/api/investments/{later['id']}", headers=auth).status_code == 200
        assert client.delete(f"/api/corporate-actions/{action['id']}", headers=auth).status_code == 200
        fields = ("id", "quantity", "average_price", "metadata", "realized_profit")
        assert [[row[key] for key in fields] for row in movements(client, auth)] == [[row[key] for key in fields] for row in before]

    def test_the_ratio_must_match_the_type(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        assert create_action(client, auth, purchase["asset_id"], ratio_from=2, ratio_to=1).status_code == 400
        assert create_action(
            client, auth, purchase["asset_id"], action_type="REVERSE_SPLIT", ratio_from=1, ratio_to=2,
        ).status_code == 400


def record_dividend(client, auth, asset_id, **fields):
    response = client.post("/api/investment-proceeds", headers=auth, json={
        "asset_id": asset_id, "proceeds_type": "DIVIDEND", "record_date": "2026-01-20",
        "payment_date": "2026-01-30", "amount_per_unit": 0.5, **fields,
    })
    assert response.status_code == 201, response.get_data(as_text=True)


def dividend(client, auth):
    [item] = client.get("/api/investment-proceeds", headers=auth).get_json()
    return tuple(item[key] for key in (
        "eligible_quantity", "amount_per_unit", "gross_amount", "cost_basis_at_record_date", "yield_on_cost_percent",
    ))


class TestProceedsBeforeTheEvent:
    @pytest.mark.parametrize("fields, quantity, unit", [
        ({"action_type": "SPLIT", "ratio_from": 1, "ratio_to": 2}, 200, 0.25),
        ({"action_type": "REVERSE_SPLIT", "ratio_from": 10, "ratio_to": 1}, 10, 5.0),
    ])
    def test_the_yield_on_cost_does_not_change_with_the_event(self, client, auth, fields, quantity, unit):
        """Num 1:2 as cotas do provento ficavam na base antiga: o custo caia pela metade e o YOC dobrava."""
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        record_dividend(client, auth, purchase["asset_id"])
        before = dividend(client, auth)
        assert before == (100, 0.5, 50, 1000, 5)
        action = create_action(client, auth, purchase["asset_id"], **fields).get_json()
        assert dividend(client, auth) == (quantity, unit, 50, 1000, 5)
        assert client.delete(f"/api/corporate-actions/{action['id']}", headers=auth).status_code == 200
        assert dividend(client, auth) == before

    def test_a_proceed_from_the_event_on_is_left_alone(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        record_dividend(client, auth, purchase["asset_id"], record_date="2026-02-01", payment_date="2026-02-20", eligible_quantity=200)
        create_action(client, auth, purchase["asset_id"])
        assert dividend(client, auth) == (200, 0.5, 100, 1000, 10)


class TestBonus:
    def test_bonus_adds_shares_at_the_attributed_cost_without_cash(self, client, auth):
        # A compra vai ao extrato; a bonificacao nao tem caixa nenhum.
        purchase = buy(
            client, auth, quantity=100, price=10.0, date="2026-01-10",
            account_id=default_account_id(client, auth),
        )
        response = create_action(
            client, auth, purchase["asset_id"], action_type="BONUS", ratio_from=10, ratio_to=1, bonus_unit_cost=2,
        )
        assert response.status_code == 201, response.get_data(as_text=True)

        held = position(client, auth)
        assert held["quantity"] == pytest.approx(110)
        # (1.000 + 10 x 2) / 110, em centavos.
        assert held["average_price"] == pytest.approx(9.27)
        assert len(cash_entries(client, auth)) == 1

    def test_the_bonus_movement_is_locked(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        action = create_action(client, auth, purchase["asset_id"], action_type="BONUS", ratio_from=10, ratio_to=1).get_json()
        bonus_id = action["bonus_transaction_id"]
        assert client.delete(f"/api/investments/{bonus_id}", headers=auth).status_code == 409
        assert client.patch(f"/api/investments/{bonus_id}", headers=auth, json={"quantity": 50}).status_code == 409

    def test_the_bonus_follows_a_correction_of_the_purchase_it_came_from(self, client, auth):
        """Corrigir ou excluir a compra deixava as cotas gratis da posicao antiga."""
        first = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        second = buy(client, auth, quantity=100, price=12.0, date="2026-01-11")
        create_action(client, auth, first["asset_id"], action_type="BONUS", ratio_from=10, ratio_to=1, bonus_unit_cost=2)
        # Uma operacao depois da data ex impede desfazer o evento: corrigir e o caminho.
        buy(client, auth, quantity=5, price=10.0, date="2026-03-10")
        assert client.patch(f"/api/investments/{first['id']}", headers=auth, json={"quantity": 200}).status_code == 200
        assert position(client, auth)["quantity"] == pytest.approx(335)
        assert client.delete(f"/api/investments/{first['id']}", headers=auth).status_code == 200
        held = position(client, auth)
        assert held["quantity"] == pytest.approx(115)
        assert held["total_invested"] == pytest.approx(1200 + 20 + 50)

    def test_the_purchase_behind_the_whole_bonus_is_not_deleted(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        create_action(client, auth, purchase["asset_id"], action_type="BONUS", ratio_from=10, ratio_to=1)
        response = client.delete(f"/api/investments/{purchase['id']}", headers=auth)
        assert response.status_code == 409 and "bonificacao" in response.get_json()["error"]
        assert position(client, auth)["quantity"] == pytest.approx(110)

    def test_a_correction_that_leaves_the_sale_uncovered_changes_nothing(self, client, auth):
        purchase = buy(client, auth, quantity=200, price=10.0, date="2026-01-10")
        create_action(client, auth, purchase["asset_id"], action_type="BONUS", ratio_from=10, ratio_to=1)
        assert post_movement(client, auth, quantity=110, price=9.0, date="2026-03-10", sale=True).status_code == 201
        # 95 + 9,5 de bonificacao nao cobrem a venda de 110 (95 + 20 cobriam).
        response = client.patch(f"/api/investments/{purchase['id']}", headers=auth, json={"quantity": 95})
        assert response.status_code == 409
        assert position(client, auth)["quantity"] == pytest.approx(110)


class TestGuards:
    def test_a_reverse_split_that_the_later_sales_do_not_fit_is_refused(self, client, auth):
        """100 cotas viram 10, e a venda de 50 depois da data ex sumia com o ativo e o custo dele."""
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        assert post_movement(client, auth, quantity=50, price=12.0, date="2026-03-10", sale=True).status_code == 201
        response = create_action(
            client, auth, purchase["asset_id"], action_type="REVERSE_SPLIT", ratio_from=10, ratio_to=1,
        )
        assert response.status_code == 400 and "2026-03-10" in response.get_json()["error"]
        assert position(client, auth)["quantity"] == pytest.approx(50)
        assert client.get("/api/corporate-actions", headers=auth).get_json() == []

    def test_nothing_can_be_entered_before_the_event(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        create_action(client, auth, purchase["asset_id"])
        response = post_movement(client, auth, quantity=10, price=10.0, date="2026-01-20")
        assert response.status_code == 400
        assert "desdobramento" in response.get_json()["error"]
        assert post_movement(client, auth, quantity=10, price=5.0, date="2026-02-10").status_code in (200, 201)

    def test_editing_a_movement_across_the_event_is_refused(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        create_action(client, auth, purchase["asset_id"])
        response = client.patch(
            f"/api/investments/{purchase['id']}", headers=auth,
            json={"metadata": {"purchase_date": "2026-02-15"}},
        )
        assert response.status_code == 409
        # Mudar o preco sem mudar de lado da data ex vale, e o ajuste fica.
        edited = client.patch(
            f"/api/investments/{purchase['id']}", headers=auth,
            json={"average_price": 5.5, "metadata": {"purchase_date": "2026-01-12"}},
        )
        assert edited.status_code == 200, edited.get_data(as_text=True)
        assert edited.get_json()["metadata"]["corporate_adjustments"]

    def test_events_are_recorded_in_date_order(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        assert create_action(client, auth, purchase["asset_id"], ex_date="2026-03-01").status_code == 201
        assert create_action(client, auth, purchase["asset_id"], ex_date="2026-02-01").status_code == 400

    def test_an_event_before_its_ex_date_is_refused(self, client, auth):
        """O ajuste e na hora: antes da data ex a carteira valeria o dobro."""
        local_today = importlib.import_module("dates").local_today
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        tomorrow = (local_today() + timedelta(days=1)).isoformat()
        response = create_action(client, auth, purchase["asset_id"], ex_date=tomorrow)
        assert response.status_code == 400
        assert position(client, auth)["quantity"] == pytest.approx(100)
        assert create_action(
            client, auth, purchase["asset_id"], ex_date=local_today().isoformat(),
        ).status_code == 201

    def test_an_event_needs_a_position(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-05-10")
        assert create_action(client, auth, purchase["asset_id"], ex_date="2026-02-01").status_code == 400

    def test_fixed_income_has_no_corporate_actions(self, client, auth):
        response = client.post(
            "/api/investments", headers=auth,
            json=[{
                "asset_class": "FIXED_INCOME", "ticker_or_name": "CDB X", "quantity": 1,
                "average_price": 1000, "current_price": 1000,
                "metadata": {"fixed_income_type": "CDB", "rate_type": "PRE", "annual_rate": 10, "purchase_date": "2026-01-02"},
            }],
        )
        asset_id = response.get_json()[0]["asset_id"]
        assert create_action(client, auth, asset_id).status_code == 400


class TestUndo:
    def test_deleting_a_split_restores_the_original_values(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        action = create_action(client, auth, purchase["asset_id"]).get_json()
        assert client.delete(f"/api/corporate-actions/{action['id']}", headers=auth).status_code == 200

        row = next(item for item in movements(client, auth) if item["id"] == purchase["id"])
        assert row["quantity"] == 100
        assert row["average_price"] == 10.0
        assert "corporate_adjustments" not in row["metadata"]

    def test_undoing_a_split_keeps_an_edit_made_after_it(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        action = create_action(client, auth, purchase["asset_id"]).get_json()
        # A quantidade certa era 110 (220 na base nova), a 11,00 (5,50).
        edited = client.patch(
            f"/api/investments/{purchase['id']}", headers=auth, json={"quantity": 220, "average_price": 5.5},
        )
        assert edited.status_code == 200, edited.get_data(as_text=True)
        assert client.delete(f"/api/corporate-actions/{action['id']}", headers=auth).status_code == 200

        row = next(item for item in movements(client, auth) if item["id"] == purchase["id"])
        assert (row["quantity"], row["average_price"]) == (110, 11.0)

    def test_undoing_a_split_restores_the_sale_price_exactly(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        post_movement(client, auth, quantity=40, price=10.0, date="2026-01-20", sale=True)
        action = create_action(client, auth, purchase["asset_id"], ratio_to=3).get_json()
        assert client.delete(f"/api/corporate-actions/{action['id']}", headers=auth).status_code == 200
        sale = next(item for item in movements(client, auth) if item["quantity"] < 0)
        # 10 / 3 com 6 casas, vezes 3, dava 9,999999.
        assert (sale["quantity"], sale["metadata"]["sale_price"]) == (-40, 10.0)

    def test_deleting_a_bonus_removes_its_shares(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        action = create_action(client, auth, purchase["asset_id"], action_type="BONUS", ratio_from=10, ratio_to=1).get_json()
        assert client.delete(f"/api/corporate-actions/{action['id']}", headers=auth).status_code == 200
        assert position(client, auth)["quantity"] == pytest.approx(100)

    def test_an_event_with_later_movements_cannot_be_undone(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        action = create_action(client, auth, purchase["asset_id"]).get_json()
        post_movement(client, auth, quantity=50, price=6.0, date="2026-03-01", sale=True)
        assert client.delete(f"/api/corporate-actions/{action['id']}", headers=auth).status_code == 409

    def test_only_the_latest_event_can_be_undone(self, client, auth):
        purchase = buy(client, auth, quantity=100, price=10.0, date="2026-01-10")
        first = create_action(client, auth, purchase["asset_id"]).get_json()
        second = create_action(client, auth, purchase["asset_id"], ex_date="2026-03-01").get_json()
        assert client.delete(f"/api/corporate-actions/{first['id']}", headers=auth).status_code == 409
        assert client.delete(f"/api/corporate-actions/{second['id']}", headers=auth).status_code == 200
        assert client.delete(f"/api/corporate-actions/{first['id']}", headers=auth).status_code == 200
        assert position(client, auth)["quantity"] == pytest.approx(100)


class TestIsolation:
    def test_another_users_asset_and_events_are_out_of_reach(self, client, user, other_user):
        purchase = buy(client, user["headers"], quantity=100, price=10.0, date="2026-01-10")
        assert create_action(client, other_user["headers"], purchase["asset_id"]).status_code == 400
        action = create_action(client, user["headers"], purchase["asset_id"]).get_json()
        assert client.get("/api/corporate-actions", headers=other_user["headers"]).get_json() == []
        assert client.delete(f"/api/corporate-actions/{action['id']}", headers=other_user["headers"]).status_code == 404
