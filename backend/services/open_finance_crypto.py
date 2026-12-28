"""A compra de criptoativo da BTG vira a compra na carteira (dono, 2026-12-04).

A BTG vende Bitcoin pela conta da corretora, e a Pluggy nao da nem a posicao nem
a operacao de cripto: so duas linhas no extrato da corretora, no mesmo segundo,
"COMPRA DE CRIPTOATIVO - BITCOIN" (o valor) e "COBRANCA CORRETAGEM CRIPTOATIVO -
BITCOIN" (a taxa). As duas ja sao o caixa da Corretora (services/broker_statement.py);
daqui sai so a movimentacao do ativo, sem caixa (`cash_account_id` ausente: o
dinheiro nao sai duas vezes).

- **Quantidade estimada**: o extrato nao a da. E o valor dividido pela cotacao de
  mercado do ativo gravada mais perto do horario da compra (`price_quotes`, a ate
  QUOTE_HOURS horas); o preco unitario fica o valor pago dividido por ela, entao o
  custo e exatamente o que saiu da conta. A movimentacao leva
  `metadata.estimated_quantity`; o dono corrige a quantidade editando.
- **A taxa**: a linha de corretagem do mesmo dia e do mesmo ativo com o horario
  mais perto (`pair_fees()`, puro e deterministico, refeito a cada pull). A taxa
  que chega num pull depois entra na compra que ainda nao tem taxa.
- **Nunca duplica o digitado**: uma compra do mesmo ativo, a ate LINK_DAYS dias,
  com o valor (ou valor + taxa) a ate TWIN_CENTS centavos, nao ligada a outra
  linha, e LIGADA.
- Sem cotacao perto, ou um criptoativo que o app nao conhece: a linha espera
  (HELD `missing:quote` / `type`) com o "Lancar" (`prefill()`).
- Idempotente pela chave `pluggy-inv:crypto:<id da linha na Pluggy>` em
  `open_finance_investment_operations` (`pluggy_type` CRYPTO). Apagar a compra no
  Extrato a deixa DISMISSED para sempre, como as da renda variavel.
"""

import re
from datetime import timedelta

from asset_classes import CRYPTO_ASSETS, crypto_ticker
from dates import parse_iso_date, parse_iso_datetime
from db import encode_metadata, new_id, parse_metadata_value, utc_timestamp
from money import rounded_money
from open_finance_categories import plain_text
from services.investments import (
    CASH_ACCOUNT_KEY,
    get_or_create_asset,
    investment_cash_account_id,
    investment_gross_amount,
    validate_asset_transaction_backing,
)
from validators import ValidationError, safe_float

KEY_PREFIX = "pluggy-inv:crypto:"
PLUGGY_TYPE = "CRYPTO"
ASSET_CLASS = "OTHER"
BUY_TEXT = re.compile(r"\bcompra de criptoativo\s+(.+)$")
FEE_TEXT = re.compile(r"\bcorretagem criptoativo\s+(.+)$")
QUOTE_HOURS = 36
LINK_DAYS = 2
TWIN_CENTS = 2
QUANTITY_DECIMALS = 8
ESTIMATED_KEY = "estimated_quantity"
# O lancamento de caixa de uma movimentacao (services/investments.py): "cash:<id>".
CASH_TARGET_PREFIX = "cash:"
TWIN_CASH_MESSAGE = "ja lancada com o dinheiro saindo de outra conta; tire o caixa dela ou apague"
# A Pluggy reemite uma linha com outro id (a antiga some): a operacao ja gravada
# e adotada pela nova se o valor e o dia baterem.
ADOPT_DAYS = 3
OPERATIONS_TABLE = "open_finance_investment_operations"


def line_crypto(description, pattern):
    """O ticker (BTC) de uma linha de compra ou de corretagem; None nas outras
    (`plain_text` ja tirou acento e pontuacao: "compra de criptoativo bitcoin")."""
    found = pattern.search(plain_text(description))
    if not found:
        return None
    return crypto_ticker(found.group(1).strip()) or found.group(1).strip().upper()


