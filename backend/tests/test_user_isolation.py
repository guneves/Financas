"""Axis 5: no endpoint may return or touch another user's data.

Every table carries `user_id`. These tests create two users, have the first one
write, and assert the second one can neither read nor destroy any of it.
"""

import importlib
import re

import pytest


@pytest.fixture()
def owner_data(client, user):
    """A transaction, a credit card, an invoice line and an investment."""
    auth = user["headers"]

    transaction = client.post(
        "/api/transactions",
        headers=auth,
        json={
            "type": "EXPENSE",
            "category": "Alimentacao",
            "description": "Mercado",
            "amount": 250.0,
            "date": "2026-03-05",
        },
    )
    assert transaction.status_code in (200, 201), transaction.get_data(as_text=True)
    transaction = transaction.get_json()
    transaction = transaction[0] if isinstance(transaction, list) else transaction

    card = client.post(
        "/api/credit-cards",
        headers=auth,
        json={"name": "Cartao Titular", "due_day": 10, "closing_day": 3},
    )
    assert card.status_code in (200, 201), card.get_data(as_text=True)
    card = card.get_json()
    card = card[0] if isinstance(card, list) else card

    expense = client.post(
        "/api/cc-expenses",
        headers=auth,
        json={
            "card_id": card["id"],
            "category": "Compras",
            "description": "Notebook",
            "amount": 4000.0,
            "purchase_date": "2026-03-01",
            "invoice_month": 3,
            "invoice_year": 2026,
            "installment_info": "1/1",
        },
    )
    assert expense.status_code in (200, 201), expense.get_data(as_text=True)
    expense = expense.get_json()
    expense = expense[0] if isinstance(expense, list) else expense

    investment = client.post(
        "/api/investments",
        headers=auth,
        json={
            "asset_class": "STOCKS",
            "ticker_or_name": "EMBR3",
            "quantity": 100,
            "average_price": 20.0,
            "current_price": 20.0,
            "metadata": {"purchase_date": "2026-02-01"},
        },
    )
    assert investment.status_code in (200, 201), investment.get_data(as_text=True)
    investment = investment.get_json()
    investment = investment[0] if isinstance(investment, list) else investment

    return {
        "auth": auth,
        "transaction": transaction,
        "card": card,
        "expense": expense,
        "investment": investment,
    }


class TestReadsAreScopedToTheOwner:
    def test_a_stranger_sees_no_transactions(self, client, owner_data, other_user):
        response = client.get("/api/transactions", headers=other_user["headers"])
        assert response.status_code == 200
        ids = {item["id"] for item in response.get_json()}
        assert owner_data["transaction"]["id"] not in ids

    def test_a_stranger_sees_no_credit_cards(self, client, owner_data, other_user):
        response = client.get("/api/credit-cards", headers=other_user["headers"])
        assert response.status_code == 200
        ids = {item["id"] for item in response.get_json()}
        assert owner_data["card"]["id"] not in ids

    def test_a_stranger_sees_no_invoice_lines(self, client, owner_data, other_user):
        response = client.get("/api/cc-expenses", headers=other_user["headers"])
        assert response.status_code == 200
        ids = {item["id"] for item in response.get_json()}
        assert owner_data["expense"]["id"] not in ids

    def test_a_stranger_sees_no_investments_assets_or_positions(self, client, owner_data, other_user):
        headers = other_user["headers"]
        investment_id = owner_data["investment"]["id"]
        asset_id = owner_data["investment"]["asset_id"]

        investments = client.get("/api/investments", headers=headers)
        assert investment_id not in {i["id"] for i in investments.get_json()}

        assets = client.get("/api/assets", headers=headers)
        assert asset_id not in {a["id"] for a in assets.get_json()}

        positions = client.get("/api/investment-positions", headers=headers)
        assert asset_id not in {p.get("asset_id") for p in positions.get_json()}

    def test_me_returns_the_caller_not_the_owner(self, client, owner_data, other_user):
        response = client.get("/api/auth/me", headers=other_user["headers"])
        assert response.status_code == 200
        assert response.get_json()["user"]["email"] == other_user["email"]


class TestWritesCannotReachAnotherUsersRows:
    def test_a_stranger_cannot_delete_a_transaction(self, client, owner_data, other_user):
        item_id = owner_data["transaction"]["id"]
        response = client.delete("/api/transactions/" + item_id, headers=other_user["headers"])
        assert response.status_code in (400, 403, 404) or response.get_json().get("deleted") == 0

        still_there = client.get("/api/transactions", headers=owner_data["auth"])
        assert item_id in {item["id"] for item in still_there.get_json()}

    def test_a_stranger_cannot_delete_a_credit_card(self, client, owner_data, other_user):
        card_id = owner_data["card"]["id"]
        response = client.delete("/api/credit-cards/" + card_id, headers=other_user["headers"])
        assert response.status_code in (400, 403, 404) or response.get_json().get("deleted") == 0

        still_there = client.get("/api/credit-cards", headers=owner_data["auth"])
        assert card_id in {item["id"] for item in still_there.get_json()}

    def test_a_stranger_cannot_attach_an_expense_to_someone_elses_card(self, client, owner_data, other_user):
        response = client.post(
            "/api/cc-expenses",
            headers=other_user["headers"],
            json={
                "card_id": owner_data["card"]["id"],
                "category": "Compras",
                "description": "Invasao",
                "amount": 10.0,
                "purchase_date": "2026-03-02",
                "invoice_month": 3,
                "invoice_year": 2026,
                "installment_info": "1/1",
            },
        )
        assert response.status_code in (400, 403, 404)

    def test_a_stranger_cannot_settle_someone_elses_invoice(self, client, owner_data, other_user):
        response = client.post(
            "/api/cc-expenses/pay-invoice",
            headers=other_user["headers"],
            json={
                "card_id": owner_data["card"]["id"],
                "invoice_month": 3,
                "invoice_year": 2026,
            },
        )
        assert response.status_code in (400, 403, 404)

        owner_view = client.get("/api/cc-expenses", headers=owner_data["auth"]).get_json()
        expense = [e for e in owner_view if e["id"] == owner_data["expense"]["id"]][0]
        assert expense["status"] == "OPEN"

    def test_a_stranger_cannot_delete_an_investment(self, client, owner_data, other_user):
        investment_id = owner_data["investment"]["id"]
        response = client.delete("/api/investments/" + investment_id, headers=other_user["headers"])
        assert response.status_code in (400, 403, 404) or response.get_json().get("deleted") == 0

        still_there = client.get("/api/investments", headers=owner_data["auth"])
        assert investment_id in {item["id"] for item in still_there.get_json()}

    def test_a_stranger_cannot_delete_an_asset(self, client, owner_data, other_user):
        asset_id = owner_data["investment"]["asset_id"]
        response = client.delete(
            "/api/investments/by-asset/" + asset_id + "?asset_class=STOCKS",
            headers=other_user["headers"],
        )
        assert response.status_code in (400, 403, 404) or response.get_json().get("deleted") == 0

        still_there = client.get("/api/assets", headers=owner_data["auth"])
        assert asset_id in {item["id"] for item in still_there.get_json()}


