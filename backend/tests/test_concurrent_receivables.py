"""A receber com dois pedidos ao mesmo tempo (`race_world.interleave()`).

Marcar que a pessoa pagou liga o item a uma receita, e a parte dos outros sai dessa
receita. A ligacao que valia antes era lida antes de abrir a escrita: outra aba no
meio deixava a receita abatida por um item que ela nao paga (o Resumo do mes perdia
essa receita para sempre). O que vale sempre: a parte dos outros da receita e a soma
dos itens ligados a ela.
"""

import pytest

from finance_world import World
from race_world import Races

SHARE = {"share_mode": "SPLIT", "share_others_amount": 30, "share_person": "Ana"}


@pytest.fixture()
def world(client, user):
    return World(client, user)


@pytest.fixture()
def races(app_module, monkeypatch, user):
    return Races(app_module.app, monkeypatch, user["headers"])


@pytest.fixture()
def bank(world):
    return world.account("Banco")


@pytest.fixture()
def dinner(world, bank):
    return world.tx("EXPENSE", 100, "2026-08-20", bank, **SHARE)


@pytest.fixture()
def pix(world, bank):
    return world.tx("INCOME", 200, "2026-08-22", bank, description="Pix 1")


def settle(item, income=None, key="transaction_ids", settled=True):
    body = {key: [item["id"]], "settled": settled}
    return ("post", "/api/receivables/settle", {**body, "income_id": income["id"]} if income else body)


def others_of(world, income):
    row = next(row for row in world.get("/api/transactions") if row["id"] == income["id"])
    return row["share_others_amount"] or 0


def test_received_twice_at_once_takes_from_one_income_only(world, races, bank, dinner, pix):
    second_pix = world.tx("INCOME", 300, "2026-08-22", bank, description="Pix 2")
    races.interleave(settle(dinner, pix), settle(dinner, second_pix))
    assert (others_of(world, pix), others_of(world, second_pix)) == (30, 0)  # era 30 e 30


def test_unmarking_gives_back_the_income_linked_meanwhile(world, races, dinner, pix):
    races.interleave(settle(dinner, settled=False), settle(dinner, pix))
    assert others_of(world, pix) == 0


@pytest.mark.parametrize("change, expected", [
    ({**SHARE, "share_others_amount": 60}, 60), ({"share_mode": None}, 0), ({"amount": 50}, 30),
])
def test_splitting_while_it_is_received_moves_the_income_too(world, races, dinner, pix, change, expected):
    path = f"/api/transactions/{dinner['id']}"
    edited, settled = races.interleave(("patch", path, change), settle(dinner, pix))
    assert (edited.status_code, settled.status_code) == (200, 200)
    assert others_of(world, pix) == expected


def test_deleting_while_it_is_received_gives_the_income_back(world, races, dinner, pix):
    races.interleave(("delete", f"/api/transactions/{dinner['id']}"), settle(dinner, pix))
    assert others_of(world, pix) == 0


def test_splitting_a_card_purchase_while_it_is_received_moves_the_income_too(world, races, pix):
    [line] = world.purchase(world.card(), 100, "2026-08-20")
    path = f"/api/cc-expenses/{line['id']}/share"
    world.call("patch", path, json=SHARE)
    races.interleave(
        ("patch", path, {**SHARE, "share_others_amount": 50}), settle(line, pix, key="cc_expense_ids"),
    )
    assert others_of(world, pix) == 50  # era 30


def test_received_with_an_income_deleted_meanwhile_is_refused(world, races, dinner, pix):
    settled, deleted = races.interleave(settle(dinner, pix), ("delete", f"/api/transactions/{pix['id']}"))
    assert (settled.status_code, deleted.status_code) == (400, 200)
    [item] = world.get("/api/receivables")  # era marcado como pago por uma receita que nao existe
    assert item["settled_at"] is None