def moment(row):
    """O instante da linha (UTC); so a data vira o meio-dia de Brasilia."""
    occurred = str(row["occurred_at"] or "")
    if len(occurred) > 10:
        return parse_iso_datetime(occurred)
    return parse_iso_datetime(f"{row['date']}T15:00:00Z")


def pair_fees(buys, fees):
    """{id da compra: linha da taxa}: mesmo dia, mesmo ativo, o horario mais perto
    primeiro; cada taxa em uma compra so. Puro."""
    candidates = []
    for buy in buys:
        for fee in fees:
            if fee["date"] == buy["date"] and fee["ticker"] == buy["ticker"]:
                gap = abs((fee["moment"] - buy["moment"]).total_seconds())
                candidates.append((gap, buy["id"], fee["id"], fee))
    candidates.sort(key=lambda entry: entry[:3])
    paired, used = {}, set()
    for _gap, buy_id, fee_id, fee in candidates:
        if buy_id in paired or fee_id in used:
            continue
        paired[buy_id] = fee
        used.add(fee_id)
    return paired


def estimate(amount, price):
    """(quantidade, preco unitario) de uma compra de `amount` reais a `price`:
    o custo (quantidade x preco) fica o valor pago."""
    quantity = round(amount / price, QUANTITY_DECIMALS)
    if quantity <= 0:
        return None
    return quantity, amount / quantity


def _lines(conn, current_user_id, of_item_id):
    """As linhas de cripto do extrato da Corretora desta conexao."""
    rows = conn.execute(
        """
        SELECT o.id, o.pluggy_transaction_id, o.date, o.occurred_at, o.description, o.amount_cents, o.target_id
        FROM open_finance_transactions o
        JOIN open_finance_accounts oa ON oa.id = o.of_account_id AND oa.user_id = o.user_id
        JOIN accounts a ON a.id = oa.account_id AND a.user_id = oa.user_id
        WHERE o.user_id = ? AND oa.of_item_id = ? AND a.type = 'BROKERAGE'
          AND o.direction = 'OUT' AND o.role = 'MATCHED' AND o.superseded_by IS NULL
          AND lower(o.description) LIKE '%criptoativo%'
        ORDER BY o.date, o.occurred_at, o.id
        """,
        (current_user_id, of_item_id),
    ).fetchall()
    buys, fees = [], []
    for row in rows:
        entry = {
            "id": row["id"], "pluggy_id": row["pluggy_transaction_id"], "date": row["date"],
            "moment": moment(row), "amount": rounded_money(int(row["amount_cents"]) / 100),
            "target_id": row["target_id"],
        }
        if entry["moment"] is None:
            continue
        ticker = line_crypto(row["description"], BUY_TEXT)
        if ticker:
            buys.append({**entry, "ticker": ticker})
            continue
        ticker = line_crypto(row["description"], FEE_TEXT)
        if ticker:
            fees.append({**entry, "ticker": ticker})
    return buys, fees


def nearest_quote(conn, current_user_id, ticker, when):
    """A cotacao de mercado do ativo gravada mais perto de `when`, a ate QUOTE_HOURS."""
    low = (when - timedelta(hours=QUOTE_HOURS)).strftime("%Y-%m-%dT%H:%M:%S")
    high = (when + timedelta(hours=QUOTE_HOURS)).strftime("%Y-%m-%dT%H:%M:%S")
    best = None
    for row in conn.execute(
        """
        SELECT q.price, q.quoted_at FROM price_quotes q
        JOIN assets a ON a.id = q.asset_id AND a.user_id = q.user_id
        WHERE q.user_id = ? AND a.asset_class = ? AND a.ticker = ? AND q.source = 'market'
          AND q.price > 0 AND q.quoted_at BETWEEN ? AND ?
        """,
        (current_user_id, ASSET_CLASS, ticker, low, high),
    ).fetchall():
        quoted = parse_iso_datetime(row["quoted_at"])
        if quoted is None:
            continue
        gap = abs((quoted - when).total_seconds())
        if best is None or gap < best[0]:
            best = (gap, safe_float(row["price"]))
    return best[1] if best else None


