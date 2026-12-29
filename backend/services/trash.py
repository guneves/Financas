"""Desfazer a exclusao (060, dono 2026-12-04).

O DELETE de um lancamento (`transactions`) ou de uma compra no cartao
(`cc_expenses`) guarda antes as linhas que saem, e as dos comprovantes, em
`deleted_items`. Por `UNDO_SECONDS` o "Desfazer" as devolve com os mesmos ids:
o que apontava para elas (aviso do celular, decisao automatica, Pluggy) volta a
valer sem remendo. Depois disso a entrada expira e os arquivos dos comprovantes
saem do disco.

Os arquivos ficam no disco enquanto a entrada vive; `prune_orphan_attachment_files`
(services/attachments.py) os conta como conhecidos lendo `deleted_items`.
"""

import json
import sqlite3
import time
import uuid

from db import get_db
from services.attachments import remove_attachment_files
from services.sharing import link_income, linked_others_cents, relink_incomes

# Quanto tempo o "Desfazer" vale (o aviso some antes; a folga cobre a rede lenta).
UNDO_SECONDS = 600

# Pai antes do filho: o comprovante referencia a linha (ON DELETE CASCADE).
RESTORE_ORDER = ("transactions", "transaction_attachments", "cc_expenses", "cc_expense_attachments")
LINKED_INCOMES = "linked_incomes"
PAID_BY_INCOMES = "paid_by_incomes"
INCOME_SHARE_COLUMNS = ("share_mode", "share_others_amount", "share_person", "share_settled_at")
ATTACHMENT_TABLES = ("transaction_attachments", "cc_expense_attachments")

# O relogio do Desfazer; os testes trocam.
clock = time.time


class UndoExpired(LookupError):
    """Nao ha o que desfazer: a entrada nao existe, e de outro usuario ou expirou."""


class UndoConflict(Exception):
    """A linha ja existe de novo (outra fonte a trouxe de volta), ou o cartao dela saiu."""


def stash(conn, current_user_id, kind, tables):
    """Guarda as linhas que vao sair: `tables` = {tabela: [linhas sqlite3.Row]}.
    Chame antes do DELETE, na mesma transacao. Devolve o id do Desfazer."""
    payload = {}
    for table, rows in tables.items():
        if table not in RESTORE_ORDER:
            raise ValueError(f"Tabela fora do Desfazer: {table}")
        if rows:
            payload[table] = [dict(row) for row in rows]
    # Quanto cada receita pagou de A receber (053), em centavos: a volta so refaz a
    # divisao dela se isto mudou, e a que o dono ajustou a mao volta como estava.
    linked = {
        row["id"]: linked_others_cents(conn, current_user_id, row["id"])
        for row in payload.get("transactions", []) if row["type"] == "INCOME"
    }
    if any(linked.values()):
        payload[LINKED_INCOMES] = linked
    # O outro lado: a receita que pagou o que sai agora, com a divisao de antes
    # (a exclusao a refaz), para a volta do item devolver a que o dono ajustou.
    payers = _paying_incomes(conn, current_user_id, payload)
    if payers:
        payload[PAID_BY_INCOMES] = payers
    undo_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO deleted_items (id, user_id, kind, payload, deleted_at) VALUES (?, ?, ?, ?, ?)",
        (undo_id, current_user_id, kind, json.dumps(payload, ensure_ascii=False), clock()),
    )
    return undo_id


def _paying_incomes(conn, current_user_id, payload):
    """{receita: o valor, a divisao e quanto ela pagou de A receber} das que pagaram
    as linhas de `payload`."""
    ids = {
        row["share_paid_by"] for table in ("transactions", "cc_expenses")
        for row in payload.get(table, []) if row["share_paid_by"]
    }
    found = {}
    for income_id in ids:
        income = conn.execute(
            f"SELECT amount, {', '.join(INCOME_SHARE_COLUMNS)} FROM transactions WHERE id = ? AND user_id = ?",
            (income_id, current_user_id),
        ).fetchone()
        if income:
            found[income_id] = {**dict(income), "linked": linked_others_cents(conn, current_user_id, income_id)}
    return found


def _restore_paying_incomes(conn, current_user_id, payers):
    """Com o item de volta, a receita que o pagou fica com a divisao que tinha; se o
    valor dela ou o que ela paga mudou nesse meio, vale a refeita (relink_incomes)."""
    for income_id, before in payers.items():
        if linked_others_cents(conn, current_user_id, income_id) != before["linked"]:
            continue
        conn.execute(
            f"UPDATE transactions SET {', '.join(f'{name} = ?' for name in INCOME_SHARE_COLUMNS)}"
            " WHERE id = ? AND user_id = ? AND amount = ? AND type = 'INCOME'",
            (*(before[name] for name in INCOME_SHARE_COLUMNS), income_id, current_user_id, before["amount"]),
        )


