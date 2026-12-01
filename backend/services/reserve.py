"""A Reserva (059, dono 2026-11-30): o dinheiro guardado, nao investido.

O dono guarda a reserva de emergencia (ou para uma compra) no Tesouro Reserva do
Banco do Brasil. Esse dinheiro nao e investimento nem saldo para gastar:

- fica numa conta marcada `is_reserve` (Ajustes > Contas, tipo "Reserva"), fora
  do "Saldo em conta" e dos aportes; o Inicio a mostra a parte (services/home.py);
- a aplicacao e o resgate que o banco manda pela Pluggy ("TES RESERV COMP",
  "TESOURO RESERVA", de qualquer categoria) viram uma TRANSFER entre o banco e a
  Reserva (`BANK_RESERVE`), nunca aporte/resgate (`BANK_INVESTMENT`), despesa ou
  receita. Sem conta Reserva ativa, a primeira movimentacao cria "Tesouro Reserva";
- a posicao do Tesouro Reserva na Pluggy nunca entra na carteira
  (services/open_finance_investments.py).

So o que e de RESERVE_SINCE em diante: o Tesouro Reserva vendido na BTG em
2026-10-21 ja e historia (um resgate que voltou ao saldo), e a reserva comeca
com os R$ 1.400 que o dono aplicou no BB em novembro.

Idempotente: o lancamento leva `source_id` = o id da transacao na Pluggy.
"""

import re

from db import encode_metadata, new_id, utc_timestamp
from money import rounded_money
from open_finance_categories import plain_text
from services.recorded_snapshot import refresh_snapshots
from source_types import (
    BANK_INVESTMENT_SOURCE_TYPE,
    BANK_RESERVE_SOURCE_TYPE,
    BROKER_STATEMENT_SOURCE_TYPE,
    OPEN_FINANCE_SOURCE_TYPE,
)
from validators import ValidationError

# O que identifica uma movimentacao da Reserva no texto do banco (minusculas,
# sem acento, como plain_text() deixa). Outro produto de reserva (uma caixinha,
# um CDB de liquidez diaria) entra aqui, e so aqui.
RESERVE_PATTERNS = (
    r"\btes(ouro)?\s*reserv",  # "TES RESERV COMP/VEND" (BB, BTG), "Tesouro Reserva"
)
RESERVE_TEXT = re.compile("|".join(f"(?:{pattern})" for pattern in RESERVE_PATTERNS))
# A partir de quando a regra vale (a data da linha do banco).
RESERVE_SINCE = "2026-11-01"
RESERVE_ACCOUNT_NAME = "Tesouro Reserva"
RESERVE_INSTITUTION = "Banco do Brasil"
TRANSFER_CATEGORY = "Transferencia"
ID_PREFIX = "reserve:"
BROKERAGE_ACCOUNT_TYPE = "BROKERAGE"
# O lancamento que a Pluggy gravou antes desta regra: vira a transferencia, no lugar.
CONVERTIBLE_SOURCE_TYPES = (OPEN_FINANCE_SOURCE_TYPE, BANK_INVESTMENT_SOURCE_TYPE, BROKER_STATEMENT_SOURCE_TYPE)


def validate_reserve(account_type, currency):
    """A Reserva e uma conta em reais fora da carteira."""
    if account_type == BROKERAGE_ACCOUNT_TYPE:
        raise ValidationError("A conta da carteira (Corretora) nao pode ser a Reserva.")
    if str(currency or "BRL").upper() != "BRL":
        raise ValidationError("A Reserva e em reais.")


def is_reserve_text(text):
    return bool(RESERVE_TEXT.search(plain_text(text)))


def is_reserve_row(row):
    """Uma linha da Pluggy que e aplicacao ou resgate do Tesouro Reserva."""
    return str(row["date"] or "")[:10] >= RESERVE_SINCE and is_reserve_text(row["description"])


def is_reserve_account(conn, current_user_id, account_id):
    row = conn.execute(
        "SELECT is_reserve FROM accounts WHERE id = ? AND user_id = ?", (account_id, current_user_id),
    ).fetchone()
    return bool(row and row["is_reserve"])


def reserve_account_id(conn, current_user_id, create=True):
    """A conta Reserva ativa (a mais antiga), ou a criada agora."""
    row = conn.execute(
        """
        SELECT id FROM accounts
        WHERE user_id = ? AND is_reserve = 1 AND archived_at IS NULL
        ORDER BY created_at, id LIMIT 1
        """,
        (current_user_id,),
    ).fetchone()
    if row:
        return row["id"]
    if not create:
        return None
    name = RESERVE_ACCOUNT_NAME
    taken = {
        entry["name"].lower()
        for entry in conn.execute("SELECT name FROM accounts WHERE user_id = ?", (current_user_id,)).fetchall()
    }
    suffix = 2
    while name.lower() in taken:
        name = f"{RESERVE_ACCOUNT_NAME} {suffix}"
        suffix += 1
    account_id = new_id()
    conn.execute(
        """
        INSERT INTO accounts (id, user_id, name, type, institution, initial_balance, currency, is_reserve)
        VALUES (?, ?, ?, 'SAVINGS', ?, 0, 'BRL', 1)
        """,
        (account_id, current_user_id, name, RESERVE_INSTITUTION),
    )
    return account_id


