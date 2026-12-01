"""A Reserva: o Tesouro Reserva na carteira, discriminado (dono, 2026-12-01).

O dono guarda a reserva de emergencia (ou para uma compra) no Tesouro Reserva do
Banco do Brasil. E um titulo do Tesouro, que rende a Selic: fica na carteira,
mas como uma categoria propria ("Reserva", services/asset_categories.py), fora
das metas e da alocacao (services/portfolio.invested_assets()), e o Inicio mostra
o que entrou e saiu dela em "Reserva", a parte do "Investido" (services/home.py).

Quem traz o dinheiro e o extrato do banco, pela Pluggy:

1. `place_row()` (na hora de por a linha, services/open_finance_inbox.place()):
   a aplicacao ("TES RESERV COMP") ou o resgate ("TES RESERV VEND", "Tesouro
   Reserva", de qualquer categoria) vira o lancamento de caixa `BANK_RESERVE` na
   conta do banco: tira o dinheiro do saldo, nunca e despesa nem receita.
2. `move_recorded()` (depois de cada pull, services/open_finance.py): cada caixa
   da Reserva ainda sem operacao ganha a dele na carteira -- a compra do titulo
   "TESOURO RESERVA" (Selic + 0), ou o resgate das compras abertas, a mais antiga
   primeiro (PEPS). O que a Pluggy gravou antes desta regra (o aporte
   `BANK_INVESTMENT`, a transferencia para a conta Reserva do PR #112, a linha
   COVERED da "aplicacao automatica") e convertido no lugar.
3. A posicao e as operacoes do Tesouro Reserva que a Pluggy manda em
   `/investments` nunca sao gravadas (services/open_finance_investments.py): a
   fonte e o extrato, uma vez so.

Para mudar depois, tudo esta aqui: os textos (`RESERVE_PATTERNS`), desde quando
(`RESERVE_SINCE`), o titulo e a remuneracao (`RESERVE_TICKER`, `RESERVE_TERMS`).

O resgate parcial: o banco paga o liquido (o IR e retido na fonte). Cada compra
vale o ultimo preco que a atualizacao pela Selic gravou para ela (ou o custo); o
resgate leva primeiro as mais antigas, com o custo proporcional ao que tirou.

Idempotente: o caixa tem `source_id` = o id da transacao na Pluggy e guarda em
`metadata.reserve_movements` as operacoes que gerou; a operacao guarda o caixa
em `metadata.reserve_cash_id`. Apagar a operacao em Operacoes nao a recria.
"""

import re

from applog import get_logger
from db import encode_metadata, new_id, parse_metadata_value, utc_timestamp
from money import rounded_money
from open_finance_categories import plain_text
from services.asset_categories import RESERVE_KEY
from services.investments import (
    get_or_create_asset,
    investment_gross_amount,
    investment_movement_type,
    validate_asset_transaction_backing,
)
from services.prices import quote_timestamp, record_price_quote
from services.recorded_snapshot import refresh_snapshots
from source_types import (
    BANK_INVESTMENT_SOURCE_TYPE,
    BANK_RESERVE_SOURCE_TYPE,
    BROKER_STATEMENT_SOURCE_TYPE,
    OPEN_FINANCE_SOURCE_TYPE,
)
from validators import safe_float

logger = get_logger(__name__)

# O que identifica uma movimentacao da Reserva no texto do banco (minusculas,
# sem acento, como plain_text() deixa). Outro produto de reserva entra aqui.
RESERVE_PATTERNS = (
    r"\btes(ouro)?\s*reserv",  # "TES RESERV COMP/VEND" (BB, BTG), "Tesouro Reserva"
)
RESERVE_TEXT = re.compile("|".join(f"(?:{pattern})" for pattern in RESERVE_PATTERNS))
# A partir de quando a regra vale (a data da linha do banco): o Tesouro Reserva
# vendido na BTG em 2026-10-21 ja e historia.
RESERVE_SINCE = "2026-11-01"

# O titulo na carteira e como ele rende: a Selic, sem taxa acima dela.
RESERVE_TICKER = "TESOURO RESERVA"
RESERVE_TERMS = {
    "fixed_income_type": "TESOURO",
    "rate_type": "POS",
    "indexer": "SELIC",
    "annual_rate": 0,
    RESERVE_KEY: True,
}
# O rotulo do caixa no extrato (no lugar de uma categoria).
RESERVE_LABEL = "Reserva"
ID_PREFIX = "reserve:"
CASH_KEY = "reserve_cash_id"
MOVEMENTS_KEY = "reserve_movements"
BROKERAGE_ACCOUNT_TYPE = "BROKERAGE"
# O que a Pluggy gravou antes desta regra: vira o caixa da Reserva, no lugar.
CONVERTIBLE_SOURCE_TYPES = (
    OPEN_FINANCE_SOURCE_TYPE, BANK_INVESTMENT_SOURCE_TYPE, BROKER_STATEMENT_SOURCE_TYPE, BANK_RESERVE_SOURCE_TYPE,
)
# Meio centavo: o resto de ponto flutuante de um resgate de tudo.
TOLERANCE = 0.005


