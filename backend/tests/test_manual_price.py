"""Cotacao digitada na Posicao ("Editar cotação", PATCH price-by-asset).

Um ativo de "Outros" sem fonte de mercado tem uma cotacao por operacao, gravada
no lancamento, e ela vence a do ativo: a cotacao manual gravava so a do ativo,
a tela dizia "Cotação salva" e o valor nao mudava.
"""

import importlib

import pytest


def trade(client, auth, quantity, price, date, *, sale_price=True):
    metadata = {"purchase_date": date}
    if quantity < 0:
        metadata = {"sale_date": date, **({"sale_price": price} if sale_price else {})}
    response = client.post("/api/investments", headers=auth, json={
        "asset_class": "OTHER", "ticker_or_name": "OURO", "quantity": quantity,
        "average_price": price, "current_price": price, "metadata": metadata,
    })
    assert response.status_code == 201, response.get_data(as_text=True)
    body = response.get_json()
    return body[0] if isinstance(body, list) else body


def set_price(client, auth, asset_id, price):
    return client.patch(
        f"/api/investments/price-by-asset/{asset_id}", headers=auth,
        json={"asset_class": "OTHER", "current_price": price},
    )


def portfolio(client, auth):
    body = client.get("/api/investments/portfolio?refresh_prices=false", headers=auth).get_json()
    [asset] = [item for item in body["assets"] if item["ticker"] == "OURO"]
    return asset, body["realized_result"]


def test_the_manual_price_is_the_price_of_the_position(client, auth):
    asset_id = trade(client, auth, 10, 100.0, "2026-01-10")["asset_id"]
    trade(client, auth, 10, 120.0, "2026-02-10")
    for price in (150.0, 140.0):
        assert set_price(client, auth, asset_id, price).get_json() == {"updated": 1}
        asset, _ = portfolio(client, auth)
        assert (asset["current_price"], asset["current_value"]) == (price, 20 * price)


@pytest.mark.parametrize("sale_price", [True, False])
def test_a_past_sale_keeps_its_result(client, auth, sale_price):
    asset_id = trade(client, auth, 10, 100.0, "2026-01-10")["asset_id"]
    trade(client, auth, -4, 130.0, "2026-02-10", sale_price=sale_price)
    _, before = portfolio(client, auth)
    set_price(client, auth, asset_id, 200.0)
    asset, after = portfolio(client, auth)
    assert after == before
    if sale_price:
        assert asset["current_value"] == 1200


def test_fixed_income_is_refused_instead_of_a_success_that_changes_nothing(client, auth):
    response = client.post("/api/investments", headers=auth, json={
        "asset_class": "FIXED_INCOME", "ticker_or_name": "CDB X", "quantity": 1, "average_price": 1000,
        "current_price": 1100, "metadata": {"purchase_date": "2026-01-10"},
    })
    asset_id = response.get_json()[0]["asset_id"]
    response = client.patch(f"/api/investments/price-by-asset/{asset_id}", headers=auth,
                            json={"asset_class": "FIXED_INCOME", "current_price": 2000})
    assert response.status_code == 400
    assert "taxa do titulo" in response.get_json()["error"]


def test_another_users_asset_is_not_found(client, auth, other_user):
    asset_id = trade(client, auth, 10, 100.0, "2026-01-10")["asset_id"]
    assert set_price(client, other_user["headers"], asset_id, 1.0).status_code == 404
    assert portfolio(client, auth)[0]["current_value"] == 1000


def test_a_purchase_launched_late_does_not_take_the_price_back(client, auth):
    """A compra de 2024 lancada depois da de 2025 levava a posicao ao preco de 2024."""
    trade(client, auth, 10, 200.0, "2025-01-10")
    trade(client, auth, 10, 100.0, "2024-01-10")
    asset, _ = portfolio(client, auth)
    assert (asset["current_price"], asset["current_value"]) == (200.0, 4000.0)


def test_the_position_and_the_returns_agree_whatever_the_order(client, auth, monkeypatch, fixed_income_module):
    """A Posicao lia as operacoes na ordem do lancamento e a Rentabilidade, na das
    datas: a mesma carteira tinha dois valores hoje."""
    # Sem rede: nem o CDI, nem os indices de comparacao.
    monkeypatch.setattr(fixed_income_module, "fetch_bcb_series", lambda *args, **kwargs: [])
    monkeypatch.setattr(importlib.import_module("routes.investments"), "load_benchmarks", lambda *args: {})
    asset_id = trade(client, auth, 10, 200.0, "2026-02-10")["asset_id"]
    trade(client, auth, 10, 100.0, "2026-01-10")
    returns = client.get("/api/investments/returns?months=6&asset_class=OTHER", headers=auth).get_json()
    assert returns["series"][-1]["value"] == portfolio(client, auth)[0]["current_value"]
    # A cotacao digitada hoje continua valendo depois de mais uma compra antiga.
    set_price(client, auth, asset_id, 180.0)
    trade(client, auth, 10, 90.0, "2025-12-10")
    assert portfolio(client, auth)[0]["current_price"] == 180.0
