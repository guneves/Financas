"""O mesmo envio (client_id) entregue ao mesmo tempo como lancamento e como compra no cartao.

O indice unico do client_id vale por tabela: entre `transactions` e `cc_expenses` quem
recusa e a busca de cada rota, que rodava antes de a escrita abrir. Dois pedidos ao
mesmo tempo (o pendente corrigido de conta para cartao, com o primeiro envio ainda a
caminho) gravavam nos dois lados: a mesma compra saia da conta e entrava na fatura.
"""

import pytest

from finance_world import World
from race_world import Races

CLIENT_ID = "envio-0123456789"


@pytest.fixture()
def bodies(client, user):
    world = World(client, user)
    bank, other, card = world.account("Banco"), world.account("Outro"), world.card()
    in_card = {"card_id": card["id"], "purchase_date": "2026-08-21", "description": "Loja", "client_id": CLIENT_ID}
    in_account = {"amount": 60, "date": "2026-08-21", "account_id": bank["id"], "client_id": CLIENT_ID}
    return world, {
        "despesa": ("post", "/api/transactions", {**in_account, "type": "EXPENSE", "category": "Lazer"}),
        "transferencia": ("post", "/api/transfers", {**in_account, "transfer_account_id": other["id"]}),
        "compra": ("post", "/api/cc-expenses/purchases",
                   {**in_card, "total_amount": 60, "installments": 2, "category": "Lazer"}),
        "estorno": ("post", "/api/cc-expenses/refunds", {**in_card, "amount": 60}),
    }


@pytest.mark.parametrize("first, second", [
    ("despesa", "compra"), ("compra", "despesa"),
    ("despesa", "estorno"), ("estorno", "despesa"),
    ("transferencia", "compra"), ("compra", "transferencia"),
    ("transferencia", "despesa"), ("despesa", "transferencia"),
    ("compra", "estorno"), ("estorno", "compra"),
])
def test_one_delivery_at_a_time_across_the_two_tables(app_module, monkeypatch, bodies, first, second):
    world, body = bodies
    races = Races(app_module.app, monkeypatch, world.auth)
    late, winner = races.interleave(body[first], body[second])
    assert (late.status_code, winner.status_code) == (409, 201)
    in_account = world.get("/api/transactions")
    in_card = {row["kind"] for row in world.get("/api/cc-expenses")}
    assert len(in_account) + len(in_card) == 1


@pytest.mark.parametrize("kind", ["despesa", "transferencia", "compra", "estorno"])
def test_the_same_delivery_twice_at_once_answers_with_the_first(app_module, monkeypatch, bodies, kind):
    world, body = bodies
    races = Races(app_module.app, monkeypatch, world.auth)
    late, winner = races.interleave(body[kind], body[kind])
    assert (late.status_code, winner.status_code) == (200, 201)
    assert late.get_json() == winner.get_json()
