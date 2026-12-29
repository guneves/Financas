"""Contas bancarias e transferencias — secao 3.1 de docs/next-steps.md.

O ponto central que estes testes protegem: uma TRANSFER nao e receita nem
despesa. Ela muda o saldo de duas contas e deixa o consolidado exatamente onde
estava. Antes da migration 007 o unico jeito de registrar isso era despesa +
receita, o que inflava os dois totais do mes.
"""

import pytest


def create_account(client, headers, name, account_type="CHECKING", initial_balance=0):
    response = client.post(
        "/api/accounts",
        json={"name": name, "type": account_type, "initial_balance": initial_balance},
        headers=headers,
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()


def list_accounts(client, headers, **params):
    response = client.get("/api/accounts", headers=headers, query_string=params)
    assert response.status_code == 200
    return response.get_json()


def balance_of(accounts, name):
    return next(item["balance"] for item in accounts if item["name"] == name)


# --------------------------------------------------------------------------
# A conta padrao
# --------------------------------------------------------------------------


def test_signup_creates_a_default_account(client, auth):
    accounts = list_accounts(client, auth)
    assert len(accounts) == 1
    assert accounts[0]["name"] == "Conta Principal"
    assert accounts[0]["is_default"] is True
    assert accounts[0]["type"] == "CHECKING"
    assert accounts[0]["balance"] == 0


def test_transaction_without_account_id_lands_in_the_default_account(client, auth):
    client.post(
        "/api/transactions",
        json={"amount": 100, "date": "2026-03-01", "category": "Lazer", "type": "EXPENSE"},
        headers=auth,
    )
    accounts = list_accounts(client, auth)
    assert balance_of(accounts, "Conta Principal") == -100

    listed = client.get("/api/transactions", headers=auth).get_json()
    assert listed[0]["account_id"] == accounts[0]["id"]


def test_investment_cash_transaction_lands_in_the_account_it_names(client, auth):
    # Uma operacao so vai ao extrato quando pede (metadata.cash_account_id), e
    # vai para a conta que escolheu — nao mais, em silencio, para a padrao.
    broker = create_account(client, auth, "Corretora")
    client.post(
        "/api/investments",
        json={
            "asset_class": "STOCKS",
            "ticker_or_name": "PETR4",
            "quantity": 10,
            "average_price": 30,
            "metadata": {"purchase_date": "2026-03-01", "cash_account_id": broker["id"]},
        },
        headers=auth,
    )
    cash = [
        item
        for item in client.get("/api/transactions", headers=auth).get_json()
        if item["source_type"] == "INVESTMENT_TRANSACTION"
    ]
    assert cash, "a compra que pede o extrato deveria ter gerado o lancamento ligado"
    assert cash[0]["account_id"] == broker["id"]
    accounts = list_accounts(client, auth)
    assert balance_of(accounts, "Corretora") == -300
    assert balance_of(accounts, "Conta Principal") == 0


# --------------------------------------------------------------------------
# CRUD de contas
# --------------------------------------------------------------------------


def test_create_account_with_initial_balance(client, auth):
    account = create_account(client, auth, "Poupanca", "SAVINGS", initial_balance=1500.5)
    assert account["type"] == "SAVINGS"
    assert account["initial_balance"] == 1500.5
    assert balance_of(list_accounts(client, auth), "Poupanca") == 1500.5


@pytest.mark.parametrize("value", [1e308, -1e308, 1_000_000_000_001])
def test_an_initial_balance_beyond_the_money_limit_is_refused(client, auth, value):
    """O mesmo teto da edicao: um valor desses zerava o saldo total do Inicio."""
    response = client.post(
        "/api/accounts", json={"name": "Digitada errado", "type": "CHECKING", "initial_balance": value}, headers=auth,
    )
    assert response.status_code == 400, response.get_data(as_text=True)
    assert "Saldo inicial" in response.get_json()["error"]


@pytest.mark.parametrize("extra", [{}, {"initial_balance": None}, {"initial_balance": ""}, {"initial_balance": 0}])
def test_an_account_without_initial_balance_starts_at_zero(client, auth, extra):
    response = client.post("/api/accounts", json={"name": "Vazia", "type": "CHECKING", **extra}, headers=auth)
    assert response.status_code == 201, response.get_data(as_text=True)
    assert response.get_json()["initial_balance"] == 0


def test_initial_balance_is_rounded_half_up(client, auth):
    account = create_account(client, auth, "Meia Ponta", initial_balance=10.125)
    assert account["initial_balance"] == 10.13


def test_duplicate_account_name_is_refused(client, auth):
    create_account(client, auth, "Nubank")
    response = client.post(
        "/api/accounts", json={"name": "Nubank", "type": "CHECKING"}, headers=auth
    )
    assert response.status_code == 409


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "CHECKING"},
        {"name": "", "type": "CHECKING"},
        {"name": "X", "type": "CRYPTO"},
        {"name": "X"},
    ],
)
def test_invalid_account_payloads_are_refused(client, auth, payload):
    response = client.post("/api/accounts", json=payload, headers=auth)
    assert response.status_code == 400