# ---------------------------------------------------------------------------
# Puro: o texto
# ---------------------------------------------------------------------------

def is_reserve_text(text):
    return bool(RESERVE_TEXT.search(plain_text(text)))


def is_reserve_row(row):
    """Uma linha da Pluggy que e aplicacao ou resgate do Tesouro Reserva."""
    return str(row["date"] or "")[:10] >= RESERVE_SINCE and is_reserve_text(row["description"])


# ---------------------------------------------------------------------------
# 1. O caixa
# ---------------------------------------------------------------------------

def _entry_type(row):
    return "EXPENSE" if row["direction"] == "OUT" else "INCOME"


def place_row(conn, current_user_id, row, bank_account_id):
    """O caixa desta linha na conta do banco (novo, ou o que ja existe)."""
    existing = conn.execute(
        "SELECT id FROM transactions WHERE user_id = ? AND source_type = ? AND source_id = ?",
        (current_user_id, BANK_RESERVE_SOURCE_TYPE, row["pluggy_transaction_id"]),
    ).fetchone()
    if existing:
        return existing["id"]
    entry_id = f"{ID_PREFIX}{row['id']}"
    conn.execute(
        """
        INSERT INTO transactions
        (id, user_id, account_id, amount, date, category, description, type, source_type, source_id, metadata)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET amount = excluded.amount, date = excluded.date
        """,
        (
            entry_id, current_user_id, bank_account_id, rounded_money(int(row["amount_cents"]) / 100), row["date"],
            RESERVE_LABEL, (row["description"] or RESERVE_LABEL)[:120], _entry_type(row),
            BANK_RESERVE_SOURCE_TYPE, row["pluggy_transaction_id"], encode_metadata({"of_row": row["id"]}),
        ),
    )
    return entry_id


def _convert(conn, current_user_id, transaction_id, row, bank_account_id):
    """O lancamento que a Pluggy ja gravou passa a ser o caixa da Reserva, no
    lugar (o id, o comprovante e o vinculo com a linha ficam)."""
    conn.execute(
        """
        UPDATE transactions
        SET type = ?, account_id = ?, transfer_account_id = NULL, transfer_amount = NULL,
            category = ?, category_id = NULL, source_type = ?, needs_review = 0, card_id = NULL,
            share_mode = NULL, share_others_amount = NULL, share_person = NULL, share_settled_at = NULL,
            share_paid_by = NULL
        WHERE id = ? AND user_id = ?
        """,
        (_entry_type(row), bank_account_id, RESERVE_LABEL, BANK_RESERVE_SOURCE_TYPE, transaction_id, current_user_id),
    )


# ---------------------------------------------------------------------------
# 2. A operacao na carteira
# ---------------------------------------------------------------------------

def _insert_movement(conn, current_user_id, quantity, unit_price, day, metadata, quote=None):
    asset_id = get_or_create_asset(conn, current_user_id, "FIXED_INCOME", RESERVE_TICKER)
    movement_id = new_id()
    conn.execute(
        """
        INSERT INTO investment_transactions
        (id, user_id, asset_id, movement_type, quantity, unit_price, gross_amount, fee_amount,
         transaction_date, metadata)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
        """,
        (
            movement_id, current_user_id, asset_id, investment_movement_type(quantity, metadata), quantity,
            unit_price, investment_gross_amount(quantity, unit_price), day, encode_metadata(metadata),
        ),
    )
    if quote is not None:
        record_price_quote(
            conn, current_user_id, asset_id, quote, asset_class="FIXED_INCOME", transaction_id=movement_id,
            quoted_at=quote_timestamp(day), source="open_finance",
        )
    validate_asset_transaction_backing(conn, current_user_id, asset_id)
    return movement_id


def record_buy(conn, current_user_id, cash):
    """A compra do titulo da Reserva pelo valor aplicado."""
    metadata = {
        **RESERVE_TERMS,
        "purchase_date": cash["date"],
        "other_costs": 0,
        "source": "open_finance",
        CASH_KEY: cash["id"],
    }
    return [_insert_movement(conn, current_user_id, 1, safe_float(cash["amount"]), cash["date"], metadata)]


