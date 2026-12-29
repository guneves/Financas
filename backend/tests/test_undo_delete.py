"""Desfazer a exclusao (060, dono 2026-12-04): POST /api/deleted/<undo_id>/restore.

O que estes testes fixam:

- o DELETE de um lancamento e o de uma compra no cartao devolvem `undo_id`;
- o Desfazer devolve as mesmas linhas, com os mesmos ids e campos, e os
  comprovantes (linha e arquivo);
- um Desfazer so vale uma vez, so para o dono e so por UNDO_SECONDS;
- vencido, a entrada sai e o arquivo do comprovante tambem; antes disso a
  varredura de orfaos do boot nao o apaga;
- se a linha ja voltou por outro caminho, 409 e nada muda.
"""

import importlib
import io
import json
import os
from datetime import date

import pytest

from finance_world import World, freeze

PDF = b"%PDF-1.4\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n"


def trash_module():
    return importlib.import_module("services.trash")


def db_module():
    return importlib.import_module("db")


@pytest.fixture()
def world(client, user):
    return World(client, user)


@pytest.fixture()
def later(monkeypatch):
    """Avanca o relogio do Desfazer: later(segundos)."""
    trash = trash_module()
    start = trash.clock()

    def advance(seconds):
        monkeypatch.setattr(trash, "clock", lambda: start + seconds)

    return advance


def create_transaction(client, auth, **overrides):
    payload = {"amount": 89.9, "date": "2026-09-10", "category": "Saúde", "description": "Farmacia", "type": "EXPENSE"}
    payload.update(overrides)
    response = client.post("/api/transactions", json=payload, headers=auth)
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()


def find(client, auth, transaction_id):
    return next((row for row in client.get("/api/transactions", headers=auth).get_json() if row["id"] == transaction_id), None)


def upload(client, auth, path):
    response = client.post(path, data={"file": (io.BytesIO(PDF), "nota.pdf")}, headers=auth, content_type="multipart/form-data")
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()


def stored_name(table, attachment_id):
    with db_module().get_db() as conn:
        return conn.execute(f"SELECT stored_name FROM {table} WHERE id = ?", (attachment_id,)).fetchone()["stored_name"]


def restore(client, auth, undo_id):
    return client.post(f"/api/deleted/{undo_id}/restore", headers=auth)


class TestTransactionUndo:
    def test_restore_brings_back_the_same_row(self, client, auth):
        created = create_transaction(client, auth)
        before = find(client, auth, created["id"])

        response = client.delete(f"/api/transactions/{created['id']}", headers=auth)
        assert response.status_code == 200
        undo_id = response.get_json()["undo_id"]
        assert find(client, auth, created["id"]) is None

        restored = restore(client, auth, undo_id)
        assert restored.status_code == 200, restored.get_data(as_text=True)
        assert restored.get_json()["restored"]["transactions"] == [created["id"]]
        assert find(client, auth, created["id"]) == before

    def test_the_balance_comes_back(self, client, auth):
        accounts_before = client.get("/api/accounts", headers=auth).get_json()
        created = create_transaction(client, auth, amount=250)
        undo_id = client.delete(f"/api/transactions/{created['id']}", headers=auth).get_json()["undo_id"]
        assert client.get("/api/accounts", headers=auth).get_json() == accounts_before

        restore(client, auth, undo_id)
        after = {item["id"]: item for item in client.get("/api/accounts", headers=auth).get_json()}
        changed = [item for item in accounts_before if after[item["id"]] != item]
        assert len(changed) == 1

    def test_an_undo_works_once(self, client, auth):
        created = create_transaction(client, auth)
        undo_id = client.delete(f"/api/transactions/{created['id']}", headers=auth).get_json()["undo_id"]
        assert restore(client, auth, undo_id).status_code == 200
        assert restore(client, auth, undo_id).status_code == 404

    def test_another_user_cannot_restore(self, client, auth, other_user):
        created = create_transaction(client, auth)
        undo_id = client.delete(f"/api/transactions/{created['id']}", headers=auth).get_json()["undo_id"]
        assert restore(client, other_user["headers"], undo_id).status_code == 404
        assert find(client, auth, created["id"]) is None
        assert restore(client, auth, undo_id).status_code == 200

    def test_an_expired_undo_is_404(self, client, auth, later):
        created = create_transaction(client, auth)
        undo_id = client.delete(f"/api/transactions/{created['id']}", headers=auth).get_json()["undo_id"]
        later(trash_module().UNDO_SECONDS + 1)
        assert restore(client, auth, undo_id).status_code == 404
        assert find(client, auth, created["id"]) is None

    def test_a_row_back_by_another_path_is_409_and_nothing_changes(self, client, auth):
        created = create_transaction(client, auth)
        undo_id = client.delete(f"/api/transactions/{created['id']}", headers=auth).get_json()["undo_id"]
        # Outra fonte trouxe a mesma linha de volta (mesmo id) antes do Desfazer.
        with db_module().get_db() as conn:
            payload = conn.execute("SELECT payload FROM deleted_items WHERE id = ?", (undo_id,)).fetchone()["payload"]
            row = json.loads(payload)["transactions"][0]
            columns = list(row)
            conn.execute(
                f"INSERT INTO transactions ({', '.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                [row[name] for name in columns],
            )
        assert restore(client, auth, undo_id).status_code == 409
        assert len([row for row in client.get("/api/transactions", headers=auth).get_json() if row["id"] == created["id"]]) == 1
        # Nada mudou: a entrada continua la.
        with db_module().get_db() as conn:
            assert conn.execute("SELECT 1 FROM deleted_items WHERE id = ?", (undo_id,)).fetchone() is not None