def test_rename_account(client, auth):
    account = create_account(client, auth, "Banco Velho")
    response = client.patch(
        f"/api/accounts/{account['id']}", json={"name": "Banco Novo"}, headers=auth
    )
    assert response.status_code == 200
    assert response.get_json()["name"] == "Banco Novo"


def test_setting_a_new_default_clears_the_previous_one(client, auth):
    account = create_account(client, auth, "Poupanca", "SAVINGS")
    client.patch(f"/api/accounts/{account['id']}", json={"is_default": True}, headers=auth)
    accounts = list_accounts(client, auth)
    defaults = [item["name"] for item in accounts if item["is_default"]]
    assert defaults == ["Poupanca"]


def test_archiving_hides_the_account_but_keeps_its_transactions(client, auth):
    account = create_account(client, auth, "Conta Antiga")
    client.post(
        "/api/transactions",
        json={
            "amount": 40,
            "date": "2026-03-02",
            "category": "Lazer",
            "type": "EXPENSE",
            "account_id": account["id"],
        },
        headers=auth,
    )

    response = client.delete(f"/api/accounts/{account['id']}", headers=auth)
    assert response.status_code == 200
    assert response.get_json() == {"archived": True, "transactions": 1}

    names = [item["name"] for item in list_accounts(client, auth)]
    assert "Conta Antiga" not in names
    assert "Conta Antiga" in [
        item["name"] for item in list_accounts(client, auth, include_archived="1")
    ]
    assert len(client.get("/api/transactions", headers=auth).get_json()) == 1


def test_the_last_active_account_cannot_be_archived(client, auth):
    only_account = list_accounts(client, auth)[0]
    response = client.delete(f"/api/accounts/{only_account['id']}", headers=auth)
    assert response.status_code == 409


def test_archived_account_cannot_receive_new_transactions(client, auth):
    account = create_account(client, auth, "Encerrada")
    client.delete(f"/api/accounts/{account['id']}", headers=auth)
    response = client.post(
        "/api/transactions",
        json={
            "amount": 10,
            "date": "2026-03-02",
            "category": "Lazer",
            "type": "EXPENSE",
            "account_id": account["id"],
        },
        headers=auth,
    )
    assert response.status_code == 400


# --------------------------------------------------------------------------
# Transferencias
# --------------------------------------------------------------------------


