"""Id de outro usuario no CORPO e na query (o do caminho: test_user_isolation.py).

Cada caso manda o mesmo pedido tres vezes, trocando so o id: um que nao existe,
o da vitima e o do proprio usuario. O da vitima responde exatamente como o que
nao existe (senao a resposta conta que ele existe) e nao muda linha nenhuma dela;
o proprio passa, o que prova que o pedido chegou a olhar o id.

No fim, `cross_user_links()` varre todas as chaves estrangeiras do banco: nenhuma
linha pode apontar para a linha de outro usuario. Tabela nova entra sozinha.
"""

import importlib
import itertools
import json
import re
import uuid

import pytest

from finance_world import World

STOCK_BUY = {
    "asset_class": "STOCKS", "ticker_or_name": "PETR4", "quantity": 10, "average_price": 20, "current_price": 21,
}
FIXED_INCOME = {
    "asset_class": "FIXED_INCOME", "ticker_or_name": "CDB TESTE", "quantity": 1, "average_price": 1000,
    "current_price": 1000,
}
FIXED_METADATA = {"purchase_date": "2026-01-10", "maturity_date": "2030-01-10"}
PROCEED = {
    "proceeds_type": "DIVIDEND", "record_date": "2026-03-02", "payment_date": "2026-03-10", "gross_amount": 5,
}


def get_db():
    return importlib.import_module("db").get_db()


def insert(conn, table, **values):
    conn.execute(
        f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})", tuple(values.values()),
    )


def build(client, user, tag):
    """Um dono com uma linha de cada coisa que um corpo pode citar; devolve os ids."""
    world = World(client, user)
    account = world.account(f"Banco {tag}")
    second = world.account(f"Poupanca {tag}", "SAVINGS")
    broker = world.account(f"Corretora {tag}", "BROKERAGE")
    card = world.card(f"Cartao {tag}")
    expense = world.tx("EXPENSE", 50, "2026-02-01", account, description=f"Jantar {tag}")
    world.call("patch", f"/api/transactions/{expense['id']}", json={"share_mode": "OTHERS", "share_person": "Ana"})
    income = world.tx("INCOME", 50, "2026-02-03", account, category="Receita", description=f"Pix {tag}")
    world.purchase(card, 80, "2026-02-01", description=f"Loja {tag}")
    purchase = next(row for row in world.get("/api/cc-expenses") if row["card_id"] == card["id"])
    transfer = world.transfer(5, "2026-02-04", broker, second)
    parent = world.call("post", "/api/categories", json={"name": f"Mae {tag}", "kind": "EXPENSE"}).get_json()
    recurring = world.call("post", "/api/recurring", json={
        "account_id": account["id"], "category": "Outros", "description": f"Aluguel {tag}", "type": "EXPENSE",
        "amount": 10, "frequency": "MONTHLY", "start_date": "2026-01-05",
    }).get_json()
    rule = world.call("post", "/api/import-rules", json={"pattern": f"Jantar {tag}", "category": "Lazer"}).get_json()
    investments = world.call("post", "/api/investments", json=[
        {**STOCK_BUY, "metadata": {"purchase_date": "2026-01-10", "cash_account_id": None}},
        {**FIXED_INCOME, "metadata": {**FIXED_METADATA, "cash_account_id": None}},
    ]).get_json()
    stock, bond = (next(row for row in investments if row["asset_class"] == kind) for kind in ("STOCKS", "FIXED_INCOME"))
    position = next(row for row in world.get("/api/investments/portfolio")["assets"] if row["class"] == "FIXED_INCOME")
    proceed = world.call("post", "/api/investment-proceeds", json={**PROCEED, "asset_id": stock["asset_id"]}).get_json()
    with get_db() as conn:
        conn.execute("UPDATE transactions SET needs_review = 1 WHERE id = ?", (expense["id"],))
        item_id, of_account_id, row_id = (str(uuid.uuid4()) for _ in range(3))
        insert(conn, "open_finance_items", id=item_id, user_id=user["id"], pluggy_item_id=str(uuid.uuid4()),
               connector_name=f"Banco {tag}", status="UPDATED")
        insert(conn, "open_finance_accounts", id=of_account_id, user_id=user["id"], of_item_id=item_id,
               pluggy_account_id=str(uuid.uuid4()), type="BANK", name=f"Conta {tag}",
               account_id=account["id"], mapped_at="2026-01-01T00:00:00Z")
        bank_row = str(uuid.uuid4())
        insert(conn, "open_finance_transactions", id=bank_row, user_id=user["id"], of_account_id=of_account_id,
               pluggy_transaction_id=str(uuid.uuid4()), dedup_key=uuid.uuid4().hex, direction="OUT", amount_cents=900,
               raw_amount_cents=-900, date="2026-02-05", occurred_at="2026-02-05T12:00:00-03:00", role="SOURCE")
        inbox_id = str(uuid.uuid4())
        insert(conn, "inbox_items", id=inbox_id, user_id=user["id"], state="PENDING", entry_type="EXPENSE", direction="OUT", amount=7,
               description=f"Aviso {tag}", occurred_at="2026-02-06T12:00:00-03:00",
               source_occurred_at="2026-02-06T12:00:00-03:00", account_id=account["id"])
        op_key = f"pluggy-inv:{uuid.uuid4().hex}"
        insert(conn, "open_finance_investment_operations", id=row_id, user_id=user["id"], of_item_id=item_id,
               op_key=op_key, pluggy_investment_id=str(uuid.uuid4()), code="PETR4", name="PETR4", pluggy_type="EQUITY", op_type="BUY",
               trade_date="2026-04-01", quantity=1, amount=20, state="HELD")
    return {
        "world": world, "account": account["id"], "second": second["id"], "broker": broker["id"], "card": card["id"],
        "expense": expense["id"], "income": income["id"], "purchase": purchase["id"], "category": parent["id"],
        "recurring": recurring["id"], "rule": rule["id"], "asset": stock["asset_id"], "stock": stock["id"],
        "bond": bond["id"], "position": position["id"], "op_key": op_key, "of_account": of_account_id,
        "transfer": transfer["id"], "proceed": proceed["id"], "bank_row": bank_row, "inbox": inbox_id,
    }