def _typed_twin(conn, current_user_id, buy, fee_amount):
    """(id, conta do caixa) da compra do ativo ja lancada pelo dono com este
    valor (ou com o valor e a taxa), a ate LINK_DAYS dias, nao ligada a outra
    linha da Pluggy; (None, None) sem ela."""
    day = parse_iso_date(buy["date"]).date()
    targets = {int(round(buy["amount"] * 100)), int(round((buy["amount"] + fee_amount) * 100))}
    found = []
    for row in conn.execute(
        """
        SELECT it.id, it.transaction_date, it.quantity, it.unit_price, it.fee_amount, it.metadata FROM investment_transactions it
        JOIN assets a ON a.id = it.asset_id AND a.user_id = it.user_id
        WHERE it.user_id = ? AND a.asset_class = ? AND a.ticker = ? AND it.quantity > 0
          AND it.transaction_date BETWEEN ? AND ?
          AND NOT EXISTS (
              SELECT 1 FROM open_finance_investment_operations o
              WHERE o.user_id = it.user_id AND o.investment_id = it.id
          )
        ORDER BY it.transaction_date, it.id
        """,
        (
            current_user_id, ASSET_CLASS, buy["ticker"],
            (day - timedelta(days=LINK_DAYS)).isoformat(), (day + timedelta(days=LINK_DAYS)).isoformat(),
        ),
    ).fetchall():
        gross = investment_gross_amount(row["quantity"], row["unit_price"])
        paid = {int(round(gross * 100)), int(round((gross + safe_float(row["fee_amount"])) * 100))}
        if any(abs(a - b) <= TWIN_CENTS for a in paid for b in targets):
            gap = abs((parse_iso_date(row["transaction_date"]).date() - day).days)
            found.append((gap, row["id"], investment_cash_account_id(parse_metadata_value(row["metadata"]))))
    found.sort(key=lambda entry: entry[:2])
    return (found[0][1], found[0][2]) if found else (None, None)


def _insert_buy(conn, current_user_id, buy, fee_amount, quantity, unit_price):
    asset_id = get_or_create_asset(conn, current_user_id, ASSET_CLASS, buy["ticker"])
    metadata = {
        "purchase_date": buy["date"],
        "other_costs": fee_amount,
        "source": "open_finance",
        "open_finance_operation": KEY_PREFIX + str(buy["pluggy_id"]),
        ESTIMATED_KEY: True,
    }
    movement_id = new_id()
    conn.execute(
        """
        INSERT INTO investment_transactions
        (id, user_id, asset_id, movement_type, quantity, unit_price, gross_amount, fee_amount,
         transaction_date, metadata)
        VALUES (?, ?, ?, 'BUY', ?, ?, ?, ?, ?, ?)
        """,
        (
            movement_id, current_user_id, asset_id, quantity, unit_price,
            rounded_money(investment_gross_amount(quantity, unit_price)), fee_amount, buy["date"],
            encode_metadata(metadata),
        ),
    )
    validate_asset_transaction_backing(conn, current_user_id, asset_id)
    return movement_id