def test_transfer_moves_money_without_changing_the_consolidated_total(client, auth):
    origin = list_accounts(client, auth)[0]
    destination = create_account(client, auth, "Poupanca", "SAVINGS")

    client.post(
        "/api/transactions",
        json={
            "amount": 1000,
            "date": "2026-03-01",
            "category": "Receita",
            "type": "INCOME",
            "account_id": origin["id"],
        },
        headers=auth,
    )
    response = client.post(
        "/api/transfers",
        json={
            "amount": 300,
            "date": "2026-03-05",
            "account_id": origin["id"],
            "transfer_account_id": destination["id"],
        },
        headers=auth,
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    transfer = response.get_json()
    assert transfer["type"] == "TRANSFER"
    assert transfer["description"] == "Conta Principal -> Poupanca"

    accounts = list_accounts(client, auth)
    assert balance_of(accounts, "Conta Principal") == 700
    assert balance_of(accounts, "Poupanca") == 300
    assert sum(item["balance"] for item in accounts) == 1000


def test_transfer_is_neither_income_nor_expense(client, auth):
    origin = list_accounts(client, auth)[0]
    destination = create_account(client, auth, "Poupanca", "SAVINGS")
    client.post(
        "/api/transfers",
        json={
            "amount": 250,
            "date": "2026-03-05",
            "account_id": origin["id"],
            "transfer_account_id": destination["id"],
        },
        headers=auth,
    )
    types = {item["type"] for item in client.get("/api/transactions", headers=auth).get_json()}
    assert types == {"TRANSFER"}


def test_transfer_to_the_same_account_is_refused(client, auth):
    account = list_accounts(client, auth)[0]
    response = client.post(
        "/api/transfers",
        json={
            "amount": 50,
            "date": "2026-03-05",
            "account_id": account["id"],
            "transfer_account_id": account["id"],
        },
        headers=auth,
    )
    assert response.status_code == 400


def test_transfer_to_another_users_account_is_refused(client, auth, other_user):
    origin = list_accounts(client, auth)[0]
    foreign = list_accounts(client, other_user["headers"])[0]
    response = client.post(
        "/api/transfers",
        json={
            "amount": 50,
            "date": "2026-03-05",
            "account_id": origin["id"],
            "transfer_account_id": foreign["id"],
        },
        headers=auth,
    )
    assert response.status_code == 400


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount": 0},
        {"amount": -10},
        {"date": "05/03/2026"},
        {"account_id": "nao-existe"},
        {"transfer_account_id": ""},
    ],
)
def test_invalid_transfer_payloads_are_refused(client, auth, overrides):
    origin = list_accounts(client, auth)[0]
    destination = create_account(client, auth, "Poupanca", "SAVINGS")
    payload = {
        "amount": 100,
        "date": "2026-03-05",
        "account_id": origin["id"],
        "transfer_account_id": destination["id"],
    }
    payload.update(overrides)
    response = client.post("/api/transfers", json=payload, headers=auth)
    assert response.status_code == 400


def test_transfer_cannot_be_created_through_the_plain_transactions_endpoint(client, auth):
    response = client.post(
        "/api/transactions",
        json={"amount": 10, "date": "2026-03-05", "category": "Lazer", "type": "TRANSFER"},
        headers=auth,
    )
    assert response.status_code == 400
    assert "/api/transfers" in response.get_json()["error"]


# --------------------------------------------------------------------------
# Isolamento por user_id
# --------------------------------------------------------------------------


def test_accounts_are_isolated_per_user(client, auth, other_user):
    create_account(client, auth, "Minha Conta")
    names = [item["name"] for item in list_accounts(client, other_user["headers"])]
    assert "Minha Conta" not in names


def test_cannot_patch_another_users_account(client, auth, other_user):
    account = create_account(client, auth, "Minha Conta")
    response = client.patch(
        f"/api/accounts/{account['id']}",
        json={"name": "Sequestrada"},
        headers=other_user["headers"],
    )
    assert response.status_code == 404


def test_cannot_archive_another_users_account(client, auth, other_user):
    account = create_account(client, auth, "Minha Conta")
    response = client.delete(f"/api/accounts/{account['id']}", headers=other_user["headers"])
    assert response.status_code == 404


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/accounts"),
        ("post", "/api/accounts"),
        ("post", "/api/transfers"),
    ],
)
def test_account_endpoints_require_authentication(client, method, path):
    response = getattr(client, method)(path, json={})
    assert response.status_code == 401


# --------------------------------------------------------------------------
# A conta padrao nunca se perde (revisao de 2026-10-18)
# --------------------------------------------------------------------------


def defaults_of(client, auth):
    return [item["name"] for item in list_accounts(client, auth) if item["is_default"]]


def test_archiving_the_default_hands_the_mark_to_another_account(client, auth):
    create_account(client, auth, "Corretora", "BROKERAGE")
    create_account(client, auth, "Zeta")
    create_account(client, auth, "Banco")
    principal = next(item for item in list_accounts(client, auth) if item["name"] == "Conta Principal")

    assert client.delete(f"/api/accounts/{principal['id']}", headers=auth).status_code == 200

    # A primeira pelo nome, fora da Corretora — a mesma que as telas mostram.
    assert defaults_of(client, auth) == ["Banco"]
    created = client.post(
        "/api/transactions",
        json={"amount": 5, "date": "2026-03-01", "category": "Lazer", "type": "EXPENSE"},
        headers=auth,
    ).get_json()
    banco = next(item for item in list_accounts(client, auth) if item["name"] == "Banco")
    assert created["account_id"] == banco["id"]