class TestReceipts:
    def test_the_receipt_comes_back_with_its_file(self, client, auth, user):
        created = create_transaction(client, auth)
        attachment = upload(client, auth, f"/api/transactions/{created['id']}/attachments")
        path = importlib.import_module("services.attachments").attachment_path(
            user["id"], stored_name("transaction_attachments", attachment["id"]),
        )
        undo_id = client.delete(f"/api/transactions/{created['id']}", headers=auth).get_json()["undo_id"]
        assert os.path.exists(path)

        assert restore(client, auth, undo_id).status_code == 200
        listed = client.get(f"/api/transactions/{created['id']}/attachments", headers=auth).get_json()
        assert [item["id"] for item in listed] == [attachment["id"]]
        file_response = client.get(
            f"/api/transactions/{created['id']}/attachments/{attachment['id']}/file", headers=auth,
        )
        assert file_response.status_code == 200 and file_response.data == PDF

    def test_the_boot_sweep_keeps_a_trashed_receipt(self, client, auth, user):
        created = create_transaction(client, auth)
        attachment = upload(client, auth, f"/api/transactions/{created['id']}/attachments")
        path = importlib.import_module("services.attachments").attachment_path(
            user["id"], stored_name("transaction_attachments", attachment["id"]),
        )
        client.delete(f"/api/transactions/{created['id']}", headers=auth)
        importlib.import_module("services.attachments").prune_orphan_attachment_files(min_age_seconds=0)
        assert os.path.exists(path)

    def test_an_expired_entry_takes_its_file(self, client, auth, user, later):
        created = create_transaction(client, auth)
        attachment = upload(client, auth, f"/api/transactions/{created['id']}/attachments")
        path = importlib.import_module("services.attachments").attachment_path(
            user["id"], stored_name("transaction_attachments", attachment["id"]),
        )
        undo_id = client.delete(f"/api/transactions/{created['id']}", headers=auth).get_json()["undo_id"]
        later(trash_module().UNDO_SECONDS + 1)
        trash_module().purge_all_expired()
        assert not os.path.exists(path)
        with db_module().get_db() as conn:
            assert conn.execute("SELECT 1 FROM deleted_items WHERE id = ?", (undo_id,)).fetchone() is None


class TestCardPurchaseUndo:
    def test_all_open_installments_come_back(self, world, monkeypatch):
        freeze(monkeypatch, date(2026, 10, 20))
        card = world.card()
        installments = world.purchase(card, 300, "2026-10-10", "TV", installments=3)
        before = sorted((row["id"], row["amount"], row["invoice_month"]) for row in world.get("/api/cc-expenses"))

        body = world.call("delete", f"/api/cc-expenses/purchases/{installments[0]['id']}").get_json()
        assert world.get("/api/cc-expenses") == []

        response = world.call("post", f"/api/deleted/{body['undo_id']}/restore").get_json()
        assert sorted(response["restored"]["cc_expenses"]) == sorted(row["id"] for row in installments)
        after = sorted((row["id"], row["amount"], row["invoice_month"]) for row in world.get("/api/cc-expenses"))
        assert after == before

    def test_a_purchase_of_a_deleted_card_says_why_it_does_not_come_back(self, world, monkeypatch):
        freeze(monkeypatch, date(2026, 10, 20))
        card = world.card()
        row = world.purchase(card, 50, "2026-10-10", "Livro")[0]
        undo_id = world.call("delete", f"/api/cc-expenses/purchases/{row['id']}").get_json()["undo_id"]
        world.call("delete", f"/api/credit-cards/{card['id']}")

        response = world.client.post(f"/api/deleted/{undo_id}/restore", headers=world.auth)
        assert response.status_code == 409
        assert "cartão dessa compra foi excluído" in response.get_json()["error"]

    def test_a_debit_purchase_comes_back_without_the_deleted_card(self, world):
        account = world.account("Banco", "CHECKING")
        card = world.client.post("/api/credit-cards", headers=world.auth, json={
            "name": "Debito", "due_day": 10, "closing_day": 3, "debit_account_id": account["id"],
        }).get_json()
        created = world.client.post("/api/transactions", headers=world.auth, json={
            "account_id": account["id"], "card_id": card["id"], "amount": 20, "date": "2026-10-10",
            "category": "Mercado", "type": "EXPENSE",
        }).get_json()
        undo_id = world.call("delete", f"/api/transactions/{created['id']}").get_json()["undo_id"]
        world.call("delete", f"/api/credit-cards/{card['id']}")

        world.call("post", f"/api/deleted/{undo_id}/restore")
        row = next(row for row in world.get("/api/transactions") if row["id"] == created["id"])
        assert row == {**row, "amount": 20, "account_id": account["id"], "card_id": None}
