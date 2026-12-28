"""BTG Investimentos na carteira, pelo Open Finance (044, dono 2026-10-27).

No mesmo pull das contas (so GET): `GET /investments?itemId=` da as posicoes
da corretora e `GET /investments/{id}/transactions` as operacoes de cada uma.

- **Operacoes, nunca posicoes**: o custo medio, o resultado realizado e o DARF
  saem das operacoes (docs/domain-rules.md › Investments); a posicao da Pluggy so confere.
- Grava sozinho a COMPRA e a VENDA de renda variavel (`EQUITY`: acoes, ETFs,
  FIIs), na data do pregao (`tradeDate`), com o preco unitario e os custos
  (`expenses`), o caixa pela Corretora (`metadata.cash_account_id`) — o
  mesmo caminho de uma operacao digitada. A classe e a do ativo que o dono ja
  tem com esse ticker, senao a do catalogo da B3; sem nenhuma, a operacao
  espera (HELD `unknown_asset`).
- **Idempotente** pela chave da operacao (`id` da Pluggy, ou investimento +
  pregao + tipo + quantidade + valor), unica por usuario.
- **Nunca duplica o digitado**: a mesma operacao ja lancada (mesmo ativo,
  mesma quantidade com sinal, pregao a ate LINK_DAYS dias) e LIGADA. A corretora
  soma as ordens do dia (AUPO11 -12) onde o dono digitou cada uma (-3 e -9): as
  digitadas que somam a operacao tambem sao ligadas (`_summed_twins()`), a
  primeira na linha da operacao e cada outra numa linha `<op_key>#part:<id>` de
  quantidade 0, que so a tira de um proximo vinculo.
- **Evento corporativo (017)**: uma operacao antes do ultimo evento do ativo
  nao entra (HELD `corporate_action`); nem uma venda maior que a posicao.
- Renda fixa, Tesouro e INTEREST (cupom) de um titulo (Fase 3): gravados por
  services/open_finance_fixed_income.py so quando a posicao da Pluggy (`raw`,
  guardada inteira a cada pull, sem `transactions`) da indexador, taxa e tipo
  do titulo exatos; senao esperam (HELD `missing:<campo>` / `unmapped:<campo>`).
  Tudo automatico (fase 2, dono 2026-11-18), cada decisao em auto_decisions:
  a TRANSFER de renda variavel que so registra a custodia sai sozinha quando
  o app ja tem a quantidade (`decide_custody()`); o INTEREST de uma acao e
  ligado ao provento calculado (`decide_equity_proceed()`); a operacao de um
  fundo do banco ja zerado sai sozinha (`decide_fund()`). O resto espera
  (HELD `type`, `custody:short`, `proceed:unmatched`, `fund:open`); o
  "Desfazer" de uma decisao a devolve a HELD `undone`. O que espera
  aparece na conferencia com o que da para preencher (`prefill`) e o `op_key`:
  o "Lancar" do dono o completa (`complete_held()`). Os proventos de
  acoes/FIIs ja sao calculados (026); o dinheiro deles na conta da corretora e
  COVERED (services/open_finance_inbox.py), nunca um segundo provento.
- **Desfazer**: apagar a operacao no Extrato. A linha daqui fica DISMISSED e
  nunca volta.
- **Posicao na frente das operacoes**: a compra de hoje aparece na posicao da
  Pluggy antes de aparecer nas operacoes. `fill_position_gaps()` (so a
  reconstrucao chama) grava a diferenca como compra provisoria, ao preco da
  posicao e sem caixa; a operacao de verdade, quando vem, a substitui
  (`_drop_provisional()`).
- **Liquidacao** (049): o lancamento de cada operacao fica na data da
  liquidacao (`services/settlement.py`), com o valor liquidado da Pluggy
  (`netAmount`); o caixa se compara so com o que liquidou ate o dia do saldo
  da Pluggy (`cash_check()`), o resto esta em transito (`broker_cash.py`).
"""

import json
from datetime import timedelta
from itertools import combinations

import market_catalog
import pluggy_client
from asset_classes import QUOTED_ASSET_CLASSES
from dates import parse_iso_date
from db import encode_metadata, new_id, parse_metadata_value, utc_timestamp
from money import rounded_money
from services import auto_decisions, broker_statement, invoices, open_finance_crypto, reserve
from services import open_finance_fixed_income as fixed_income_ops
from services.broker_cash import broker_settlement
from services.corporate_actions import ensure_outside_corporate_actions
from services.investments import (
    CASH_ACCOUNT_KEY,
    fetch_investment_rows,
    get_or_create_asset,
    investment_fee_amount,
    investment_gross_amount,
    investment_movement_type,
    portfolio_cash_account_id,
    serialize_investment,
    sync_investment_cash_transaction,
    validate_asset_transaction_backing,
    validate_investment_movement,
)
from services.prices import ticker_key
from services.settlement import SETTLEMENT_AMOUNT_KEY
from validators import ValidationError, safe_float