def _sides(row, bank_account_id, reserve_id):
    """(origem, destino): a aplicacao sai do banco; o resgate volta a ele."""
    if row["direction"] == "OUT":
        return bank_account_id, reserve_id
    return reserve_id, bank_account_id


def _metadata(row):
    return encode_metadata({"of_row": row["id"]})


def write_line(conn, current_user_id, row, bank_account_id):
    """A transferencia desta linha (nova, ou a que ja existe para ela)."""
    existing = conn.execute(
        "SELECT id FROM transactions WHERE user_id = ? AND source_type = ? AND source_id = ?",
        (current_user_id, BANK_RESERVE_SOURCE_TYPE, row["pluggy_transaction_id"]),
    ).fetchone()
    if existing:
        return existing["id"]
    origin, target = _sides(row, bank_account_id, reserve_account_id(conn, current_user_id))
    entry_id = f"{ID_PREFIX}{row['id']}"
    conn.execute(
        """
        INSERT INTO transactions
        (id, user_id, account_id, transfer_account_id, amount, date, category, description, type,
         source_type, source_id, metadata)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'TRANSFER', ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET amount = excluded.amount, date = excluded.date
        """,
        (
            entry_id, current_user_id, origin, target, rounded_money(int(row["amount_cents"]) / 100), row["date"],
            TRANSFER_CATEGORY, (row["description"] or RESERVE_ACCOUNT_NAME)[:120],
            BANK_RESERVE_SOURCE_TYPE, row["pluggy_transaction_id"], _metadata(row),
        ),
    )
    return entry_id


def _convert(conn, current_user_id, transaction_id, row, bank_account_id):
    """O lancamento que a Pluggy ja gravou (aporte, despesa, caixa) passa a ser
    a transferencia, no lugar: o id, o comprovante e o vinculo ficam."""
    origin, target = _sides(row, bank_account_id, reserve_account_id(conn, current_user_id))
    conn.execute(
        """
        UPDATE transactions
        SET type = 'TRANSFER', account_id = ?, transfer_account_id = ?, transfer_amount = NULL,
            category = ?, category_id = NULL, source_type = ?, needs_review = 0, card_id = NULL,
            share_mode = NULL, share_others_amount = NULL, share_person = NULL, share_settled_at = NULL,
            share_paid_by = NULL
        WHERE id = ? AND user_id = ?
        """,
        (origin, target, TRANSFER_CATEGORY, BANK_RESERVE_SOURCE_TYPE, transaction_id, current_user_id),
    )


def move_recorded(conn, current_user_id):
    """Depois de cada pull: as linhas do Tesouro Reserva numa conta de banco que
    ainda nao sao a transferencia para a Reserva passam a ser. O que a Pluggy
    gravou e converte; o que ficou de fora (COVERED, a "aplicacao automatica")
    ganha a transferencia. Um lancamento digitado que a linha so ligou fica como
    esta. Devolve quantas mudaram."""
    rows = conn.execute(
        """
        SELECT o.*, oa.account_id AS app_account_id FROM open_finance_transactions o
        JOIN open_finance_accounts oa ON oa.id = o.of_account_id AND oa.user_id = o.user_id
        JOIN accounts a ON a.id = oa.account_id AND a.user_id = o.user_id
        WHERE o.user_id = ? AND oa.type = 'BANK' AND o.role IN ('MATCHED', 'COVERED', 'SOURCE')
          AND o.date >= ? AND a.type <> ? AND a.is_reserve = 0 AND o.conflict IS NULL
        ORDER BY o.date, o.id
        """,
        (current_user_id, RESERVE_SINCE, BROKERAGE_ACCOUNT_TYPE),
    ).fetchall()
    moved = 0
    for row in rows:
        if not is_reserve_row(row):
            continue
        if row["target_table"] == "transactions" and row["target_id"]:
            target = conn.execute(
                "SELECT source_type, source_id FROM transactions WHERE id = ? AND user_id = ?",
                (row["target_id"], current_user_id),
            ).fetchone()
            if not target or target["source_type"] == BANK_RESERVE_SOURCE_TYPE:
                continue
            if target["source_type"] not in CONVERTIBLE_SOURCE_TYPES or target["source_id"] != row["pluggy_transaction_id"]:
                continue
            _convert(conn, current_user_id, row["target_id"], row, row["app_account_id"])
            refresh_snapshots(conn, current_user_id, row["item_id"], "transactions", row["target_id"])
            moved += 1
        elif row["role"] == "COVERED" and not row["item_id"]:
            entry = write_line(conn, current_user_id, row, row["app_account_id"])
            conn.execute(
                """
                UPDATE open_finance_transactions SET role = 'MATCHED', target_table = 'transactions', target_id = ?,
                    updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (entry, utc_timestamp(), row["id"], current_user_id),
            )
            moved += 1
    return moved