def _latest_quote(conn, current_user_id, movement_id):
    row = conn.execute(
        """
        SELECT price FROM price_quotes WHERE user_id = ? AND transaction_id = ?
        ORDER BY quoted_at DESC, created_at DESC LIMIT 1
        """,
        (current_user_id, movement_id),
    ).fetchone()
    return safe_float(row["price"], None) if row else None


def open_lots(conn, current_user_id, until_day):
    """As compras da Reserva ate `until_day`, a mais antiga primeiro, com o custo
    e o valor (o ultimo preco da Selic, ou o custo) que ainda restam."""
    lots = []
    for row in conn.execute(
        """
        SELECT it.id, it.quantity, it.unit_price, it.transaction_date, it.metadata
        FROM investment_transactions it JOIN assets a ON a.id = it.asset_id AND a.user_id = it.user_id
        WHERE it.user_id = ? AND a.asset_class = 'FIXED_INCOME' AND a.ticker = ? AND it.quantity > 0
          AND it.transaction_date <= ?
        ORDER BY it.transaction_date, it.created_at, it.id
        """,
        (current_user_id, RESERVE_TICKER, until_day),
    ).fetchall():
        metadata = parse_metadata_value(row["metadata"]) or {}
        if metadata.get("is_redemption"):
            continue
        cost = safe_float(row["quantity"]) * safe_float(row["unit_price"])
        value = _latest_quote(conn, current_user_id, row["id"])
        lots.append({"id": row["id"], "date": row["transaction_date"], "cost": cost,
                     "value": value if value and value > 0 else cost, "taken_cost": 0.0})
    by_id = {lot["id"]: lot for lot in lots}
    for row in conn.execute(
        "SELECT unit_price, quantity, metadata FROM investment_transactions WHERE user_id = ? AND metadata LIKE '%related_id%'",
        (current_user_id,),
    ).fetchall():
        metadata = parse_metadata_value(row["metadata"]) or {}
        lot = by_id.get(str(metadata.get("related_id") or ""))
        if lot and metadata.get("is_redemption"):
            lot["taken_cost"] += abs(safe_float(row["quantity"]) * safe_float(row["unit_price"]))
    open_ = []
    for lot in lots:
        left = lot["cost"] - lot["taken_cost"]
        if left <= TOLERANCE:
            continue
        open_.append({"id": lot["id"], "date": lot["date"], "cost": left, "value": lot["value"] * left / lot["cost"]})
    return open_


def redemption_parts(lots, amount):
    """Puro: [{lot_id, cost, amount}] tirando `amount` das compras na ordem
    (PEPS), cada uma pelo valor dela. Mais que o valor de todas (a Selic de dias
    ainda sem preco): todas saem, e o que sobra vai em proporcao ao valor.
    Sem compras: []."""
    amount = rounded_money(amount)
    total = sum(lot["value"] for lot in lots)
    if not lots or amount <= 0 or total <= 0:
        return []
    if amount >= total - TOLERANCE:
        parts = [{"lot_id": lot["id"], "cost": lot["cost"], "amount": amount * lot["value"] / total} for lot in lots]
    else:
        parts, rest = [], amount
        for lot in lots:
            if rest <= TOLERANCE:
                break
            take = min(rest, lot["value"])
            parts.append({"lot_id": lot["id"], "cost": lot["cost"] * take / lot["value"], "amount": take})
            rest -= take
    rounded = [rounded_money(part["amount"]) for part in parts]
    rounded[-1] = rounded_money(amount - sum(rounded[:-1]))
    for part, value in zip(parts, rounded):
        part["amount"] = value
    return parts


def record_redemption(conn, current_user_id, cash):
    """O resgate das compras abertas (PEPS). Sem compra no app, nada na carteira."""
    parts = redemption_parts(open_lots(conn, current_user_id, cash["date"]), safe_float(cash["amount"]))
    if not parts:
        logger.warning("Reserva: resgate sem compra na carteira", extra={"cash_id": cash["id"]})
    movements = []
    for part in parts:
        metadata = {
            "is_redemption": True,
            "affects_position": True,
            "related_id": part["lot_id"],
            "redemption_date": cash["date"],
            "source": "open_finance",
            CASH_KEY: cash["id"],
        }
        movements.append(_insert_movement(
            conn, current_user_id, -1, part["cost"], cash["date"], metadata, quote=part["amount"],
        ))
    return movements