OP_KEY_PREFIX = "pluggy-inv:"
LINK_DAYS = 2
RECORDED_TYPES = {"BUY", "SELL"}
EQUITY_TYPES = {"EQUITY", "ETF"}
QUANTITY_TOLERANCE = 0.000001
# Ordens do mesmo ativo em LINK_DAYS dias que entram na busca por uma soma.
MAX_SUMMED_ROWS = 14
PART_KEY = "#part:"
PROVISIONAL_KEY = "provisional"
# O "Lancar" de uma linha HELD manda o op_key no metadata (Fase 3).
OP_KEY_METADATA = "open_finance_op_key"
UNKNOWN_HELD_MESSAGE = "Operacao da Pluggy nao encontrada entre as que esperam."
OPERATIONS_TABLE = "open_finance_investment_operations"
# A TRANSFER de renda variavel que so registra a custodia (fase 2): fica
# DISMISSED com este motivo, e o "Desfazer" a devolve a HELD.
CUSTODY_REASON = "auto:custody"
UNDONE_REASON = "undone"
# O INTEREST de uma acao e o provento que o app ja calculou (proceeds_sync):
# mesmo ativo, pagamento a ate PROCEED_LINK_DAYS dias, valor a ate
# PROCEED_LINK_CENTS centavos do bruto ou do liquido.
PROCEED_LINK_DAYS = 3
PROCEED_LINK_CENTS = 5
# Fundo do banco (BB RF LP High, RF LP Tesouro Selic) ja zerado: DISMISSED.
PLUGGY_FUND = "MUTUAL_FUND"
CLOSED_FUND_REASON = "auto:closed_fund"
# O Tesouro Reserva (059): a Reserva, nunca a carteira.
RESERVE_REASON = "reserve"


# ---------------------------------------------------------------------------
# Ler a Pluggy (fora da transacao do banco)
# ---------------------------------------------------------------------------

def fetch(api, pluggy_item_id, logger):
    """{positions, operations: [(posicao, operacao)]} do item, ou None se a
    Pluggy recusou (o resto do pull segue; nada da carteira muda)."""
    if not hasattr(api, "list_investments"):
        return None
    try:
        positions = list(api.list_investments(pluggy_item_id) or [])
        operations = []
        for position in positions:
            if not isinstance(position, dict) or not position.get("id"):
                continue
            for raw in api.list_investment_transactions(position["id"]) or []:
                if isinstance(raw, dict):
                    operations.append((position, raw))
    except pluggy_client.PluggyError as exc:
        logger.warning(
            "Open Finance: investimentos recusados", extra={"status": exc.status, "error": str(exc)[:300]},
        )
        return None
    return {"positions": positions, "operations": operations}


# ---------------------------------------------------------------------------
# Puro: uma operacao da Pluggy
# ---------------------------------------------------------------------------

def _day(value):
    text = str(value or "")[:10]
    return text if parse_iso_date(text) else None


def expenses_total(value):
    """`expenses` e um numero ou um objeto de taxas (corretagem, emolumentos,
    IR na fonte...): a soma, nunca negativa."""
    if isinstance(value, dict):
        total = sum(safe_float(item) for item in value.values() if isinstance(item, (int, float)))
    else:
        total = safe_float(value)
    return rounded_money(max(total, 0))


def op_key(position, raw):
    if raw.get("id"):
        return OP_KEY_PREFIX + str(raw["id"])
    parts = [
        position.get("id"), _day(raw.get("tradeDate") or raw.get("date")), str(raw.get("type") or "").upper(),
        safe_float(raw.get("quantity")), safe_float(raw.get("amount")),
    ]
    return OP_KEY_PREFIX + ":".join(str(part) for part in parts)


def normalize_operation(position, raw):
    """Os campos de uma operacao, sem decidir nada."""
    quantity = abs(safe_float(raw.get("quantity")))
    amount = abs(safe_float(raw.get("amount")))
    price = abs(safe_float(raw.get("value")))
    if not price and quantity:
        price = amount / quantity
    return {
        "op_key": op_key(position, raw),
        "pluggy_investment_id": str(position.get("id")),
        "code": ticker_key(position.get("code") or "") or None,
        "name": (position.get("name") or "")[:120] or None,
        "pluggy_type": str(position.get("type") or "").upper() or None,
        "op_type": str(raw.get("type") or "").upper() or "UNKNOWN",
        "trade_date": _day(raw.get("tradeDate")) or _day(raw.get("date")),
        "quantity": quantity,
        "unit_price": price,
        "amount": amount,
        "net_amount": abs(safe_float(raw.get("netAmount"))) or None,
        "expenses": expenses_total(raw.get("expenses")),
    }


# ---------------------------------------------------------------------------
# Gravar
# ---------------------------------------------------------------------------

def equity_class(conn, current_user_id, ticker):
    """A classe do ativo que o dono ja tem com este ticker; senao a do catalogo."""
    row = conn.execute(
        f"""
        SELECT asset_class FROM assets
        WHERE user_id = ? AND ticker = ? AND asset_class IN ({', '.join('?' for _ in QUOTED_ASSET_CLASSES)})
        ORDER BY created_at, id LIMIT 1
        """,
        (current_user_id, ticker, *sorted(QUOTED_ASSET_CLASSES)),
    ).fetchone()
    if row:
        return row["asset_class"]
    entry = market_catalog.lookup(ticker)
    return entry["asset_class"] if entry else None


def _free_typed_rows(conn, current_user_id, asset_class, ticker, trade_date):
    """As operacoes do ativo a ate LINK_DAYS dias, nao ligadas a outra da Pluggy."""
    day = parse_iso_date(trade_date).date()
    return conn.execute(
        """
        SELECT it.id, it.transaction_date, it.quantity FROM investment_transactions it
        JOIN assets a ON a.id = it.asset_id AND a.user_id = it.user_id
        WHERE it.user_id = ? AND a.asset_class = ? AND a.ticker = ? AND it.transaction_date BETWEEN ? AND ?
          AND NOT EXISTS (
              SELECT 1 FROM open_finance_investment_operations o
              WHERE o.user_id = it.user_id AND o.investment_id = it.id
          )
        ORDER BY it.transaction_date, it.id
        """,
        (
            current_user_id, asset_class, ticker,
            (day - timedelta(days=LINK_DAYS)).isoformat(), (day + timedelta(days=LINK_DAYS)).isoformat(),
        ),
    ).fetchall()