def test_a_repeated_name_does_not_clear_the_default(client, auth):
    other = create_account(client, auth, "Banco")
    response = client.patch(
        f"/api/accounts/{other['id']}", json={"is_default": True, "name": "Conta Principal"}, headers=auth
    )
    assert response.status_code == 409
    assert defaults_of(client, auth) == ["Conta Principal"]


def test_the_portfolio_account_cannot_be_the_default(client, auth):
    corretora = create_account(client, auth, "Corretora", "BROKERAGE")
    response = client.patch(f"/api/accounts/{corretora['id']}", json={"is_default": True}, headers=auth)
    assert response.status_code == 400
    assert defaults_of(client, auth) == ["Conta Principal"]


def test_linking_the_default_to_the_portfolio_moves_the_mark(client, auth):
    create_account(client, auth, "Banco")
    principal = next(item for item in list_accounts(client, auth) if item["is_default"])
    response = client.patch(f"/api/accounts/{principal['id']}", json={"type": "BROKERAGE"}, headers=auth)
    assert response.status_code == 200, response.get_data(as_text=True)
    assert defaults_of(client, auth) == ["Banco"]
    # E desvincular volta o tipo; a marca fica onde esta.
    response = client.patch(f"/api/accounts/{principal['id']}", json={"type": "CHECKING"}, headers=auth)
    assert response.status_code == 200
    assert defaults_of(client, auth) == ["Banco"]