def rows_of(user_id):
    """Tudo o que e do usuario, tabela por tabela."""
    with get_db() as conn:
        tables = [row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
        dump = {}
        for table in tables:
            columns = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
            if "user_id" in columns:
                rows = conn.execute(f"SELECT * FROM {table} WHERE user_id = ?", (user_id,)).fetchall()
                dump[table] = sorted(json.dumps(dict(row), sort_keys=True, default=str) for row in rows)
        return dump


def cross_user_links():
    """(tabela, coluna, id) de cada chave estrangeira que atravessa usuarios."""
    found = []
    with get_db() as conn:
        tables = [row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
        owned = {
            table for table in tables
            if "user_id" in [row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        }
        for table in owned:
            for link in conn.execute(f"PRAGMA foreign_key_list({table})").fetchall():
                if link["table"] not in owned:
                    continue
                found.extend(
                    (table, link["from"], row[0]) for row in conn.execute(
                        f"""SELECT c."{link['from']}" FROM {table} c
                            JOIN {link['table']} p ON p."{link['to'] or 'id'}" = c."{link['from']}"
                            WHERE p.user_id <> c.user_id"""
                    ).fetchall()
                )
    return found


day = itertools.count(1)


def spend(**extra):
    return {"amount": 7, "date": "2026-02-10", "category": "Outros", "type": "EXPENSE", **extra}


def recurring(**extra):
    return {"category": "Outros", "description": f"Conta {next(day)}", "type": "EXPENSE", "amount": 10,
            "frequency": "MONTHLY", "start_date": "2026-01-05", **extra}


def buy(**metadata):
    return {**STOCK_BUY, "metadata": {"purchase_date": "2026-01-10", **metadata}}


def import_rows(row=None, **extra):
    return {"rows": [{"date": "2026-02-11", "amount": 3, "type": "EXPENSE", "category": "Outros",
                      "description": f"Linha {next(day)}", **(row or {})}], **extra}


# (nome, qual id, metodo, caminho(meus ids), corpo(id em teste, meus ids))
BODIES = [
    ("lancamento: conta", "account", "post", lambda my: "/api/transactions", lambda x, my: spend(account_id=x)),
    ("lancamento: categoria", "category", "post", lambda my: "/api/transactions", lambda x, my: spend(category_id=x)),
    ("editar transferencia: destino", "account", "patch", lambda my: f"/api/transactions/{my['transfer']}",
     lambda x, my: {"transfer_account_id": x}),
    ("editar lancamento: conta", "second", "patch", lambda my: f"/api/transactions/{my['income']}",
     lambda x, my: {"account_id": x}),
    ("editar lancamento: categoria", "category", "patch", lambda my: f"/api/transactions/{my['expense']}",
     lambda x, my: {"category_id": x}),
    ("transferencia: origem", "account", "post", lambda my: "/api/transfers",
     lambda x, my: {"amount": 1, "date": "2026-02-10", "account_id": x, "transfer_account_id": my["second"]}),
    ("transferencia: destino", "second", "post", lambda my: "/api/transfers",
     lambda x, my: {"amount": 1, "date": "2026-02-10", "account_id": my["account"], "transfer_account_id": x}),
    ("categoria: mae", "category", "post", lambda my: "/api/categories",
     lambda x, my: {"name": f"Filha {next(day)}", "kind": "EXPENSE", "parent_id": x}),
    ("cartao: debito automatico", "account", "post", lambda my: "/api/credit-cards",
     lambda x, my: {"name": f"C{next(day)}", "due_day": 10, "closing_day": 3, "autopay_account_id": x}),
    ("cartao: conta do debito", "account", "patch", lambda my: f"/api/credit-cards/{my['card']}",
     lambda x, my: {"debit_account_id": x}),
    ("editar cartao: debito automatico", "account", "patch", lambda my: f"/api/credit-cards/{my['card']}",
     lambda x, my: {"autopay_account_id": x}),
    ("compra: cartao", "card", "post", lambda my: "/api/cc-expenses/purchases",
     lambda x, my: {"card_id": x, "total_amount": 9, "purchase_date": "2026-02-02", "description": "L",
                    "installments": 1, "category": "Outros"}),
    ("compra: categoria", "category", "post", lambda my: "/api/cc-expenses/purchases",
     lambda x, my: {"card_id": my["card"], "total_amount": 9, "purchase_date": "2026-02-02", "description": "L",
                    "installments": 1, "category_id": x}),
    ("compra antiga: cartao", "card", "post", lambda my: "/api/cc-expenses",
     lambda x, my: {"card_id": x, "amount": 9, "purchase_date": "2026-02-02", "description": "L", "category": "Outros",
                    "invoice_month": 3, "invoice_year": 2026, "installment_info": "1/1"}),
    ("estorno: cartao", "card", "post", lambda my: "/api/cc-expenses/refunds",
     lambda x, my: {"card_id": x, "amount": 2, "purchase_date": "2026-02-03", "description": "E"}),
    ("estorno: compra", "purchase", "post", lambda my: "/api/cc-expenses/refunds",
     lambda x, my: {"card_id": my["card"], "amount": 2, "purchase_date": "2026-02-03", "description": "E",
                    "refund_of": x}),
    ("editar compra: categoria", "category", "patch", lambda my: f"/api/cc-expenses/purchases/{my['purchase']}",
     lambda x, my: {"category_id": x}),
    ("pagar fatura: conta", "account", "post", lambda my: "/api/cc-expenses/pay-invoice",
     lambda x, my: {"card_id": my["card"], "invoice_month": 2, "invoice_year": 2026, "account_id": x}),
    ("orcamento: categoria", "category", "post", lambda my: "/api/budgets",
     lambda x, my: {"month": "2026-02", "category_id": x, "planned_percent": 5}),
    ("recorrente: conta", "account", "post", lambda my: "/api/recurring", lambda x, my: recurring(account_id=x)),
    ("recorrente: categoria", "category", "post", lambda my: "/api/recurring", lambda x, my: recurring(category_id=x)),
    ("editar recorrente: conta", "second", "patch", lambda my: f"/api/recurring/{my['recurring']}",
     lambda x, my: {"account_id": x}),
    ("rodar recorrente", "recurring", "post", lambda my: "/api/recurring/run",
     lambda x, my: {"id": x, "through": "2026-01-31"}),
    ("regra: conta", "account", "post", lambda my: "/api/import-rules",
     lambda x, my: {"pattern": f"Regra {next(day)}", "category": "Outros", "account_id": x}),
    ("regra: categoria", "category", "patch", lambda my: f"/api/import-rules/{my['rule']}",
     lambda x, my: {"category_id": x}),
    ("aplicar regra", "rule", "post", lambda my: "/api/import-rules/apply/preview", lambda x, my: {"rule_id": x}),
    ("importar: conta", "account", "post", lambda my: "/api/import/commit",
     lambda x, my: import_rows(account_id=x)),
    ("importar: conta da linha", "account", "post", lambda my: "/api/import/commit",
     lambda x, my: import_rows({"account_id": x}, account_id=my["account"])),
    ("importar: categoria", "category", "post", lambda my: "/api/import/commit",
     lambda x, my: import_rows({"category_id": x}, account_id=my["account"])),
    ("previa da importacao: conta", "account", "post", lambda my: "/api/import/preview",
     lambda x, my: {"account_id": x, "content": "data;valor\n01/02/2026;-3,00\n"}),
    ("receita que pagou", "income", "post", lambda my: "/api/receivables/settle",
     lambda x, my: {"transaction_ids": [my["expense"]], "income_id": x}),
    ("operacao: conta do extrato", "account", "post", lambda my: "/api/investments",
     lambda x, my: buy(cash_account_id=x)),
    ("editar operacao: conta do extrato", "account", "patch", lambda my: f"/api/investments/{my['stock']}",
     lambda x, my: {"metadata": {"purchase_date": "2026-01-10", "cash_account_id": x}}),
    ("operacao: linha que espera", "op_key", "post", lambda my: "/api/investments",
     lambda x, my: buy(open_finance_op_key=x, cash_account_id=None)),
    ("resgate: compra", "bond", "post", lambda my: "/api/investments",
     lambda x, my: {**FIXED_INCOME, "quantity": -1, "average_price": 100, "current_price": 100, "metadata": {
         "is_redemption": True, "affects_position": True, "related_id": x, "redemption_date": "2026-02-10",
         "cash_account_id": None}}),
    ("resgate: posicao", "position", "post", lambda my: "/api/investments/redemptions",
     lambda x, my: {"position_id": x, "amount": 50, "date": "2026-02-11", "cash_account_id": None}),
    ("resgate: conta", "account", "post", lambda my: "/api/investments/redemptions",
     lambda x, my: {"position_id": my["position"], "amount": 50, "date": "2026-02-11", "cash_account_id": x}),
    ("provento: ativo", "asset", "post", lambda my: "/api/investment-proceeds", lambda x, my: {**PROCEED, "asset_id": x}),
    ("editar provento: ativo", "asset", "patch", lambda my: f"/api/investment-proceeds/{my['proceed']}",
     lambda x, my: {"asset_id": x}),
    ("evento: ativo", "asset", "post", lambda my: "/api/corporate-actions",
     lambda x, my: {"asset_id": x, "action_type": "SPLIT", "ex_date": "2026-05-04", "ratio_from": 1, "ratio_to": 2}),
    ("revisar: lancamento", "expense", "post", lambda my: "/api/review",
     lambda x, my: {"items": [{"table": "transactions", "id": x}]}),
    ("revisar: categoria", "category", "post", lambda my: "/api/review",
     lambda x, my: {"items": [{"table": "transactions", "id": my["expense"], "category_id": x}]}),
    ("alocacao: ativo", "asset", "put", lambda my: "/api/allocation/targets",
     lambda x, my: {"assets": {x: 100}}),
    ("Open Finance: conta", "account", "put", lambda my: f"/api/open-finance/accounts/{my['of_account']}",
     lambda x, my: {"account_id": x}),
    ("Conferencia: lancar", "bank_row", "post", lambda my: "/api/open-finance/check/record", lambda x, my: {"row_id": x}),
    ("Conferencia: confirmar", "income", "post", lambda my: "/api/open-finance/check/confirm",
     lambda x, my: {"table": "transactions", "id": x}),
    ("excluir ativos", "asset", "delete", lambda my: "/api/investments/by-assets",
     lambda x, my: {"asset_class": "STOCKS", "asset_ids": [x]}),
]


@pytest.fixture()
def two_owners(client, user, other_user):
    return build(client, user, "vitima"), build(client, other_user, "curioso")


@pytest.mark.parametrize("name, kind, method, path, body", BODIES, ids=[case[0] for case in BODIES])
def test_an_id_of_another_user_in_the_body_is_an_unknown_id(client, user, other_user, two_owners, name, kind, method, path, body):
    theirs, mine = two_owners
    ghost = str(uuid.uuid4())
    before = rows_of(user["id"])

    def send(value):
        response = getattr(client, method)(path(mine), json=body(value, mine), headers=other_user["headers"])
        return response.status_code, response.get_data(as_text=True).replace(value, "<id>")

    unknown, stolen = send(ghost), send(theirs[kind])
    assert 400 <= unknown[0] < 500, unknown
    assert stolen == unknown
    assert rows_of(user["id"]) == before
    assert cross_user_links() == []
    own = send(mine[kind])
    assert own[0] in (200, 201), own
    assert rows_of(user["id"]) == before


# Os lotes pulam o id que nao serve, com 200, e dizem quantos valeram.
BATCHES = [
    ("acertar despesas", "expense", "post", "/api/receivables/settle", lambda x: {"transaction_ids": [x]}),
    ("acertar compras", "purchase", "post", "/api/receivables/settle", lambda x: {"cc_expense_ids": [x]}),
    ("aplicar regras", "expense", "post", "/api/import-rules/apply", lambda x: {"transaction_ids": [x]}),
    ("aprovar prontos", "inbox", "post", "/api/inbox/approve-ready", lambda x: {"ids": [x]}),
]


@pytest.mark.parametrize("name, kind, method, path, body", BATCHES, ids=[case[0] for case in BATCHES])
def test_a_batch_skips_an_id_of_another_user(client, user, other_user, two_owners, name, kind, method, path, body):
    theirs, _ = two_owners
    before = rows_of(user["id"])
    answers = []
    for value in (str(uuid.uuid4()), theirs[kind]):
        response = getattr(client, method)(path, json=body(value), headers=other_user["headers"])
        answers.append((response.status_code, response.get_data(as_text=True).replace(value, "<id>")))
    assert answers[0] == answers[1]
    assert rows_of(user["id"]) == before


def test_the_ids_the_client_makes_are_per_user(client, user, other_user, two_owners):
    """client_id e source_id sao do aparelho: iguais aos da vitima, criam a linha
    de quem mandou e nunca devolvem (nem bloqueiam) a dela."""
    theirs, mine = two_owners
    shared = str(uuid.uuid4())
    bodies = [
        ("/api/transactions", lambda my: spend(client_id=shared)),
        ("/api/transfers", lambda my: {"amount": 1, "date": "2026-02-10", "account_id": my["account"],
                                       "transfer_account_id": my["second"], "client_id": shared}),
        ("/api/cc-expenses/purchases", lambda my: {
            "card_id": my["card"], "total_amount": 9, "purchase_date": "2026-02-02", "description": "L",
            "installments": 1, "category": "Outros", "client_id": shared}),
        ("/api/investments", lambda my: {**buy(cash_account_id=None), "client_id": shared}),
        ("/api/investment-proceeds", lambda my: {**PROCEED, "asset_id": my["asset"], "client_id": shared}),
        ("/api/import/commit", lambda my: import_rows({"source_id": shared}, account_id=my["account"])),
    ]
    for path, body in bodies:
        # /api/transactions e /api/transfers gravam na mesma tabela: um id por rota.
        first = client.post(path, json=body(theirs), headers=user["headers"])
        before = rows_of(user["id"])
        second = client.post(path, json=body(mine), headers=other_user["headers"])
        assert (first.status_code, second.status_code) == (201, 201), (path, first.get_json(), second.get_json())
        assert "vitima" not in second.get_data(as_text=True)
        assert rows_of(user["id"]) == before
        shared = str(uuid.uuid4())
    assert cross_user_links() == []


def test_a_foreign_rule_id_in_the_import_does_not_count_a_hit(client, user, other_user, two_owners):
    theirs, mine = two_owners
    before = rows_of(user["id"])
    response = client.post(
        "/api/import/commit", json=import_rows({"rule_id": theirs["rule"]}, account_id=mine["account"]),
        headers=other_user["headers"],
    )
    assert response.get_json() == {"created": 1, "skipped": 0}
    assert rows_of(user["id"]) == before


@pytest.mark.parametrize("draft", [
    {"entry_type": "EXPENSE", "account_id": "account"},
    {"entry_type": "EXPENSE", "category_id": "category"},
    {"entry_type": "CARD", "card_id": "card"},
    {"entry_type": "TRANSFER", "transfer_account_id": "second"},
])
def test_a_draft_does_not_take_an_id_of_another_user(client, user, other_user, two_owners, draft):
    theirs, mine = two_owners
    item = client.get(f"/api/inbox/{mine['inbox']}", headers=other_user["headers"]).get_json()
    key = next(name for name in draft if name.endswith("_id"))
    before = rows_of(user["id"])

    def send(method, path, value):
        response = getattr(client, method)(
            path, json={**draft, key: value, "version": item["version"]}, headers=other_user["headers"],
        )
        return response.status_code, response.get_data(as_text=True)

    for method, path in (("patch", f"/api/inbox/{item['id']}"), ("post", f"/api/inbox/{item['id']}/approve")):
        unknown = send(method, path, str(uuid.uuid4()))
        assert unknown[0] == 400, unknown
        assert send(method, path, theirs[draft[key]]) == unknown
    assert send("patch", f"/api/inbox/{item['id']}", mine[draft[key]])[0] == 200
    assert rows_of(user["id"]) == before
    assert cross_user_links() == []


# Os filtros por id de toda leitura; uma rota nova com um destes nomes entra sozinha.
QUERY_IDS = {
    "account_id": "account", "transfer_account_id": "second", "card_id": "card", "category_id": "category",
    "asset_id": "asset", "id": "purchase", "budget_id": "category", "income_id": "income",
}


def test_an_id_of_another_user_in_the_query_of_every_read_is_an_unknown_id(
    app_module, client, other_user, two_owners, monkeypatch,
):
    theirs, _ = two_owners
    ghost = str(uuid.uuid4())

    # Sem rede nenhuma: com o Yahoo no ar, a primeira leitura traz "yfinance" e a segunda "cache".
    def offline(*_args, **_kwargs):
        raise OSError("sem rede no teste")

    monkeypatch.setattr(importlib.import_module("gov_http"), "get", offline)
    monkeypatch.setattr("urllib.request.urlopen", offline)
    monkeypatch.setattr(importlib.import_module("services.prices"), "yf", None)
    # O healthcheck das integracoes vai a rede; o status do banco nao e de um usuario.
    skipped = {"/api/health/integrations", "/api/database/status", "/api/health"}
    rules = sorted(
        rule.rule for rule in app_module.app.url_map.iter_rules()
        if "GET" in rule.methods and "<" not in rule.rule and rule.rule.startswith("/api/") and rule.rule not in skipped
    )
    assert len(rules) > 30
    for rule in rules:
        for key, kind in QUERY_IDS.items():
            answers = [
                client.get(rule, query_string={key: value}, headers=other_user["headers"])
                for value in (ghost, theirs[kind])
            ]
            assert answers[0].status_code == answers[1].status_code < 500, (rule, key)
            assert b"vitima" not in answers[1].data, (rule, key)
            if answers[0].is_json:
                # A posicao materializada leva a hora da propria leitura.
                texts = [re.sub(r'"updated_at":"[^"]*"', "", answer.get_data(as_text=True)).replace(value, "<id>")
                         for answer, value in zip(answers, (ghost, theirs[kind]))]
                assert texts[0] == texts[1], (rule, key)