def _typed_twin(conn, current_user_id, asset_class, ticker, signed_quantity, trade_date):
    """A mesma operacao ja lancada pelo dono (e nao ligada a outra da Pluggy)."""
    day = parse_iso_date(trade_date).date()
    rows = _free_typed_rows(conn, current_user_id, asset_class, ticker, trade_date)
    found = [row for row in rows if abs(safe_float(row["quantity"]) - signed_quantity) < QUANTITY_TOLERANCE]
    found.sort(key=lambda row: abs((parse_iso_date(row["transaction_date"]).date() - day).days))
    return found[0]["id"] if found else None


def _summed_twins(conn, current_user_id, asset_class, ticker, signed_quantity, trade_date):
    """As digitadas de mesmo sinal cujas quantidades somam a operacao (a menor
    combinacao, as de data mais perto primeiro), ou []."""
    day = parse_iso_date(trade_date).date()
    rows = [
        row for row in _free_typed_rows(conn, current_user_id, asset_class, ticker, trade_date)
        if (safe_float(row["quantity"]) > 0) == (signed_quantity > 0)
    ]
    rows.sort(key=lambda row: (abs((parse_iso_date(row["transaction_date"]).date() - day).days), row["id"]))
    rows = rows[:MAX_SUMMED_ROWS]
    for size in range(2, len(rows) + 1):
        for group in combinations(rows, size):
            if abs(sum(safe_float(row["quantity"]) for row in group) - signed_quantity) < QUANTITY_TOLERANCE:
                return [row["id"] for row in group]
    return []


