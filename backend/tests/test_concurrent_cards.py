"""Cartao e fatura com dois pedidos ao mesmo tempo (`race_world.interleave()`).

Pagar ja abria a escrita antes de ler (test_invoice_payment_race.py); quem mexe nos
itens da fatura ou no cartao, nao: a compra entrava na fatura que acabava de ser
paga, os itens saiam de baixo do pagamento e o cartao sumia levando uma compra nova.
"""

from datetime import date

import pytest

from finance_world import World, freeze
from race_world import Races


@pytest.fixture()
def world(client, user):
    return World(client, user)


@pytest.fixture()
def races(app_module, monkeypatch, user):
    return Races(app_module.app, monkeypatch, user["headers"])


@pytest.fixture()
def clock(app_module, monkeypatch):
    return freeze(monkeypatch, date(2026, 9, 1))


@pytest.fixture()
def closed(world, clock):
    """Um cartao com a fatura 09/2026 fechada, de 100, e o pedido que a paga."""
    bank, card = world.account("Banco", initial=1000), world.card()
    [line] = world.purchase(card, 100, "2026-08-20")
    clock.set("2026-09-05")
    pay = ("post", "/api/cc-expenses/pay-invoice", {
        "card_id": card["id"], "invoice_month": 9, "invoice_year": 2026, "account_id": bank["id"],
    })
    return card, line, pay


def new_purchase(card):
    return ("post", "/api/cc-expenses/purchases", {
        "card_id": card["id"], "total_amount": 60, "purchase_date": "2026-08-21", "description": "Nova",
        "installments": 2, "category": "Lazer",
    })


def paid_amounts(world):
    return [row["amount"] for row in world.get("/api/transactions")]


def test_lines_paid_meanwhile_are_not_deleted(world, races, closed):
    _card, line, pay = closed
    removed, paid = races.interleave(("delete", "/api/cc-expenses", {"ids": [line["id"]]}), pay)
    assert (removed.status_code, paid.status_code) == (409, 201)
    # Era 200: o pagamento de 100 ficava no Extrato sem nenhum item.
    assert [(row["amount"], row["status"]) for row in world.get("/api/cc-expenses")] == [(100, "PAID")]
    assert paid_amounts(world) == [100]


def test_deleting_a_purchase_paid_meanwhile_does_not_say_deleted(world, races, closed):
    _card, line, pay = closed
    removed, paid = races.interleave(("delete", f"/api/cc-expenses/purchases/{line['id']}"), pay)
    assert (removed.status_code, paid.status_code) == (409, 201)  # era 200, "1 excluida"
    assert [row["status"] for row in world.get("/api/cc-expenses")] == ["PAID"]


@pytest.mark.parametrize("kind", ["compra", "estorno"])
def test_a_new_line_never_lands_in_the_invoice_paid_meanwhile(world, races, closed, kind):
    card, _line, pay = closed
    create = new_purchase(card) if kind == "compra" else ("post", "/api/cc-expenses/refunds", {
        "card_id": card["id"], "amount": 60, "purchase_date": "2026-08-21", "description": "Nova",
    })
    created, paid = races.interleave(create, pay)
    assert (created.status_code, paid.status_code) == (201, 201)
    new = [row for row in world.get("/api/cc-expenses") if row["description"] == "Nova"]
    assert min(row["invoice_month"] for row in new) == 10  # era 9: em aberto numa fatura ja paga
    assert paid_amounts(world) == [100]


def test_deleting_the_card_does_not_take_a_purchase_made_meanwhile(world, races, clock):
    card = world.card()
    deleted, created = races.interleave(("delete", f"/api/credit-cards/{card['id']}"), new_purchase(card))
    assert (deleted.status_code, created.status_code) == (409, 201)
    # Era 200: o cartao "sem historico" era apagado e a compra ia junto (CASCADE).
    assert sum(row["amount"] for row in world.get("/api/cc-expenses")) == 60


@pytest.mark.parametrize("change", ["excluir", "tirar o credito"])
def test_a_purchase_is_refused_when_the_card_stops_taking_it_meanwhile(world, races, closed, change):
    card, _line, pay = closed
    world.call(pay[0], pay[1], json=pay[2])
    path = f"/api/credit-cards/{card['id']}"
    debit = {"credit_enabled": False, "debit_account_id": pay[2]["account_id"]}
    stop = ("delete", path) if change == "excluir" else ("patch", path, debit)
    created, stopped = races.interleave(new_purchase(card), stop)
    assert (created.status_code, stopped.status_code) == (400, 200)
    assert [row["status"] for row in world.get("/api/cc-expenses")] == ["PAID"]


def test_credit_is_not_turned_off_under_a_purchase_made_meanwhile(world, races, clock):
    bank, card = world.account("Banco"), world.card()
    change = ("patch", f"/api/credit-cards/{card['id']}", {"credit_enabled": False, "debit_account_id": bank["id"]})
    changed, created = races.interleave(change, new_purchase(card))
    assert (changed.status_code, created.status_code) == (409, 201)


def test_editing_a_purchase_deleted_meanwhile_is_a_404(world, races, clock):
    [line] = world.purchase(world.card(), 100, "2026-08-20")
    path = f"/api/cc-expenses/purchases/{line['id']}"
    edited, deleted = races.interleave(("patch", path, {"description": "Outra"}), ("delete", path))
    assert (edited.status_code, deleted.status_code) == (404, 200)


def test_the_autopay_does_not_repay_the_invoice_undone_meanwhile(world, races, clock):
    bank = world.account("Banco", initial=1000)
    card = world.card(autopay_account_id=bank["id"])
    world.purchase(card, 100, "2026-08-20")
    clock.set("2026-09-05")
    payment = world.pay(card, 9, 2026, bank)["transaction"]
    clock.set("2026-09-10")  # o dia do vencimento: toda leitura confere o debito automatico
    # A leitura ja viu que nenhum pagamento foi desfeito; o dono desfaz este; so entao
    # ela procura as faturas em aberto. Era pago de novo na hora, sozinho.
    read, undone = races.interleave(
        ("get", "/api/accounts"), ("delete", f"/api/cc-expenses/payments/{payment['id']}"),
        at="SELECT DISTINCT invoice_month",
    )
    assert (read.status_code, undone.status_code) == (200, 200)
    assert world.get("/api/transactions") == []
    assert [row["status"] for row in world.get("/api/cc-expenses")] == ["OPEN"]
