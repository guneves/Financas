"""Operacao gravada sem data (só a API faz isso): o dia é o do app, nunca o UTC.

O POST grava em `transaction_date` o dia local, e o `created_at` é UTC: depois
das 21h em São Paulo ele já é o dia seguinte. Editar a operação trocava a data
pela do `created_at`, e a exportação, a evolução e a correção pelo CDI também
liam o dia seguinte.
"""

import importlib

import pytest


@pytest.fixture()
def late_night(client, auth, db_module):
    """Uma compra sem data, feita às 22h30 de 30/06 em São Paulo."""
    response = client.post("/api/investments", headers=auth, json={
        "asset_class": "OTHER", "ticker_or_name": "OURO", "quantity": 10, "average_price": 100, "metadata": {},
    })
    assert response.status_code == 201, response.get_data(as_text=True)
    movement_id = response.get_json()[0]["id"]
    with db_module.get_db() as conn:
        conn.execute(
            "UPDATE investment_transactions SET transaction_date = '2026-06-30', created_at = '2026-07-01T01:30:00.000Z'"
            " WHERE id = ?", (movement_id,),
        )
    return movement_id


@pytest.mark.parametrize("payload", [{"average_price": 120}, {"metadata": {"other_costs": 1}}])
def test_an_edit_keeps_the_stored_day(client, auth, late_night, payload):
    response = client.patch(f"/api/investments/{late_night}", headers=auth, json=payload)
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()["transaction_date"] == "2026-06-30"


def test_a_typed_date_still_wins(client, auth, late_night):
    response = client.patch(f"/api/investments/{late_night}", headers=auth, json={"metadata": {"purchase_date": "2026-06-10"}})
    assert response.get_json()["transaction_date"] == "2026-06-10"


def test_the_export_and_the_evolution_read_the_stored_day(client, auth, user, late_night):
    body = client.get("/api/investments/export?format=csv", headers=auth).get_data().decode("utf-8-sig")
    assert "30/06/2026" in body or "2026-06-30" in body, body
    assert "2026-07-01" not in body and "01/07/2026" not in body
    [investment] = importlib.import_module("services.investments").fetch_investments(user["id"])
    moved_at = importlib.import_module("services.portfolio").investment_movement_date(investment)
    assert moved_at.strftime("%Y-%m-%d") == "2026-06-30"