class TestAuthenticationIsRequired:
    @pytest.mark.parametrize(
        "path",
        [
            "/api/transactions",
            "/api/credit-cards",
            "/api/cc-expenses",
            "/api/assets",
            "/api/investments",
            "/api/investment-positions",
            "/api/investment-proceeds",
            "/api/database/status",
            "/api/auth/me",
        ],
    )
    def test_protected_endpoints_reject_anonymous_callers(self, client, path):
        assert client.get(path).status_code == 401

    def test_a_tampered_token_is_rejected(self, client, user):
        bad = user["token"][:-4] + "AAAA"
        response = client.get("/api/auth/me", headers={"Authorization": "Bearer " + bad})
        assert response.status_code == 401

    def test_health_stays_public(self, client):
        assert client.get("/api/health").status_code == 200


def rows_of(user_id):
    """{tabela: linhas} de tudo que e do usuario (toda tabela com user_id)."""
    with importlib.import_module("db").get_db() as conn:
        tables = [row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        return {
            table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} WHERE user_id = ? ORDER BY rowid", (user_id,))]
            for table in tables
            if any(column["name"] == "user_id" for column in conn.execute(f"PRAGMA table_info({table})"))
        }


class TestEveryRouteWithAnId:
    """Percorre o mapa de rotas: uma rota nova que esqueca o user_id cai aqui sozinha."""

    # Corpos que a rota aceita: sem um campo valido, ela pararia no 400 antes de procurar a linha.
    BODY = {
        "name": "Invadida", "amount": 1, "planned_percent": 1, "quantity": 1, "sector": "X", "version": 1,
        "asset_class": "STOCKS", "current_price": 1, "category": "Outros", "share_mode": "OTHERS", "share_person": "X",
    }
    # Por codigo de negociacao, nao por id: apaga so o que e de quem pediu.
    BY_TICKER = {"/api/investments/by-ticker/<path:ticker>", "/api/market/tickers/<ticker>"}

    @pytest.fixture()
    def everything(self, client, owner_data, user):
        """Mais uma linha de cada cadastro com rota por id."""
        def post(path, **body):
            response = client.post(path, headers=user["headers"], json=body)
            assert response.status_code in (200, 201), response.get_data(as_text=True)
            return response.get_json()

        month = "2026-03"
        client.put("/api/monthly-plan", headers=user["headers"], json={
            "month": month, "income_amount": 1000, "invest_percent": 10, "spend_percent": 50,
        })
        category = post("/api/categories", name="Do dono", kind="BOTH")["id"]
        post("/api/budgets", month=month, category_id=category, planned_percent=10)
        post("/api/goals", name="Reserva", kind="NET_WORTH", target_amount=1000)
        post("/api/import-rules", pattern="mercado", applies_to="BOTH", category_id=category)
        post("/api/recurring", type="EXPENSE", amount=5, frequency="MONTHLY", start_date="2026-03-01", category_id=category)
        trashed = post("/api/transactions", type="EXPENSE", amount=5, date="2026-03-01", category_id=category)
        client.delete(f"/api/transactions/{trashed['id']}", headers=user["headers"])
        return rows_of(user["id"])

    def test_a_strangers_id_never_reads_nor_changes_anything(self, client, app_module, everything, user, other_user):
        ids = [row["id"] for rows in everything.values() for row in rows[:1] if row.get("id")]
        assert {"accounts", "budgets", "cc_expenses", "deleted_items", "recurring_transactions"} <= {
            table for table, rows in everything.items() if rows
        }
        opened = []
        for rule in app_module.app.url_map.iter_rules():
            if not rule.rule.startswith("/api/") or not rule.arguments or rule.rule in self.BY_TICKER:
                continue
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                for stolen in ids:
                    path = re.sub(r"<[^>]+>", stolen, rule.rule)
                    body = {} if method == "GET" else {"json": self.BODY}
                    status = client.open(path, method=method, headers=other_user["headers"], **body).status_code
                    # 503: Open Finance sem credenciais recusa antes de procurar.
                    if status < 400 or status == 500:
                        opened.append((method, rule.rule, status))
        assert opened == []
        assert rows_of(user["id"]) == everything