def _insert_movement(conn, current_user_id, asset_class, op, provisional=False):
    """A operacao como POST /api/investments a gravaria (renda variavel, BRL)."""
    signed = op["quantity"] if op["op_type"] == "BUY" else -op["quantity"]
    validate_investment_movement(conn, current_user_id, asset_class, op["code"], signed)
    asset_id = get_or_create_asset(conn, current_user_id, asset_class, op["code"])
    ensure_outside_corporate_actions(conn, current_user_id, asset_id, op["trade_date"])
    metadata = {
        ("purchase_date" if signed > 0 else "sale_date"): op["trade_date"],
        "other_costs": op["expenses"],
        "source": "open_finance",
        "open_finance_operation": op["op_key"],
    }
    if signed < 0:
        metadata["sale_price"] = op["unit_price"]
    if op.get("net_amount"):
        # O que a corretora liquidou de fato (com taxas): o caixa usa este (049).
        metadata[SETTLEMENT_AMOUNT_KEY] = op["net_amount"]
    if provisional:
        metadata[PROVISIONAL_KEY] = True
    cash_account = None if provisional else portfolio_cash_account_id(conn, current_user_id)
    if cash_account:
        metadata[CASH_ACCOUNT_KEY] = cash_account
    movement_id = new_id()
    conn.execute(
        """
        INSERT INTO investment_transactions
        (id, user_id, asset_id, movement_type, quantity, unit_price, gross_amount, fee_amount,
         transaction_date, metadata)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            movement_id, current_user_id, asset_id, investment_movement_type(signed, metadata), signed,
            op["unit_price"], investment_gross_amount(signed, op["unit_price"]), investment_fee_amount(metadata),
            op["trade_date"], encode_metadata(metadata),
        ),
    )
    validate_asset_transaction_backing(conn, current_user_id, asset_id)
    if cash_account:
        movement = serialize_investment(fetch_investment_rows(conn, current_user_id, investment_id=movement_id)[0])
        sync_investment_cash_transaction(conn, current_user_id, movement)
    return movement_id


def _drop_provisional(conn, current_user_id, ticker):
    """A operacao de verdade chegou: as provisorias do ativo saem."""
    for row in conn.execute(
        """
        SELECT it.id, it.metadata FROM investment_transactions it
        JOIN assets a ON a.id = it.asset_id AND a.user_id = it.user_id
        WHERE it.user_id = ? AND a.ticker = ?
        """,
        (current_user_id, ticker),
    ).fetchall():
        if (parse_metadata_value(row["metadata"]) or {}).get(PROVISIONAL_KEY):
            conn.execute("DELETE FROM investment_transactions WHERE id = ? AND user_id = ?", (row["id"], current_user_id))


def _position_quantity_at(conn, current_user_id, op):
    """A quantidade da Pluggy no fim do dia da operacao: a posicao (D-1) menos
    as compras e vendas gravadas/ligadas entre o dia e a posicao. None sem
    posicao."""
    position = conn.execute(
        "SELECT quantity, position_date FROM open_finance_positions WHERE user_id = ? AND pluggy_investment_id = ?",
        (current_user_id, op["pluggy_investment_id"]),
    ).fetchone()
    if not position or position["quantity"] is None:
        return None
    later = 0.0
    for row in conn.execute(
        """
        SELECT op_type, quantity FROM open_finance_investment_operations
        WHERE user_id = ? AND code = ? AND state IN ('RECORDED', 'LINKED') AND trade_date > ? AND trade_date <= ?
          AND op_type IN ('BUY', 'SELL')
        """,
        (current_user_id, op["code"], op["trade_date"], position["position_date"] or "9999-12-31"),
    ).fetchall():
        quantity = safe_float(row["quantity"])
        later += quantity if row["op_type"] == "BUY" else -quantity
    return safe_float(position["quantity"]) - later


def _app_quantity_at(conn, current_user_id, ticker, day):
    row = conn.execute(
        f"""
        SELECT COALESCE(SUM(it.quantity), 0) AS quantity FROM investment_transactions it
        JOIN assets a ON a.id = it.asset_id AND a.user_id = it.user_id
        WHERE it.user_id = ? AND a.ticker = ? AND it.transaction_date <= ?
          AND a.asset_class IN ({', '.join('?' for _ in QUOTED_ASSET_CLASSES)})
        """,
        (current_user_id, ticker, day, *sorted(QUOTED_ASSET_CLASSES)),
    ).fetchone()
    return safe_float(row["quantity"])


def decide_custody(conn, current_user_id, op):
    """A TRANSFER de renda variavel (real: 14 em 2026-09-29, quantidade 0, o
    valor de mercado de cada ativo) registra a custodia do que o dono ja tem.
    Se o app tem no dia ao menos o que a Pluggy mostra, nada falta: DISMISSED
    `auto:custody` (decisao `investment_custody`, desfazivel). Senao espera,
    com a falta no motivo: a conferencia aponta a diferenca."""
    if not op["code"] or not op["trade_date"]:
        return "HELD", "incomplete", None
    expected = _position_quantity_at(conn, current_user_id, op)
    if expected is None:
        return "HELD", "custody:no_position", None
    held = _app_quantity_at(conn, current_user_id, op["code"], op["trade_date"])
    if held + QUANTITY_TOLERANCE < expected:
        return "HELD", f"custody:short {round(expected - held, 6)}", None
    op["auto_decision"] = {"kind": auto_decisions.INVESTMENT_CUSTODY, "detail": {
        "code": op["code"], "trade_date": op["trade_date"], "app_quantity": held, "pluggy_quantity": expected,
    }}
    return "DISMISSED", CUSTODY_REASON, None


def _cents(value):
    return int(round(safe_float(value) * 100))


def decide_equity_proceed(conn, current_user_id, op):
    """O INTEREST de uma acao (real: ITSA4 R$ 8,92, KLBN4 R$ 17,05) e o
    provento que o app ja calculou (026): LIGADO a ele (decisao
    `investment_proceed_link`), nunca um segundo. Sem um calculado que case,
    espera `proceed:unmatched`: gravar um provento daqui duplicaria o que a
    StatusInvest trouxer depois (com outra data com)."""
    if not op["code"] or not op["trade_date"] or op["amount"] <= 0:
        return "HELD", "incomplete", None, None
    day = parse_iso_date(op["trade_date"]).date()
    wanted = [_cents(op["amount"])] + ([_cents(op["net_amount"])] if op.get("net_amount") else [])
    best = None
    for row in conn.execute(
        f"""
        SELECT p.id, p.payment_date, p.gross_amount, p.net_amount FROM investment_proceeds p
        JOIN assets a ON a.id = p.asset_id AND a.user_id = p.user_id
        WHERE p.user_id = ? AND a.ticker = ? AND a.asset_class IN ({', '.join('?' for _ in QUOTED_ASSET_CLASSES)})
          AND substr(p.payment_date, 1, 10) BETWEEN ? AND ?
          AND NOT EXISTS (
              SELECT 1 FROM open_finance_investment_operations o WHERE o.user_id = p.user_id AND o.proceed_id = p.id
          )
        """,
        (
            current_user_id, op["code"], *sorted(QUOTED_ASSET_CLASSES),
            (day - timedelta(days=PROCEED_LINK_DAYS)).isoformat(), (day + timedelta(days=PROCEED_LINK_DAYS)).isoformat(),
        ),
    ).fetchall():
        theirs = [_cents(value) for value in (row["gross_amount"], row["net_amount"]) if value is not None]
        if not theirs:
            continue
        gap = min(abs(mine - other) for mine in wanted for other in theirs)
        if gap > PROCEED_LINK_CENTS:
            continue
        days = abs((parse_iso_date(str(row["payment_date"])[:10]).date() - day).days)
        key = (days, gap, row["id"])
        if best is None or key < best[0]:
            best = (key, row)
    if best is None:
        return "HELD", "proceed:unmatched", None, None
    row = best[1]
    op["auto_decision"] = {"kind": auto_decisions.INVESTMENT_PROCEED_LINK, "detail": {
        "code": op["code"], "trade_date": op["trade_date"], "amount": op["amount"],
        "payment_date": str(row["payment_date"])[:10], "proceed_net": row["net_amount"],
    }}
    return "LINKED", None, None, row["id"]


def decide_fund(conn, current_user_id, op):
    """Um fundo do banco (real: BB RF LP High e RF LP Tesouro Selic, compras,
    vendas e come-cotas por cotas). O dinheiro ja esta no app: cada aplicacao e
    resgate na conta do banco e um aporte/resgate (`BANK_INVESTMENT`). Com a
    posicao da Pluggy zerada hoje (nem cotas nem saldo), o fundo acabou e nada
    falta na carteira: DISMISSED `auto:closed_fund` (decisao desfazivel).
    Gravar o historico poria compras e vendas de cotas no resultado realizado
    (e no DARF), e o IR do fundo e retido na fonte. Com saldo, espera
    `fund:open`: a carteira ainda nao tem classe de fundo."""
    position = conn.execute(
        "SELECT quantity, balance FROM open_finance_positions WHERE user_id = ? AND pluggy_investment_id = ?",
        (current_user_id, op["pluggy_investment_id"]),
    ).fetchone()
    if not position or position["quantity"] is None or position["balance"] is None:
        return "HELD", "fund:no_position", None
    if abs(safe_float(position["quantity"])) > QUANTITY_TOLERANCE or abs(safe_float(position["balance"])) >= 0.01:
        return "HELD", "fund:open", None
    op["auto_decision"] = {"kind": auto_decisions.INVESTMENT_CLOSED_FUND, "detail": {
        "name": op["name"], "trade_date": op["trade_date"], "type": op["op_type"], "amount": op["amount"],
    }}
    return "DISMISSED", CLOSED_FUND_REASON, None


def is_equity_custody(op):
    return op["pluggy_type"] in EQUITY_TYPES and op["op_type"] == "TRANSFER"


def decide(conn, current_user_id, op):
    """(state, held_reason, investment_id[, proceed_id]) de uma operacao nova
    (ou segurada). Na soma de digitadas, as outras ficam em op["other_links"];
    uma decisao automatica (fase 2) fica em op["auto_decision"].
    Renda fixa (compra, resgate, cupom) vai por open_finance_fixed_income."""
    if reserve.is_reserve_text(op["name"]) or reserve.is_reserve_text(op["code"]):
        # O Tesouro Reserva e a Reserva do dono (services/reserve.py), nunca a
        # carteira: o dinheiro dele ja e a transferencia do banco.
        return "DISMISSED", RESERVE_REASON, None
    if op["pluggy_type"] == fixed_income_ops.PLUGGY_FIXED_INCOME:
        return fixed_income_ops.decide(conn, current_user_id, op)
    if is_equity_custody(op):
        return decide_custody(conn, current_user_id, op)
    if op["pluggy_type"] in EQUITY_TYPES and op["op_type"] == "INTEREST":
        return decide_equity_proceed(conn, current_user_id, op)
    if op["pluggy_type"] == PLUGGY_FUND:
        return decide_fund(conn, current_user_id, op)
    if op["op_type"] not in RECORDED_TYPES or op["pluggy_type"] not in EQUITY_TYPES:
        return "HELD", "type", None
    if not op["code"] or not op["trade_date"] or op["quantity"] <= 0 or op["unit_price"] <= 0:
        return "HELD", "incomplete", None
    asset_class = equity_class(conn, current_user_id, op["code"])
    if not asset_class:
        return "HELD", "unknown_asset", None
    _drop_provisional(conn, current_user_id, op["code"])
    signed = op["quantity"] if op["op_type"] == "BUY" else -op["quantity"]
    twin = _typed_twin(conn, current_user_id, asset_class, op["code"], signed, op["trade_date"])
    if twin:
        return "LINKED", None, twin
    summed = _summed_twins(conn, current_user_id, asset_class, op["code"], signed, op["trade_date"])
    if summed:
        op["other_links"] = summed[1:]
        return "LINKED", None, summed[0]
    conn.execute("SAVEPOINT open_finance_operation")
    try:
        movement_id = _insert_movement(conn, current_user_id, asset_class, op)
    except ValidationError as exc:
        conn.execute("ROLLBACK TO SAVEPOINT open_finance_operation")
        conn.execute("RELEASE SAVEPOINT open_finance_operation")
        reason = "corporate_action" if "evento" in str(exc) else "refused"
        return "HELD", f"{reason}: {str(exc)[:200]}", None
    conn.execute("RELEASE SAVEPOINT open_finance_operation")
    return "RECORDED", None, movement_id


def _save_positions(conn, current_user_id, of_item_id, positions):
    stamp = utc_timestamp()
    for raw in positions:
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        values = {
            "of_item_id": of_item_id,
            "code": ticker_key(raw.get("code") or "") or None,
            "name": (raw.get("name") or "")[:120] or None,
            "pluggy_type": str(raw.get("type") or "").upper() or None,
            "subtype": str(raw.get("subtype") or "").upper() or None,
            "quantity": safe_float(raw.get("quantity"), None),
            "unit_value": safe_float(raw.get("value"), None),
            "balance": safe_float(raw.get("balance"), None),
            "status": raw.get("status"),
            "position_date": _day(raw.get("date")),
            # Tudo o que a Pluggy disse da posicao (taxa, indexador, vencimento...),
            # menos as operacoes: o que grava a renda fixa le daqui.
            "raw": json.dumps({key: value for key, value in raw.items() if key != "transactions"},
                              ensure_ascii=False, sort_keys=True, default=str),
            "updated_at": stamp,
        }
        existing = conn.execute(
            "SELECT id FROM open_finance_positions WHERE user_id = ? AND pluggy_investment_id = ?",
            (current_user_id, str(raw["id"])),
        ).fetchone()
        if existing:
            conn.execute(
                f"UPDATE open_finance_positions SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ? AND user_id = ?",
                (*values.values(), existing["id"], current_user_id),
            )
        else:
            values.update({"id": new_id(), "user_id": current_user_id, "pluggy_investment_id": str(raw["id"])})
            conn.execute(
                f"INSERT INTO open_finance_positions ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
                tuple(values.values()),
            )


def _adopt_retired(conn, current_user_id, of_item_id, op):
    """The same operation as a disconnected connection brought it: connecting the
    broker again gives every position and operation another id, and the whole
    history was recorded a second time. The row (whatever its state) and its parts
    move to the new keys. One old row per operation; None without one."""
    old = conn.execute(
        """
        SELECT o.* FROM open_finance_investment_operations o
        JOIN open_finance_items i ON i.id = o.of_item_id AND i.user_id = o.user_id
        WHERE o.user_id = ? AND i.archived_at IS NOT NULL AND instr(o.op_key, '#') = 0
          AND COALESCE(o.pluggy_type, '') = COALESCE(?, '') AND o.op_type = ? AND o.trade_date = ?
          AND COALESCE(o.code, o.name, '') = COALESCE(?, ?, '')
          AND ABS(COALESCE(o.quantity, 0) - ?) < ? AND ABS(COALESCE(o.amount, 0) - ?) < 0.005
        ORDER BY o.created_at, o.id LIMIT 1
        """,
        (current_user_id, op["pluggy_type"], op["op_type"], op["trade_date"], op["code"], op["name"],
         op["quantity"], QUANTITY_TOLERANCE, op["amount"]),
    ).fetchone()
    if old is None:
        return None
    conn.execute(
        """
        UPDATE open_finance_investment_operations
        SET op_key = ? || substr(op_key, ?), pluggy_investment_id = ?, of_item_id = ?, updated_at = ?
        WHERE user_id = ? AND (op_key = ? OR substr(op_key, 1, ?) = ?)
        """,
        (op["op_key"], len(old["op_key"]) + 1, op["pluggy_investment_id"], of_item_id, utc_timestamp(),
         current_user_id, old["op_key"], len(old["op_key"] + PART_KEY), old["op_key"] + PART_KEY),
    )
    return conn.execute(
        "SELECT * FROM open_finance_investment_operations WHERE id = ? AND user_id = ?", (old["id"], current_user_id),
    ).fetchone()


def apply(conn, current_user_id, of_item_id, data, today):
    """Grava as posicoes e decide cada operacao nova (na ordem do pregao).
    Devolve {recorded, linked, held, dismissed}."""
    counts = {"recorded": 0, "linked": 0, "held": 0, "dismissed": 0}
    _save_positions(conn, current_user_id, of_item_id, data.get("positions") or [])
    operations = [normalize_operation(position, raw) for position, raw in data.get("operations") or []]
    # A compra e a transferencia de entrada (um lote) antes do resgate do mesmo dia.
    operations.sort(key=lambda op: (op["trade_date"] or "", 0 if op["op_type"] in ("BUY", "TRANSFER") else 1, op["op_key"]))
    # A custodia de renda variavel compara quantidades: decide depois de todas
    # as compras e vendas do pull.
    operations = [op for op in operations if not is_equity_custody(op)] + [
        op for op in operations if is_equity_custody(op)
    ]
    for op in operations:
        existing = conn.execute(
            "SELECT * FROM open_finance_investment_operations WHERE user_id = ? AND op_key = ?",
            (current_user_id, op["op_key"]),
        ).fetchone()
        if existing is None:
            existing = _adopt_retired(conn, current_user_id, of_item_id, op)
        if existing and existing["state"] in ("RECORDED", "LINKED"):
            if existing["investment_id"] is None and existing["proceed_id"] is None:
                # O dono apagou a operacao no Extrato: desfeita para sempre.
                conn.execute(
                    "UPDATE open_finance_investment_operations SET state = 'DISMISSED', updated_at = ? WHERE id = ? AND user_id = ?",
                    (utc_timestamp(), existing["id"], current_user_id),
                )
                counts["dismissed"] += 1
            continue
        if existing and existing["state"] == "DISMISSED":
            continue
        if existing and auto_decisions.was_undone(conn, current_user_id, None, OPERATIONS_TABLE, existing["id"]):
            # O dono desfez a decisao automatica: espera o "Lancar" dele.
            continue
        decided = decide(conn, current_user_id, op)
        state, reason, investment_id = decided[:3]
        proceed_id = decided[3] if len(decided) > 3 else None
        counts[state.lower()] += 1
        values = {key: op[key] for key in (
            "pluggy_investment_id", "code", "name", "pluggy_type", "op_type", "trade_date", "quantity",
            "unit_price", "amount", "net_amount", "expenses",
        )}
        values["trade_date"] = values["trade_date"] or today.isoformat()
        values.update({"state": state, "held_reason": reason, "investment_id": investment_id,
                       "proceed_id": proceed_id, "updated_at": utc_timestamp()})
        if existing:
            conn.execute(
                f"UPDATE open_finance_investment_operations SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ? AND user_id = ?",
                (*values.values(), existing["id"], current_user_id),
            )
        else:
            values.update({"id": new_id(), "user_id": current_user_id, "of_item_id": of_item_id,
                           "op_key": op["op_key"]})
            conn.execute(
                f"INSERT INTO open_finance_investment_operations ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
                tuple(values.values()),
            )
        decision = op.get("auto_decision")
        if decision:
            row_id = existing["id"] if existing else values["id"]
            auto_decisions.record(conn, current_user_id, decision["kind"], OPERATIONS_TABLE, row_id, {
                **decision["detail"], "op_key": op["op_key"], "state": state,
                "investment_id": investment_id, "proceed_id": proceed_id,
            })
        _link_parts(conn, current_user_id, of_item_id, op, today)
    return counts


def _link_parts(conn, current_user_id, of_item_id, op, today):
    """As outras digitadas de uma soma: linhas so para tira-las de outro vinculo."""
    for investment_id in op.get("other_links") or []:
        conn.execute(
            """
            INSERT OR IGNORE INTO open_finance_investment_operations
            (id, user_id, of_item_id, op_key, pluggy_investment_id, code, name, pluggy_type, op_type, trade_date,
             quantity, state, investment_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'LINKED', ?)
            """,
            (
                new_id(), current_user_id, of_item_id, f"{op['op_key']}{PART_KEY}{investment_id}",
                op["pluggy_investment_id"], op["code"], op["name"], op["pluggy_type"], op["op_type"],
                op["trade_date"] or today.isoformat(), investment_id,
            ),
        )


# ---------------------------------------------------------------------------
# Conferir
# ---------------------------------------------------------------------------

def _app_quantity(conn, current_user_id, ticker):
    row = conn.execute(
        f"""
        SELECT COALESCE(SUM(it.quantity), 0) AS quantity FROM investment_transactions it
        JOIN assets a ON a.id = it.asset_id AND a.user_id = it.user_id
        WHERE it.user_id = ? AND a.ticker = ? AND a.asset_class IN ({', '.join('?' for _ in QUOTED_ASSET_CLASSES)})
        """,
        (current_user_id, ticker, *sorted(QUOTED_ASSET_CLASSES)),
    ).fetchone()
    return safe_float(row["quantity"])


def fill_position_gaps(conn, current_user_id, today):
    """Cada ativo com mais na posicao da Pluggy do que as operacoes explicam ganha
    uma compra provisoria da diferenca. Devolve [{ticker, quantity, unit_price}]."""
    check = portfolio_check(conn, current_user_id, today)
    prices = {
        row["code"]: safe_float(row["unit_value"]) for row in conn.execute(
            "SELECT code, unit_value FROM open_finance_positions WHERE user_id = ?", (current_user_id,),
        ).fetchall()
    }
    filled = []
    for entry in (check or {}).get("positions", []):
        gap = safe_float(entry.get("expected_quantity")) - safe_float(entry.get("app_quantity"))
        if entry.get("matches") is not False or gap <= 0 or prices.get(entry["code"], 0) <= 0:
            continue
        asset_class = equity_class(conn, current_user_id, entry["code"])
        if not asset_class:
            continue
        _insert_movement(conn, current_user_id, asset_class, {
            "op_key": f"{OP_KEY_PREFIX}provisional:{entry['code']}", "op_type": "BUY", "code": entry["code"],
            "quantity": gap, "unit_price": prices[entry["code"]], "trade_date": today.isoformat(), "expenses": 0,
        }, provisional=True)
        filled.append({"ticker": entry["code"], "quantity": gap, "unit_price": prices[entry["code"]]})
    return filled


def _later_operations(conn, current_user_id, code, after_day):
    """Quantidade com sinal das operacoes gravadas/ligadas depois do dia da posicao."""
    total = 0.0
    for row in conn.execute(
        """
        SELECT op_type, quantity FROM open_finance_investment_operations
        WHERE user_id = ? AND code = ? AND state IN ('RECORDED', 'LINKED') AND trade_date > ?
        """,
        (current_user_id, code, after_day or "0000-00-00"),
    ).fetchall():
        quantity = safe_float(row["quantity"])
        total += quantity if row["op_type"] == "BUY" else -quantity
    return total


def portfolio_check(conn, current_user_id, today=None):
    """A carteira da corretora contra a do app, ou None sem dados da Pluggy.

    - `positions`: cada ativo de renda variavel, quantidade da Pluggy (do dia
      da posicao, D-1) mais as operacoes depois dela, contra a do app;
      renda fixa e Tesouro so com o valor (nunca marcados por ele).
    - `cash`: o saldo da conta da corretora na Pluggy contra o da Corretora no
      app ate o dia do saldo da Pluggy; `unsettled` e o que esta em transito.
    - `held`: operacoes que esperam o dono, com o motivo.
    """
    positions = conn.execute(
        """
        SELECT p.* FROM open_finance_positions p
        JOIN open_finance_items i ON i.id = p.of_item_id AND i.user_id = p.user_id
        WHERE p.user_id = ? AND i.archived_at IS NULL
        ORDER BY p.pluggy_type, p.code, p.name
        """,
        (current_user_id,),
    ).fetchall()
    if not positions:
        return None
    today = today or invoices.local_today()
    listed = []
    for row in positions:
        entry = {
            "code": row["code"], "name": row["name"], "type": row["pluggy_type"], "status": row["status"],
            "pluggy_quantity": row["quantity"], "balance": row["balance"], "position_date": row["position_date"],
        }
        if row["pluggy_type"] in EQUITY_TYPES and row["code"]:
            expected = safe_float(row["quantity"]) + _later_operations(
                conn, current_user_id, row["code"], row["position_date"],
            )
            app_quantity = _app_quantity(conn, current_user_id, row["code"])
            entry["app_quantity"] = app_quantity
            entry["expected_quantity"] = expected
            entry["matches"] = abs(app_quantity - expected) < QUANTITY_TOLERANCE
        listed.append(entry)
    prices = fixed_income_ops.treasury_prices()
    held = [
        {"op_key": row["op_key"], "code": row["code"], "name": row["name"], "type": row["op_type"],
         "pluggy_type": row["pluggy_type"], "trade_date": row["trade_date"], "quantity": row["quantity"],
         "amount": row["amount"], "reason": row["held_reason"],
         "prefill": held_prefill(conn, current_user_id, row, prices)}
        for row in conn.execute(
            """
            SELECT * FROM open_finance_investment_operations
            WHERE user_id = ? AND state = 'HELD' ORDER BY trade_date DESC, code LIMIT 100
            """,
            (current_user_id,),
        ).fetchall()
    ]
    return {
        "positions": listed,
        "mismatched_count": sum(1 for entry in listed if entry.get("matches") is False),
        "held": held,
        "cash": cash_check(conn, current_user_id, today),
    }


def held_prefill(conn, current_user_id, row, prices=None):
    """O que o "Lancar" de uma linha que espera abre preenchido (web e APK).

    `kind`: `operation` (POST /api/investments), `redemption` ou `proceed`
    (POST /api/investment-proceeds). O `op_key` vai no metadata: e o que deixa
    o lancamento passar pela Corretora da Pluggy e marca a linha RECORDED.
    `cash_account_id`: a Corretora na renda variavel (o bruto do pregao no
    extrato e COVERED: o caixa e da operacao), None na renda fixa (o dinheiro
    ja e uma linha do extrato da corretora)."""
    op_type = row["op_type"]
    day = row["trade_date"]
    quantity = safe_float(row["quantity"])
    amount = safe_float(row["amount"])
    expenses = safe_float(row["expenses"])
    metadata = {OP_KEY_METADATA: row["op_key"]}
    if row["pluggy_type"] == open_finance_crypto.PLUGGY_TYPE:
        return open_finance_crypto.prefill(row, OP_KEY_METADATA)
    if row["pluggy_type"] == fixed_income_ops.PLUGGY_FIXED_INCOME:
        raw = fixed_income_ops.raw_position(conn, current_user_id, row["pluggy_investment_id"])
        terms = fixed_income_ops.partial_terms(raw, prices)
        name = terms["ticker"] or row["name"]
        treasury = terms["metadata"].get("fixed_income_type") == "TESOURO"
        if op_type == "INTEREST":
            lots = fixed_income_ops.title_lots(conn, current_user_id, row["pluggy_investment_id"])
            return {"kind": "proceed", "proceeds_type": "INTEREST", "ticker_or_name": name,
                    "asset_id": lots[0]["asset_id"] if lots else None,
                    "payment_date": day, "gross_amount": amount, "metadata": metadata}
        if op_type not in ("BUY", "SELL"):
            return None
        if op_type == "SELL":
            return {"kind": "redemption", "ticker_or_name": name, "date": day, "amount": amount,
                    "metadata": metadata, "cash_account_id": None}
        if treasury and quantity > 0:
            metadata["treasury_units"] = quantity
        return {"kind": "operation", "asset_class": "FIXED_INCOME", "treasury": treasury, "ticker_or_name": name,
                "quantity": 1, "average_price": amount + expenses,
                "metadata": {**terms["metadata"], "purchase_date": day, "other_costs": expenses, **metadata},
                "cash_account_id": None}
    if op_type not in RECORDED_TYPES:
        return None
    signed = -quantity if op_type == "SELL" else quantity
    metadata.update({("sale_date" if signed < 0 else "purchase_date"): day, "other_costs": expenses})
    if signed < 0:
        metadata["sale_price"] = safe_float(row["unit_price"])
    return {"kind": "operation", "asset_class": equity_class(conn, current_user_id, row["code"]) if row["code"] else None,
            "treasury": False, "ticker_or_name": row["code"] or row["name"], "quantity": signed,
            "average_price": safe_float(row["unit_price"]), "metadata": metadata,
            "cash_account_id": portfolio_cash_account_id(conn, current_user_id)}


def undo_decision(conn, current_user_id, decision):
    """O "Desfazer" de uma decisao da carteira: a custodia e o provento ligado
    voltam a esperar o dono (HELD `undone`, com o "Lancar"); o que foi gravado
    (a compra de custodia, a taxa deduzida) se desfaz apagando a operacao no
    Extrato, que a deixa DISMISSED para sempre (ValueError aqui)."""
    if decision["kind"] not in auto_decisions.INVESTMENT_UNDO_TO_HELD:
        raise ValueError("Apague a operacao no Extrato: ela nao volta.")
    conn.execute(
        """
        UPDATE open_finance_investment_operations
        SET state = 'HELD', held_reason = ?, investment_id = NULL, proceed_id = NULL, updated_at = ?
        WHERE id = ? AND user_id = ?
        """,
        (UNDONE_REASON, utc_timestamp(), decision["target_id"], current_user_id),
    )


def held_operation(conn, current_user_id, key):
    """A linha HELD deste usuario com este op_key, ou None."""
    if not isinstance(key, str) or not key.startswith(OP_KEY_PREFIX):
        return None
    return conn.execute(
        "SELECT * FROM open_finance_investment_operations WHERE user_id = ? AND op_key = ? AND state = 'HELD'",
        (current_user_id, key),
    ).fetchone()


def complete_held(conn, current_user_id, key, investment_id=None, proceed_id=None):
    """O dono lancou a linha que esperava: ela fica RECORDED com o que ele gravou,
    na mesma transacao. Um cupom lancado assim adota a linha do extrato que ja o
    pagou (nunca dois lancamentos). Recusa (ValidationError) um op_key que nao e
    uma linha HELD deste usuario."""
    row = held_operation(conn, current_user_id, key)
    if not row:
        raise ValidationError(UNKNOWN_HELD_MESSAGE)
    conn.execute(
        """
        UPDATE open_finance_investment_operations
        SET state = 'RECORDED', held_reason = NULL, investment_id = ?, proceed_id = ?, updated_at = ?
        WHERE id = ? AND user_id = ? AND state = 'HELD'
        """,
        (investment_id, proceed_id, utc_timestamp(), row["id"], current_user_id),
    )
    if proceed_id:
        broker_statement.adopt_proceed_line(conn, current_user_id, proceed_id)


def cash_check(conn, current_user_id, today):
    """O caixa da corretora na Pluggy contra o da Corretora no app (049).

    O lancamento de cada operacao fica na data da liquidacao, entao o app se
    compara so com o que esta datado ate o dia do saldo da Pluggy; `unsettled`
    e o que ainda esta em transito (operacoes e proventos depois de hoje).
    """
    view = broker_settlement(conn, current_user_id, today)
    if not view or not view["pluggy"] or view["pluggy"]["app_balance"] is None:
        return None
    pluggy = view["pluggy"]
    return {
        "pluggy_balance": pluggy["balance"],
        "app_balance": pluggy["app_balance"],
        "as_of": pluggy["as_of"],
        "difference": pluggy["difference"],
        "unsettled": view["in_transit_total"],
        "unexplained": pluggy["difference"],
    }


def recorded_any(result):
    return bool(result) and bool(result.get("recorded"))