def record_movements(conn, current_user_id, cash_id):
    """A operacao do caixa `cash_id`, uma vez so. Devolve quantas gravou."""
    cash = conn.execute(
        "SELECT id, type, amount, date, metadata FROM transactions WHERE id = ? AND user_id = ? AND source_type = ?",
        (cash_id, current_user_id, BANK_RESERVE_SOURCE_TYPE),
    ).fetchone()
    if not cash:
        return 0
    metadata = parse_metadata_value(cash["metadata"]) or {}
    if MOVEMENTS_KEY in metadata:
        return 0
    entry = {"id": cash["id"], "amount": cash["amount"], "date": str(cash["date"])[:10]}
    movements = (record_buy if cash["type"] == "EXPENSE" else record_redemption)(conn, current_user_id, entry)
    metadata[MOVEMENTS_KEY] = movements
    conn.execute(
        "UPDATE transactions SET metadata = ? WHERE id = ? AND user_id = ?",
        (encode_metadata(metadata), cash_id, current_user_id),
    )
    return len(movements)


# ---------------------------------------------------------------------------
# Depois de cada pull
# ---------------------------------------------------------------------------

def _reserve_rows(conn, current_user_id):
    rows = conn.execute(
        """
        SELECT o.*, oa.account_id AS app_account_id FROM open_finance_transactions o
        JOIN open_finance_accounts oa ON oa.id = o.of_account_id AND oa.user_id = o.user_id
        JOIN accounts a ON a.id = oa.account_id AND a.user_id = o.user_id
        WHERE o.user_id = ? AND oa.type = 'BANK' AND o.role IN ('MATCHED', 'COVERED', 'SOURCE')
          AND o.date >= ? AND a.type <> ? AND o.conflict IS NULL
        ORDER BY o.date, o.created_at, o.id
        """,
        (current_user_id, RESERVE_SINCE, BROKERAGE_ACCOUNT_TYPE),
    ).fetchall()
    return [row for row in rows if is_reserve_row(row)]


def _cash_for_row(conn, current_user_id, row):
    """O id do caixa da Reserva desta linha (convertendo o que a Pluggy gravou
    antes), ou None quando a linha so ligou um lancamento digitado."""
    if row["target_table"] == "transactions" and row["target_id"]:
        target = conn.execute(
            "SELECT source_type, source_id, type, account_id FROM transactions WHERE id = ? AND user_id = ?",
            (row["target_id"], current_user_id),
        ).fetchone()
        if not target or target["source_type"] not in CONVERTIBLE_SOURCE_TYPES:
            return None
        if target["source_id"] != row["pluggy_transaction_id"]:
            return None
        if target["source_type"] != BANK_RESERVE_SOURCE_TYPE or target["type"] == "TRANSFER" or (
            target["account_id"] != row["app_account_id"]
        ):
            _convert(conn, current_user_id, row["target_id"], row, row["app_account_id"])
            refresh_snapshots(conn, current_user_id, row["item_id"], "transactions", row["target_id"])
        return row["target_id"]
    if row["role"] == "COVERED" and not row["item_id"]:
        entry = place_row(conn, current_user_id, row, row["app_account_id"])
        conn.execute(
            """
            UPDATE open_finance_transactions SET role = 'MATCHED', target_table = 'transactions', target_id = ?,
                updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (entry, utc_timestamp(), row["id"], current_user_id),
        )
        return entry
    return None


def retire_reserve_accounts(conn, current_user_id):
    """A conta Reserva do PR #112 (059) saiu: a Reserva e a carteira. A marca sai
    de toda conta; a que ficou vazia (a "Tesouro Reserva" criada sozinha) e
    arquivada."""
    for account in conn.execute(
        "SELECT id, initial_balance FROM accounts WHERE user_id = ? AND is_reserve = 1", (current_user_id,),
    ).fetchall():
        used = conn.execute(
            "SELECT 1 FROM transactions WHERE user_id = ? AND (account_id = ? OR transfer_account_id = ?) LIMIT 1",
            (current_user_id, account["id"], account["id"]),
        ).fetchone()
        empty = not used and abs(safe_float(account["initial_balance"])) < TOLERANCE
        stamp = utc_timestamp()
        conn.execute(
            "UPDATE accounts SET is_reserve = 0, updated_at = ? WHERE id = ? AND user_id = ?",
            (stamp, account["id"], current_user_id),
        )
        if empty:
            conn.execute(
                """
                UPDATE accounts SET archived_at = COALESCE(archived_at, ?), is_default = 0
                WHERE id = ? AND user_id = ?
                """,
                (stamp, account["id"], current_user_id),
            )


def move_recorded(conn, current_user_id):
    """Cada linha do Tesouro Reserva de RESERVE_SINCE em diante tem o seu caixa
    e a sua operacao na carteira. Devolve quantas operacoes gravou (o resultado
    realizado e recalculado por quem chama)."""
    recorded = 0
    for row in _reserve_rows(conn, current_user_id):
        cash_id = _cash_for_row(conn, current_user_id, row)
        if cash_id:
            recorded += record_movements(conn, current_user_id, cash_id)
    retire_reserve_accounts(conn, current_user_id)
    return recorded
