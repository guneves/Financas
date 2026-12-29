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
