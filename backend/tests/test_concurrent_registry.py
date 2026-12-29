"""Contas, categorias e recorrencias com dois pedidos ao mesmo tempo (`race_world.interleave()`)."""

import pytest

from finance_world import World
from race_world import Races


@pytest.fixture()
def world(client, user):
    return World(client, user)


@pytest.fixture()
def races(app_module, monkeypatch, user):
    return Races(app_module.app, monkeypatch, user["headers"])


def active_accounts(world):
    return {row["name"]: row["is_default"] for row in world.get("/api/accounts")}


def test_archiving_the_last_two_accounts_at_once_keeps_one(world, races):
    first, second = world.account("Banco"), world.account("Outro")
    main = next(row for row in world.get("/api/accounts") if row["name"] == "Conta Principal")
    world.archive_account(main)
    late, done = races.interleave(("delete", f"/api/accounts/{first['id']}"), ("delete", f"/api/accounts/{second['id']}"))
    # Era 200 e 200: nenhuma conta ativa, e o lancamento novo caia numa arquivada.
    assert (late.status_code, done.status_code) == (409, 200)
    assert active_accounts(world) == {"Banco": True}


@pytest.mark.parametrize("change", ["arquivar", "corretora"])
def test_the_default_account_is_never_archived_or_the_broker(world, races, change):
    bank = world.account("Banco")
    world.account("Outro")
    path = f"/api/accounts/{bank['id']}"
    other = ("delete", path) if change == "arquivar" else ("patch", path, {"type": "BROKERAGE"})
    late, done = races.interleave(("patch", path, {"is_default": True}), other)
    assert (late.status_code, done.status_code) == (400, 200)
    rows = world.get("/api/accounts?include_archived=1")
    [default] = [row for row in rows if row["is_default"]]
    assert default["name"] == "Conta Principal"


def category(world, name="Bar", **fields):
    return world.call("post", "/api/categories", json={"name": name, "kind": "EXPENSE", **fields}).get_json()


@pytest.mark.parametrize("entry", ["lancamento", "edicao", "compra"])
def test_an_entry_saved_during_a_rename_has_the_new_name(world, races, entry):
    bank, group = world.account("Banco"), category(world)
    body = {"type": "EXPENSE", "amount": 60, "account_id": bank["id"], "category_id": group["id"]}
    if entry == "lancamento":
        path, first = "/api/transactions", ("post", "/api/transactions", {**body, "date": "2026-08-21"})
    elif entry == "edicao":
        old = world.tx("EXPENSE", 60, "2026-08-21", bank)
        path, first = "/api/transactions", ("patch", f"/api/transactions/{old['id']}", {"category_id": group["id"]})
    else:
        path, first = "/api/cc-expenses", ("post", "/api/cc-expenses/purchases", {
            "card_id": world.card()["id"], "total_amount": 60, "purchase_date": "2026-08-21",
            "description": "Loja", "installments": 1, "category_id": group["id"],
        })
    races.interleave(first, ("patch", f"/api/categories/{group['id']}", {"name": "Boteco"}))
    [row] = world.get(path)
    # O nome gravado e o que Despesas por categoria agrupa: o velho virava uma fatia a parte.
    assert (row["category_id"], row["category"]) == (group["id"], "Boteco")


def test_a_category_is_not_archived_under_a_child_created_meanwhile(world, races):
    group = category(world)
    child = ("post", "/api/categories", {"name": "Filha", "kind": "EXPENSE", "parent_id": group["id"]})
    archive = ("delete", f"/api/categories/{group['id']}")
    archived, created = races.interleave(archive, child)
    assert (archived.status_code, created.status_code) == (409, 201)


def test_categories_never_reach_a_third_level(world, races):
    group, top = category(world), category(world, "Topo")
    child = ("post", "/api/categories", {"name": "Filha", "kind": "EXPENSE", "parent_id": group["id"]})
    moved = ("patch", f"/api/categories/{group['id']}", {"parent_id": top["id"]})
    late, done = races.interleave(child, moved)
    assert (late.status_code, done.status_code) == (400, 200)