def test_an_archived_account_can_be_restored_and_edited(client, auth):
    account = create_account(client, auth, "Antiga", initial_balance=10)
    client.delete(f"/api/accounts/{account['id']}", headers=auth)
    response = client.patch(
        f"/api/accounts/{account['id']}",
        json={"archived_at": None, "name": "Antiga 2", "initial_balance": 12.345},
        headers=auth,
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert body["archived_at"] is None
    assert body["name"] == "Antiga 2"
    assert body["initial_balance"] == 12.35


# --------------------------------------------------------------------------
# Editar um lancamento: a conta (revisao de 2026-10-18)
# --------------------------------------------------------------------------


def test_a_transaction_of_an_archived_account_can_still_be_edited(client, auth):
    account = create_account(client, auth, "Antiga")
    item = client.post(
        "/api/transactions",
        json={"amount": 10, "date": "2026-03-01", "category": "Lazer", "type": "EXPENSE", "account_id": account["id"]},
        headers=auth,
    ).get_json()
    client.delete(f"/api/accounts/{account['id']}", headers=auth)

    # O Extrato manda a conta de volta em toda edicao.
    response = client.patch(
        f"/api/transactions/{item['id']}",
        json={"amount": 12, "account_id": account["id"], "description": "corrigido"},
        headers=auth,
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()["account_id"] == account["id"]
    assert response.get_json()["amount"] == 12

    # Outra conta arquivada continua recusada.
    other = create_account(client, auth, "Outra")
    client.delete(f"/api/accounts/{other['id']}", headers=auth)
    response = client.patch(f"/api/transactions/{item['id']}", json={"account_id": other["id"]}, headers=auth)
    assert response.status_code == 400


def test_an_empty_account_on_edit_is_refused_instead_of_moving_to_the_default(client, auth):
    account = create_account(client, auth, "Banco")
    item = client.post(
        "/api/transactions",
        json={"amount": 10, "date": "2026-03-01", "category": "Lazer", "type": "EXPENSE", "account_id": account["id"]},
        headers=auth,
    ).get_json()
    response = client.patch(f"/api/transactions/{item['id']}", json={"account_id": ""}, headers=auth)
    assert response.status_code == 400
    listed = client.get("/api/transactions", headers=auth).get_json()
    assert listed[0]["account_id"] == account["id"]


def test_editing_a_transfer_across_currencies_is_refused(client, auth):
    origin = create_account(client, auth, "Origem")
    destination = create_account(client, auth, "Destino")
    dollars = client.post(
        "/api/accounts", json={"name": "Dolar", "type": "CHECKING", "currency": "USD"}, headers=auth
    ).get_json()
    transfer = client.post(
        "/api/transfers",
        json={"amount": 50, "date": "2026-03-01", "account_id": origin["id"], "transfer_account_id": destination["id"]},
        headers=auth,
    ).get_json()

    for body in ({"transfer_account_id": dollars["id"]}, {"account_id": dollars["id"]}):
        response = client.patch(f"/api/transactions/{transfer['id']}", json=body, headers=auth)
        assert response.status_code == 400, body
        assert "moedas diferentes" in response.get_json()["error"]


# --------------------------------------------------------------------------
# Hierarquia de categorias (revisao de 2026-10-18)
# --------------------------------------------------------------------------


def create_category(client, auth, name, parent_id=None):
    response = client.post(
        "/api/categories", json={"name": name, "kind": "EXPENSE", "parent_id": parent_id}, headers=auth
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()


def test_a_category_with_children_cannot_become_a_child(client, auth):
    parent = create_category(client, auth, "Casa")
    create_category(client, auth, "Luz", parent["id"])
    other = create_category(client, auth, "Contas")
    response = client.patch(f"/api/categories/{parent['id']}", json={"parent_id": other["id"]}, headers=auth)
    assert response.status_code == 400
    assert "subcategorias" in response.get_json()["error"]


def test_an_archived_category_cannot_be_a_parent(client, auth):
    archived = create_category(client, auth, "Velha")
    client.delete(f"/api/categories/{archived['id']}", headers=auth)
    response = client.post(
        "/api/categories", json={"name": "Nova", "kind": "EXPENSE", "parent_id": archived["id"]}, headers=auth
    )
    assert response.status_code == 400
    child = create_category(client, auth, "Solta")
    response = client.patch(f"/api/categories/{child['id']}", json={"parent_id": archived["id"]}, headers=auth)
    assert response.status_code == 400


def test_a_child_keeps_its_parent_after_the_parent_is_archived(client, auth):
    parent = create_category(client, auth, "Pai")
    child = create_category(client, auth, "Filha", parent["id"])
    client.delete(f"/api/categories/{child['id']}", headers=auth)
    client.delete(f"/api/categories/{parent['id']}", headers=auth)
    response = client.patch(
        f"/api/categories/{child['id']}", json={"name": "Filha 2", "parent_id": parent["id"]}, headers=auth
    )
    assert response.status_code == 200, response.get_data(as_text=True)


# --------------------------------------------------------------------------
# Datas (revisao de 2026-10-18)
# --------------------------------------------------------------------------


def test_a_date_without_leading_zeros_is_stored_padded(client, auth):
    created = client.post(
        "/api/transactions",
        json={"amount": 10, "date": "2026-1-5", "category": "Lazer", "type": "EXPENSE"},
        headers=auth,
    )
    assert created.status_code == 201, created.get_data(as_text=True)
    assert created.get_json()["date"] == "2026-01-05"
    listed = client.get("/api/transactions", headers=auth, query_string={"from": "2026-01-01", "to": "2026-01-31"})
    assert [row["id"] for row in listed.get_json()] == [created.get_json()["id"]]
    for bad in ("26-01-05", "2026-13-01", "2026-02-30", "2026/01/05"):
        response = client.post(
            "/api/transactions",
            json={"amount": 10, "date": bad, "category": "Lazer", "type": "EXPENSE"},
            headers=auth,
        )
        assert response.status_code == 400, bad


def test_a_category_patch_ignores_a_currency_key(client, auth):
    """Moeda e da conta. O trecho de "virar conta global" estava colado tambem
    na rota da categoria e lia `account`, que la nao existe: 500 (NameError)."""
    category = client.post("/api/categories", headers=auth, json={"name": "Viagens", "kind": "EXPENSE"}).get_json()
    renamed = client.patch(
        f"/api/categories/{category['id']}", headers=auth, json={"name": "Passeios", "currency": "USD"},
    )
    assert renamed.status_code == 200, renamed.get_data(as_text=True)
    assert renamed.get_json()["name"] == "Passeios"
    assert "currency" not in renamed.get_json()
    unknown = client.patch(f"/api/categories/{category['id']}", headers=auth, json={"cor_favorita": "azul"})
    only_currency = client.patch(f"/api/categories/{category['id']}", headers=auth, json={"currency": "USD"})
    assert only_currency.status_code == unknown.status_code
    assert only_currency.get_json() == unknown.get_json()