def decide(conn, current_user_id, buy, fee_amount):
    """(state, held_reason, investment_id, quantity, unit_price) de uma compra nova."""
    if buy["ticker"] not in CRYPTO_ASSETS:
        return "HELD", "type", None, 0, 0
    twin, twin_cash = _typed_twin(conn, current_user_id, buy, fee_amount)
    if twin and twin_cash and buy["target_id"] != CASH_TARGET_PREFIX + twin:
        # Digitada com o dinheiro saindo de outra conta: o extrato tambem tira da
        # Corretora. O dono decide qual saida vale (nunca duas, nunca em silencio).
        return "HELD", f"refused: {TWIN_CASH_MESSAGE}", None, 0, 0
    if twin:
        row = conn.execute(
            "SELECT quantity, unit_price FROM investment_transactions WHERE id = ? AND user_id = ?",
            (twin, current_user_id),
        ).fetchone()
        return "LINKED", None, twin, safe_float(row["quantity"]), safe_float(row["unit_price"])
    price = nearest_quote(conn, current_user_id, buy["ticker"], buy["moment"])
    estimated = estimate(buy["amount"], price) if price else None
    if not estimated:
        return "HELD", "missing:quote", None, 0, 0
    quantity, unit_price = estimated
    conn.execute("SAVEPOINT open_finance_crypto")
    try:
        movement_id = _insert_buy(conn, current_user_id, buy, fee_amount, quantity, unit_price)
    except ValidationError as exc:
        conn.execute("ROLLBACK TO SAVEPOINT open_finance_crypto")
        conn.execute("RELEASE SAVEPOINT open_finance_crypto")
        return "HELD", f"refused: {str(exc)[:200]}", None, quantity, unit_price
    conn.execute("RELEASE SAVEPOINT open_finance_crypto")
    return "RECORDED", None, movement_id, quantity, unit_price


def _late_fee(conn, current_user_id, existing, fee_amount):
    """A taxa que chegou depois da compra gravada aqui (que ainda nao tinha).
    So na movimentacao gravada sozinha (`estimated_quantity`): a que o dono
    digitou ou lancou fica como ele a fez. True se mudou a movimentacao."""
    if fee_amount <= 0 or safe_float(existing["expenses"]) > 0:
        return False
    stamp = utc_timestamp()
    conn.execute(
        f"UPDATE {OPERATIONS_TABLE} SET expenses = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (fee_amount, stamp, existing["id"], current_user_id),
    )
    if existing["state"] != "RECORDED" or not existing["investment_id"]:
        return False
    row = conn.execute(
        "SELECT metadata, fee_amount FROM investment_transactions WHERE id = ? AND user_id = ?",
        (existing["investment_id"], current_user_id),
    ).fetchone()
    metadata = (parse_metadata_value(row["metadata"]) or {}) if row else {}
    if not row or safe_float(row["fee_amount"]) > 0 or not metadata.get(ESTIMATED_KEY):
        return False
    metadata["other_costs"] = fee_amount
    conn.execute(
        "UPDATE investment_transactions SET fee_amount = ?, metadata = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (fee_amount, encode_metadata(metadata), stamp, existing["investment_id"], current_user_id),
    )
    return True


def _adopt_orphan(conn, current_user_id, buy, key, live_keys):
    """A operacao ja gravada de uma linha que a Pluggy reemitiu com outro id: a
    linha antiga nao esta mais entre as vivas, mesmo ativo, mesmo valor (ate
    TWIN_CENTS), ate ADOPT_DAYS dias. Em qualquer estado: a compra que o dono
    apagou continua apagada, a que espera nao vira duas. Passa a ser desta linha;
    None sem ela."""
    day = parse_iso_date(buy["date"]).date()
    for row in conn.execute(
        f"""
        SELECT * FROM {OPERATIONS_TABLE}
        WHERE user_id = ? AND pluggy_type = ? AND code = ? AND trade_date BETWEEN ? AND ?
        ORDER BY trade_date, id
        """,
        (
            current_user_id, PLUGGY_TYPE, buy["ticker"],
            (day - timedelta(days=ADOPT_DAYS)).isoformat(), (day + timedelta(days=ADOPT_DAYS)).isoformat(),
        ),
    ).fetchall():
        if row["op_key"] in live_keys:
            continue
        if abs(int(round(safe_float(row["amount"]) * 100)) - int(round(buy["amount"] * 100))) > TWIN_CENTS:
            continue
        conn.execute(
            f"UPDATE {OPERATIONS_TABLE} SET op_key = ?, trade_date = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (key, buy["date"], utc_timestamp(), row["id"], current_user_id),
        )
        return conn.execute(f"SELECT * FROM {OPERATIONS_TABLE} WHERE id = ?", (row["id"],)).fetchone()
    return None