def _columns(conn, table):
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def restore(conn, current_user_id, undo_id):
    """Devolve as linhas guardadas, com os mesmos ids, e apaga a entrada.
    Levanta UndoExpired (nada a desfazer) ou UndoConflict (a linha ja voltou)."""
    row = conn.execute(
        "SELECT kind, payload, deleted_at FROM deleted_items WHERE id = ? AND user_id = ?",
        (undo_id, current_user_id),
    ).fetchone()
    if not row or clock() - row["deleted_at"] > UNDO_SECONDS:
        raise UndoExpired("Não dá mais para desfazer.")
    payload = json.loads(row["payload"])
    restored = {}
    for table in RESTORE_ORDER:
        rows = payload.get(table) or []
        if not rows:
            continue
        known = _columns(conn, table)
        for item in rows:
            if item.get("user_id") != current_user_id:
                raise UndoExpired("Não dá mais para desfazer.")
            if item.get("card_id") and not conn.execute(
                "SELECT 1 FROM credit_cards WHERE id = ? AND user_id = ?", (item["card_id"], current_user_id),
            ).fetchone():
                # O cartao, ja sem compras, foi excluido nesse meio. A compra no debito
                # so perde o cartao, como as que ficaram; a da fatura nao tem onde voltar.
                if table == "cc_expenses":
                    raise UndoConflict("O cartão dessa compra foi excluído: não dá para trazê-la de volta.")
                item["card_id"] = None
            exists = conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (item["id"],)).fetchone()
            if exists:
                raise UndoConflict("Esse lançamento já voltou por outro caminho.")
            columns = [name for name in item if name in known]
            placeholders = ",".join("?" for _ in columns)
            try:
                conn.execute(
                    f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
                    [item[name] for name in columns],
                )
            except sqlite3.IntegrityError as exc:  # a chave de origem (source_type/source_id) ja voltou
                raise UndoConflict("Esse lançamento já voltou por outro caminho.") from exc
        restored[table] = [item["id"] for item in rows]
        if table not in ATTACHMENT_TABLES:
            relink_incomes(conn, current_user_id, rows)
    _restore_paying_incomes(conn, current_user_id, payload.get(PAID_BY_INCOMES) or {})
    # Os itens que a receita pagou podem ter mudado enquanto ela estava fora
    # (desmarcados, apagados, de volta): a parte dos outros e a de agora.
    linked = payload.get(LINKED_INCOMES) or {}
    for item in payload.get("transactions") or []:
        if item["type"] == "INCOME" and linked_others_cents(conn, current_user_id, item["id"]) != linked.get(item["id"], 0):
            link_income(conn, current_user_id, item["id"])
    conn.execute("DELETE FROM deleted_items WHERE id = ? AND user_id = ?", (undo_id, current_user_id))
    return {"kind": row["kind"], "restored": restored}


def _stored_names(payload):
    names = []
    for table in ATTACHMENT_TABLES:
        names.extend(item["stored_name"] for item in payload.get(table) or [] if item.get("stored_name"))
    return names


def purge_expired(conn, current_user_id=None):
    """Tira as entradas vencidas (de um usuario ou de todos) e devolve
    {user_id: [stored_name]}: os arquivos a apagar DEPOIS do commit."""
    cutoff = clock() - UNDO_SECONDS
    params = [cutoff]
    sql = "SELECT id, user_id, payload FROM deleted_items WHERE deleted_at < ?"
    if current_user_id is not None:
        sql += " AND user_id = ?"
        params.append(current_user_id)
    files = {}
    for row in conn.execute(sql, params).fetchall():
        names = _stored_names(json.loads(row["payload"]))
        if names:
            files.setdefault(row["user_id"], []).extend(names)
        conn.execute("DELETE FROM deleted_items WHERE id = ?", (row["id"],))
    return files


def purge_all_expired():
    """No boot: tira as entradas vencidas de todos e apaga os arquivos delas."""
    with get_db() as conn:
        files = purge_expired(conn)
    remove_purged_files(files)


def remove_purged_files(files):
    """Apaga do disco os arquivos que `purge_expired` devolveu (depois do commit)."""
    for user_id, names in files.items():
        remove_attachment_files(user_id, names)
