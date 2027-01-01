"""Duas abas (ou a web e o celular) no mesmo lancamento ao mesmo tempo.

Editar e excluir liam a linha e so depois abriam a escrita: o que a outra aba
gravava nesse meio era ignorado. `race_world.interleave()` poe o segundo pedido
exatamente ali; as duas ordens possiveis (um antes, o outro depois) sao aceitas,
uma mistura das duas nunca.
"""

import pytest

from finance_world import World
from race_world import Races


@pytest.fixture()
def world(client, user):
    return World(client, user)


@pytest.fixture()
def races(app_module, monkeypatch, user):
    return Races(app_module.app, monkeypatch, user["headers"])


def test_editing_an_entry_deleted_meanwhile_is_a_404(world, races):
    entry = world.tx("EXPENSE", 50, "2026-08-20", world.account("Banco"))
    path = f"/api/transactions/{entry['id']}"
    edited, deleted = races.interleave(("patch", path, {"amount": 70}), ("delete", path))
    # Era 200 com o corpo `null`: a tela dizia "salvo" para uma linha que nao existe.
    assert (edited.status_code, deleted.status_code) == (404, 200)
    assert world.get("/api/transactions") == []


def test_turning_a_deleted_entry_into_a_transfer_is_a_404(world, races):
    bank, other = world.account("Banco"), world.account("Outro")
    entry = world.tx("EXPENSE", 50, "2026-08-20", bank)
    path = f"/api/transactions/{entry['id']}"
    body = {"type": "TRANSFER", "account_id": bank["id"], "transfer_account_id": other["id"]}
    edited, _ = races.interleave(("patch", path, body), ("delete", path))
    assert edited.status_code == 404  # era 500


def test_the_others_share_never_passes_the_value_edited_meanwhile(world, races):
    entry = world.tx("EXPENSE", 100, "2026-08-20", world.account("Banco"))
    path = f"/api/transactions/{entry['id']}"
    split = {"share_mode": "SPLIT", "share_others_amount": 50, "share_person": "Ana"}
    lowered, shared = races.interleave(("patch", path, {"amount": 30}), ("patch", path, split))
    assert (lowered.status_code, shared.status_code) == (400, 200)
    [row] = world.get("/api/transactions")
    assert (row["amount"], row["share_others_amount"]) == (100, 50)  # era 30 com 50 dos outros


def test_undo_brings_back_the_value_edited_during_the_delete(world, races):
    entry = world.tx("EXPENSE", 50, "2026-08-20", world.account("Banco"))
    path = f"/api/transactions/{entry['id']}"
    deleted, edited = races.interleave(("delete", path), ("patch", path, {"amount": 80}))
    assert (deleted.status_code, edited.status_code) == (200, 200)
    world.call("post", f"/api/deleted/{deleted.get_json()['undo_id']}/restore")
    assert [row["amount"] for row in world.get("/api/transactions")] == [80]  # voltava 50


def test_two_undos_at_once_bring_the_entry_back_once(world, races):
    entry = world.tx("EXPENSE", 50, "2026-08-20", world.account("Banco"))
    undo_id = world.call("delete", f"/api/transactions/{entry['id']}").get_json()["undo_id"]
    undo = ("post", f"/api/deleted/{undo_id}/restore")
    first, second = races.interleave(undo, undo)
    assert (first.status_code, second.status_code) == (404, 200)
    assert [row["id"] for row in world.get("/api/transactions")] == [entry["id"]]