def apply(conn, current_user_id, of_item_id, today):
    """Decide cada compra de cripto do extrato da Corretora desta conexao.
    Devolve {recorded, linked, held, dismissed, fees}."""
    counts = {"recorded": 0, "linked": 0, "held": 0, "dismissed": 0, "fees": 0}
    buys, fees = _lines(conn, current_user_id, of_item_id)
    paired = pair_fees(buys, fees)
    live_keys = {KEY_PREFIX + str(buy["pluggy_id"]) for buy in buys}
    for buy in buys:
        key = KEY_PREFIX + str(buy["pluggy_id"])
        fee = paired.get(buy["id"])
        fee_amount = fee["amount"] if fee else 0.0
        existing = conn.execute(
            f"SELECT * FROM {OPERATIONS_TABLE} WHERE user_id = ? AND op_key = ?",
            (current_user_id, key),
        ).fetchone()
        if existing is None:
            existing = _adopt_orphan(conn, current_user_id, buy, key, live_keys)
        if existing and existing["state"] in ("RECORDED", "LINKED"):
            if existing["investment_id"] is None:
                # O dono apagou a compra no Extrato: desfeita para sempre.
                conn.execute(
                    f"UPDATE {OPERATIONS_TABLE} SET state = 'DISMISSED', updated_at = ? WHERE id = ? AND user_id = ?",
                    (utc_timestamp(), existing["id"], current_user_id),
                )
                counts["dismissed"] += 1
            elif _late_fee(conn, current_user_id, existing, fee_amount):
                counts["fees"] += 1
            continue
        if existing and existing["state"] == "DISMISSED":
            continue
        state, reason, investment_id, quantity, unit_price = decide(conn, current_user_id, buy, fee_amount)
        counts[state.lower()] += 1
        values = {
            "pluggy_investment_id": PLUGGY_TYPE, "code": buy["ticker"],
            "name": CRYPTO_ASSETS.get(buy["ticker"], {}).get("name") or buy["ticker"],
            "pluggy_type": PLUGGY_TYPE, "op_type": "BUY", "trade_date": buy["date"] or today.isoformat(),
            "quantity": quantity, "unit_price": unit_price, "amount": buy["amount"], "net_amount": None,
            "expenses": fee_amount, "state": state, "held_reason": reason, "investment_id": investment_id,
            "updated_at": utc_timestamp(),
        }
        if existing:
            conn.execute(
                f"UPDATE {OPERATIONS_TABLE} SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ? AND user_id = ?",
                (*values.values(), existing["id"], current_user_id),
            )
        else:
            values.update({"id": new_id(), "user_id": current_user_id, "of_item_id": of_item_id, "op_key": key})
            conn.execute(
                f"INSERT INTO {OPERATIONS_TABLE} ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
                tuple(values.values()),
            )
    return counts


def prefill(row, op_key_metadata):
    """O "Lancar" de uma compra de cripto que espera: o valor e a taxa da linha;
    a quantidade e o preco, o dono (sem caixa: o extrato ja tirou o dinheiro)."""
    metadata = {
        op_key_metadata: row["op_key"], "purchase_date": row["trade_date"],
        "other_costs": safe_float(row["expenses"]),
    }
    return {
        "kind": "operation", "asset_class": ASSET_CLASS, "treasury": False,
        "ticker_or_name": row["code"] or row["name"], "quantity": safe_float(row["quantity"]),
        "average_price": safe_float(row["unit_price"]), "metadata": metadata, CASH_ACCOUNT_KEY: None,
    }
