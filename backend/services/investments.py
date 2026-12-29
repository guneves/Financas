"""Movimentacoes de investimento: ativos, leitura, validacao e o caixa ligado.

Uma movimentacao (compra, venda, resgate) e uma linha de
`investment_transactions`: quantidade negativa e venda, e o resgate de renda
fixa vem marcado no metadata (`is_redemption`). Ela chega ao extrato quando
`metadata.cash_account_id` tem a conta: entao existe exatamente um lancamento
em `transactions` com `source_type = INVESTMENT_CASH_SOURCE_TYPE` nessa conta
(`sync_investment_cash_transaction()`). Sem a conta nada e gravado.
`investment_cash_account_id()` e a regra e `resolve_investment_cash_account()`
valida a conta antes de gravar.

A conta da carteira (dono, 2026-10-17): uma conta do tipo Corretora
(`BROKERAGE`) e a conta da carteira, e a operacao criada sem a chave sai dela
(`portfolio_cash_account_id()`). `cash_account_id: null` e a marca "nao
descontar de nenhuma conta".
`validate_asset_transaction_backing()` recusa a mudanca que deixaria uma venda
ou resgate sem compra que a cubra.

Moeda (018): um ativo em moeda estrangeira guarda quantidade, precos e
cotacoes na moeda dele, e cada operacao o cambio da data em
`metadata.fx_rate`. `fetch_investments()` — o fluxo que o resultado realizado,
a carteira e a evolucao leem — entrega tudo convertido para reais (e com o
custo medio de cada venda, `apply_average_cost()`): custo pelo cambio de cada
compra, valor atual pelo cambio de hoje (a regra do IR para ativo no
exterior). O caixa ligado tambem sai em reais. As telas de operacao leem
`fetch_investment_rows()`, na moeda original.
"""

from functools import lru_cache
import json
import math

from asset_classes import ASSET_CLASS_LABELS, CRYPTO_ASSETS, QUOTED_ASSET_CLASSES, crypto_ticker, is_crypto_asset
from dates import local_now, parse_iso_date
from db import encode_metadata, get_db, new_id, parse_metadata_value, row_to_dict
import market_catalog
from money import rounded_money
from services.accounts import fetch_account
from services import market_listing
from services.fx import BASE_CURRENCY, FxUnavailable, normalize_currency, rate_on
from services.prices import ticker_key
from services.settlement import SETTLEMENT_DATE_KEY, settlement_amount, settlement_date
from source_types import INVESTMENT_CASH_SOURCE_TYPE
from validators import MAX_YEAR, MIN_YEAR, ValidationError, ensure_valid_text, safe_float


# O texto em transactions.category do caixa de uma operacao (039): um rotulo,
# sem category_id, como a "Transferencia" das transferencias. Investimento nao
# e categoria; o source_type e que diz o que a linha e.
INVESTMENT_CASH_LABELS = {"EXPENSE": "Aporte", "INCOME": "Resgate"}
# Chave do metadata da movimentacao: a conta do lancamento ligado.
CASH_ACCOUNT_KEY = "cash_account_id"


def ensure_asset_owner(conn, current_user_id, asset_id):
    asset = conn.execute(
        """
        SELECT id, user_id, asset_class, ticker, name
        FROM assets
        WHERE id = ? AND user_id = ?
        """,
        (asset_id, current_user_id),
    ).fetchone()
    if not asset:
        raise ValidationError("Ativo nao encontrado.")
    return asset


def serialize_investment(row):
    item = row_to_dict(row)
    if item:
        item["metadata"] = parse_metadata_value(item.get("metadata"))
        if "current_quote_metadata" in item:
            item["current_quote_metadata"] = parse_metadata_value(item.get("current_quote_metadata"))
        if "realized_metadata" in item:
            item["realized_metadata"] = parse_metadata_value(item.get("realized_metadata"))
    return item


def investment_metadata_dict(value):
    """O metadata de um pedido: objeto, ou o texto JSON de um. No texto, a metade de
    um emoji so aparece depois de lido, e o corpo do pedido ja passou.

    Um texto que nao e um objeto e recusado: seria gravado como veio, e um "[[[..."
    comprido demais so estoura a pilha (RecursionError) em algumas maquinas."""
    if not value or not isinstance(value, str):
        return parse_metadata_value(value)
    try:
        metadata = json.loads(value)
    except (ValueError, RecursionError):
        metadata = None
    if not isinstance(metadata, dict):
        raise ValidationError("Metadata deve ser um objeto valido.")
    return ensure_valid_text(metadata)


@lru_cache(maxsize=16384)
def iso_day(text):
    """AAAA-MM-DD do comeco do texto, ou None. Com memoria: cada tela le a data de
    cada operacao varias vezes, e o strptime era um quinto do tempo da Posicao."""
    parsed = parse_iso_date(text)
    return parsed.strftime("%Y-%m-%d") if parsed else None


def investment_transaction_date(metadata, created_at=None):
    metadata = metadata or {}
    for key in ("redemption_date", "sale_date", "purchase_date"):
        day = iso_day(str(metadata.get(key) or "")[:10])
        if day:
            return day

    return iso_day(str(created_at or "")[:10]) or local_now().strftime("%Y-%m-%d")


MOVEMENT_DATE_KEYS = ("redemption_date", "sale_date", "purchase_date", SETTLEMENT_DATE_KEY)
# Teto de quantidade e de preco de uma operacao: acima disso e digitacao, e o
# custo (quantidade x preco) virava infinito, o resultado realizado NaN e o
# banco recusava a gravacao — de toda operacao seguinte do dono.
MAX_MOVEMENT_NUMBER = 1_000_000_000_000
MOVEMENT_NUMBER_KEYS = ("other_costs", "sale_price", "treasury_units", "fx_rate", "settlement_amount")


def validate_movement_metadata(metadata):
    """As datas e os valores do metadata de uma operacao, antes de gravar.

    A data vinha sem validacao: um texto qualquer virava a data de hoje sem
    aviso, e "0999-01-01" era gravado como "999-01-01" (o strftime do Linux),
    o que derrubava o relatorio de IR.
    """
    metadata = metadata or {}
    for key in MOVEMENT_DATE_KEYS:
        value = metadata.get(key)
        if value in (None, ""):
            continue
        parsed = parse_iso_date(value) if isinstance(value, str) else None
        if not parsed or not MIN_YEAR <= parsed.year <= MAX_YEAR:
            raise ValidationError("Data da operacao deve estar no formato AAAA-MM-DD.")
    settles = parse_iso_date(metadata.get(SETTLEMENT_DATE_KEY))
    traded = next((parse_iso_date(metadata.get(key)) for key in MOVEMENT_DATE_KEYS[:3] if metadata.get(key)), None)
    if settles and traded and settles < traded:
        raise ValidationError("A liquidacao nao pode ser antes da operacao.")
    for key in MOVEMENT_NUMBER_KEYS:
        value = metadata.get(key)
        if value in (None, ""):
            continue
        number = safe_float(value, None) if not isinstance(value, bool) else None
        if number is None or not math.isfinite(number) or abs(number) > MAX_MOVEMENT_NUMBER:
            raise ValidationError("Valor invalido na operacao.")


def investment_movement_type(quantity, metadata):
    metadata = metadata or {}
    if metadata.get("is_redemption"):
        return "REDEMPTION"
    if safe_float(quantity) < 0:
        return "SELL"
    return "BUY"


def investment_fee_amount(metadata):
    return max(safe_float((metadata or {}).get("other_costs")), 0)


def investment_gross_amount(quantity, unit_price):
    return abs(safe_float(quantity) * safe_float(unit_price))


def investment_sale_price(investment, metadata):
    sale_price = safe_float((metadata or {}).get("sale_price"), None)
    if sale_price is not None and math.isfinite(sale_price) and sale_price > 0:
        return sale_price

    current_price = safe_float(investment.get("current_price"), None)
    if current_price is not None and math.isfinite(current_price) and current_price > 0:
        return current_price

    return safe_float(investment.get("average_price"))


def investment_cash_amount(investment):
    metadata = investment.get("metadata") or {}
    movement_type = investment.get("movement_type") or investment_movement_type(
        investment.get("quantity"),
        metadata,
    )
    quantity = safe_float(investment.get("quantity"))
    unit_price = safe_float(investment.get("average_price"))
    fees = investment_fee_amount(metadata)

    if movement_type == "BUY":
        amount = abs(quantity * unit_price)
    elif movement_type == "SELL":
        amount = (abs(quantity) * investment_sale_price(investment, metadata)) - fees
    elif movement_type == "REDEMPTION":
        amount = safe_float(investment.get("current_price"), abs(quantity * unit_price)) - fees
    else:
        return None

    if not math.isfinite(amount) or amount <= 0:
        return None
    return rounded_money(amount)


def investment_cash_type(investment):
    movement_type = investment.get("movement_type") or investment_movement_type(
        investment.get("quantity"),
        investment.get("metadata") or {},
    )
    if movement_type == "BUY":
        return "EXPENSE"
    if movement_type in {"SELL", "REDEMPTION"}:
        return "INCOME"
    return None


def investment_cash_description(investment):
    movement_type = investment.get("movement_type") or investment_movement_type(
        investment.get("quantity"),
        investment.get("metadata") or {},
    )
    ticker = ticker_key(investment.get("ticker_or_name"))
    labels = {
        "BUY": "Compra de investimento",
        "SELL": "Venda de investimento",
        "REDEMPTION": "Resgate de investimento",
    }
    return f"{labels.get(movement_type, 'Movimento de investimento')}: {ticker}"


def investment_cash_date(investment):
    """A data do lancamento ligado: a liquidacao da operacao."""
    trade_date = investment.get("transaction_date") or investment_transaction_date(
        investment.get("metadata") or {},
        investment.get("created_at"),
    )
    return settlement_date(
        str(trade_date)[:10],
        investment.get("asset_class"),
        investment.get("asset_currency") or BASE_CURRENCY,
        investment.get("metadata"),
        ticker_key(investment.get("ticker_or_name")),
    )


def investment_cash_metadata(investment):
    return {
        "asset_id": investment.get("asset_id"),
        "asset_class": investment.get("asset_class"),
        "ticker": ticker_key(investment.get("ticker_or_name")),
        "movement_type": investment.get("movement_type"),
    }


def investment_cash_account_id(metadata):
    """A conta do lancamento ligado, ou None quando a operacao fica fora do extrato."""
    value = (metadata or {}).get(CASH_ACCOUNT_KEY)
    if not isinstance(value, str):
        return None
    return value.strip() or None


PORTFOLIO_ACCOUNT_TYPE = "BROKERAGE"


def portfolio_cash_account_id(conn, current_user_id):
    """A conta da carteira: a primeira conta Corretora ativa em reais, ou None.

    Mesma ordem da lista de contas (`account_balance_rows()`: padrao primeiro,
    depois o nome), que e a ordem em que a tela escolhe a mesma conta.
    """
    for row in conn.execute(
        """
        SELECT id, currency FROM accounts
        WHERE user_id = ? AND type = ? AND archived_at IS NULL
        ORDER BY is_default DESC, name COLLATE NOCASE
        """,
        (current_user_id, PORTFOLIO_ACCOUNT_TYPE),
    ).fetchall():
        if normalize_currency(row["currency"]) == BASE_CURRENCY:
            return row["id"]
    return None


def resolve_investment_cash_account(conn, current_user_id, metadata, previous_account_id=None):
    """Valida `metadata.cash_account_id` e devolve o id (None = fora do extrato).

    A conta tem que ser do usuario, em reais (o lancamento ligado e sempre em
    reais) e ativa — a nao ser que ja fosse a conta da operacao
    (`previous_account_id`): arquivar a conta depois nao trava a edicao.
    """
    value = (metadata or {}).get(CASH_ACCOUNT_KEY)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise ValidationError("Conta do extrato invalida.")
    account_id = value.strip()
    account = fetch_account(conn, current_user_id, account_id)
    if not account:
        raise ValidationError("Conta do extrato nao encontrada.")
    if account["archived_at"] and account_id != previous_account_id:
        raise ValidationError("Conta do extrato esta arquivada.")
    if normalize_currency(account["currency"]) != BASE_CURRENCY:
        raise ValidationError("O lancamento no extrato e em reais: escolha uma conta em reais.")
    return account_id


def with_investment_cash_account(metadata, account_id):
    """O metadata com a conta ja validada, ou sem a chave quando nao ha conta."""
    cleaned = {key: value for key, value in (metadata or {}).items() if key != CASH_ACCOUNT_KEY}
    if account_id:
        cleaned[CASH_ACCOUNT_KEY] = account_id
    return cleaned


def investment_cash_receipt_count(conn, current_user_id, investment_id):
    """Comprovantes presos ao lancamento ligado: tirar a operacao do extrato os apagaria."""
    row = conn.execute(
        """
        SELECT COUNT(*) AS total
        FROM transaction_attachments ta
        JOIN transactions t
          ON t.id = ta.transaction_id
         AND t.user_id = ta.user_id
        WHERE ta.user_id = ?
          AND t.source_type = ?
          AND t.source_id = ?
        """,
        (current_user_id, INVESTMENT_CASH_SOURCE_TYPE, investment_id),
    ).fetchone()
    return row["total"] if row else 0


def sync_investment_cash_transaction(conn, current_user_id, investment):
    """Deixa o lancamento ligado igual a movimentacao.

    Devolve True quando a operacao ficou com lancamento no extrato. Quem grava
    recusa a operacao que pede o extrato e nao tem valor a lancar (False com a
    conta no metadata), para a chave nunca dizer "no extrato" sem linha la.
    """
    # Fora do extrato: sem lancamento (e sem buscar cambio para ele).
    account_id = investment_cash_account_id(investment.get("metadata"))
    if not account_id:
        if investment.get("id"):
            delete_investment_cash_transaction(conn, current_user_id, investment["id"])
        return False
    # O caixa e em reais: operacao em moeda estrangeira converte pelo cambio dela.
    if normalize_currency(investment.get("asset_currency")) != BASE_CURRENCY:
        rate = movement_fx_rate(conn, current_user_id, investment)
        investment = convert_movement_to_brl(investment, rate, rate)
    amount = investment_cash_amount(investment)
    cash_type = investment_cash_type(investment)
    if amount is not None:
        # O valor liquidado de verdade (taxas, LIQ BOLSA) manda sobre a conta.
        amount = settlement_amount(investment.get("metadata")) or amount
    investment_id = investment.get("id")
    if not investment_id:
        return False

    if amount is None or cash_type is None:
        conn.execute(
            """
            DELETE FROM transactions
            WHERE user_id = ? AND source_type = ? AND source_id = ?
            """,
            (current_user_id, INVESTMENT_CASH_SOURCE_TYPE, investment_id),
        )
        return False

    # O caixa mexe na liquidacao (D+2 na B3), nao no pregao (049).
    transaction_date = investment_cash_date(investment)
    description = investment_cash_description(investment)
    metadata = investment_cash_metadata(investment)

    existing = conn.execute(
        """
        SELECT id FROM transactions
        WHERE user_id = ? AND source_type = ? AND source_id = ?
        """,
        (current_user_id, INVESTMENT_CASH_SOURCE_TYPE, investment_id),
    ).fetchone()

    if existing:
        # A conta tambem: trocar a conta move o mesmo lancamento.
        conn.execute(
            """
            UPDATE transactions
            SET account_id = ?,
                amount = ?,
                date = ?,
                category = ?,
                category_id = NULL,
                description = ?,
                type = ?,
                metadata = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                account_id,
                amount,
                transaction_date,
                INVESTMENT_CASH_LABELS[cash_type],
                description,
                cash_type,
                encode_metadata(metadata),
                existing["id"],
                current_user_id,
            ),
        )
        return True

    conn.execute(
        """
        INSERT INTO transactions
        (id, user_id, account_id, amount, date, category, description, type, source_type, source_id, metadata)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            f"cash:{investment_id}",
            current_user_id,
            account_id,
            amount,
            transaction_date,
            INVESTMENT_CASH_LABELS[cash_type],
            description,
            cash_type,
            INVESTMENT_CASH_SOURCE_TYPE,
            investment_id,
            encode_metadata(metadata),
        ),
    )
    return True


def resync_investment_cash_dates(conn, current_user_id):
    """Leva cada lancamento ligado para a data (e o valor) da liquidacao (049).

    Idempotente; so regrava a operacao cujo lancamento esta fora do lugar, para
    a leitura nao refazer o cambio de toda operacao em moeda estrangeira.
    """
    cash_rows = {
        row["source_id"]: row
        for row in conn.execute(
            "SELECT source_id, date, amount FROM transactions WHERE user_id = ? AND source_type = ?",
            (current_user_id, INVESTMENT_CASH_SOURCE_TYPE),
        ).fetchall()
    }
    changed = 0
    for row in fetch_investment_rows(conn, current_user_id):
        current = cash_rows.get(row["id"])
        if not current:
            continue
        investment = serialize_investment(row)
        expected_amount = settlement_amount(investment.get("metadata"))
        if str(current["date"])[:10] == investment_cash_date(investment) and (
            expected_amount is None or rounded_money(current["amount"]) == expected_amount
        ):
            continue
        sync_investment_cash_transaction(conn, current_user_id, investment)
        changed += 1
    return changed


def delete_investment_cash_transaction(conn, current_user_id, investment_id):
    conn.execute(
        """
        DELETE FROM transactions
        WHERE user_id = ? AND source_type = ? AND source_id = ?
        """,
        (current_user_id, INVESTMENT_CASH_SOURCE_TYPE, investment_id),
    )


def investment_gross_proceeds(investment, metadata):
    movement_type = investment.get("movement_type") or investment_movement_type(
        investment.get("quantity"),
        metadata,
    )
    quantity = abs(safe_float(investment.get("quantity")))
    if movement_type == "SELL":
        return quantity * investment_sale_price(investment, metadata)
    if movement_type == "REDEMPTION":
        return safe_float(
            investment.get("current_price"),
            abs(quantity * safe_float(investment.get("average_price"))),
        )
    return 0


def investment_operation_date(investment):
    return investment_transaction_date(
        investment.get("metadata") or {},
        investment.get("transaction_date") or investment.get("created_at"),
    )


def asset_display_name(asset_class, ticker, ticker_or_name):
    if is_crypto_asset(asset_class, ticker):
        return CRYPTO_ASSETS[crypto_ticker(ticker)]["name"]
    return ticker or ticker_or_name


def get_or_create_asset(conn, current_user_id, asset_class, ticker_or_name, currency=BASE_CURRENCY):
    ticker = ticker_key(ticker_or_name)
    currency = normalize_currency(currency)
    row = conn.execute(
        """
        SELECT id, currency FROM assets
        WHERE user_id = ? AND asset_class = ? AND ticker = ?
        """,
        (current_user_id, asset_class, ticker),
    ).fetchone()
    if row:
        if normalize_currency(row["currency"]) != currency:
            raise ValidationError(
                f"{ticker} ja esta na carteira em {normalize_currency(row['currency'])}; "
                "lance a operacao na mesma moeda."
            )
        return row["id"]

    asset_id = new_id()
    conn.execute(
        """
        INSERT INTO assets
        (id, user_id, asset_class, ticker, name, currency)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (asset_id, current_user_id, asset_class, ticker, asset_display_name(asset_class, ticker, ticker_or_name), currency),
    )
    return asset_id


def movement_fx_rate(conn, current_user_id, investment, fallback=None):
    """Cambio da operacao: o informado (metadata.fx_rate) ou a PTAX da data."""
    currency = normalize_currency(investment.get("asset_currency"))
    if currency == BASE_CURRENCY:
        return 1.0
    stored = safe_float((investment.get("metadata") or {}).get("fx_rate"), None)
    if stored and stored > 0:
        return stored
    try:
        return rate_on(conn, current_user_id, currency, investment_operation_date(investment))
    except FxUnavailable:
        if fallback:
            return fallback
        raise


def convert_movement_to_brl(investment, movement_rate, today_rate):
    """A mesma operacao em reais. Os valores originais ficam em native_*."""
    item = dict(investment)
    metadata = dict(item.get("metadata") or {})
    item["native_currency"] = normalize_currency(item.get("asset_currency"))
    item["native_average_price"] = item.get("average_price")
    item["native_current_price"] = item.get("current_price")
    item["fx_rate"] = movement_rate
    item["fx_rate_today"] = today_rate
    item["average_price"] = safe_float(item.get("average_price")) * movement_rate
    if item.get("current_price") is not None:
        # No resgate o "preco atual" e o valor resgatado: cambio da data dele.
        rate = movement_rate if metadata.get("is_redemption") else today_rate
        item["current_price"] = safe_float(item.get("current_price")) * rate
    for key in ("gross_amount", "fee_amount"):
        if item.get(key) is not None:
            item[key] = safe_float(item.get(key)) * movement_rate
    for key in ("sale_price", "other_costs", "fee_amount"):
        if metadata.get(key) not in (None, ""):
            metadata[key] = safe_float(metadata.get(key)) * movement_rate
    item["metadata"] = metadata
    return item


def investments_in_brl(conn, current_user_id, investments):
    """Converte a lista inteira; um cambio de hoje por moeda."""
    today_rates = {}
    converted = []
    for investment in investments:
        currency = normalize_currency(investment.get("asset_currency"))
        if currency == BASE_CURRENCY:
            converted.append(investment)
            continue
        if currency not in today_rates:
            try:
                today_rates[currency] = rate_on(conn, current_user_id, currency)
            except FxUnavailable:
                today_rates[currency] = None
        movement_rate = movement_fx_rate(conn, current_user_id, investment, fallback=today_rates[currency])
        today_rate = today_rates[currency] or movement_rate
        converted.append(convert_movement_to_brl(investment, movement_rate, today_rate))
    return converted


def apply_average_cost(investments):
    """Custo medio ponderado, a regra da Receita para acoes, FIIs, ETFs e BDRs
    (Lei 8.981/1995, art. 72, par. 2o; IN RFB 1.585/2015, art. 58).

    Anota cada operacao (a lista e alterada e devolvida, na mesma ordem):

    - `cost_amount`: quanto o custo da posicao muda. Compra: + quantidade x
      preco (o preco da compra ja traz os custos dela). Venda: - quantidade x o
      custo medio daquele momento — vender nao muda o custo medio do que fica;
    - `average_cost`: na venda, esse custo medio por cota.

    O preco gravado na linha da venda (o que a tela ou a API mandou: o preco
    medio da hora ou o proprio preco de venda) nao entra na conta. Assim a
    Posicao, a evolucao, o resultado realizado e Bens e Direitos partem do mesmo
    custo, e editar uma compra antiga corrige as vendas seguintes.

    Renda fixa segue por titulo: `cost_amount` e quantidade x preco, como gravado.
    """
    state = {}
    for investment in sorted(investments, key=movement_sort_key):
        quantity = safe_float(investment.get("quantity"))
        unit_price = safe_float(investment.get("average_price"))
        if investment.get("asset_class") == "FIXED_INCOME" or not investment.get("asset_id"):
            investment["cost_amount"] = quantity * unit_price
            continue
        position = state.setdefault(str(investment["asset_id"]), {"quantity": 0.0, "cost": 0.0})
        if quantity > 0:
            position["quantity"] += quantity
            position["cost"] += quantity * unit_price
            investment["cost_amount"] = quantity * unit_price
            continue
        sold = abs(quantity)
        held = position["quantity"]
        # Venda sem compra antes (nao deveria existir: a validacao recusa) fica
        # com o preco gravado na propria linha.
        average = position["cost"] / held if held > 0.000001 else unit_price
        investment["average_cost"] = average
        investment["cost_amount"] = -sold * average
        position["quantity"] = held - sold
        position["cost"] -= sold * average
        if position["quantity"] <= 0.000001:
            position["quantity"] = 0.0
            position["cost"] = 0.0
    return investments


def fetch_investment_rows(conn, current_user_id, *, investment_id=None, order_by="it.created_at", direction="ASC"):
    query = """
        SELECT
            it.id,
            it.user_id,
            it.asset_id,
            a.asset_class,
            a.ticker AS ticker_or_name,
            a.currency AS asset_currency,
            it.quantity,
            it.unit_price AS average_price,
            COALESCE(
                (
                    SELECT pq.price
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id = it.id
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                ),
                (
                    SELECT pq.price
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id IS NULL
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                ),
                it.unit_price
            ) AS current_price,
            COALESCE(
                (
                    SELECT pq.id
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id = it.id
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                ),
                (
                    SELECT pq.id
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id IS NULL
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                )
            ) AS current_quote_id,
            COALESCE(
                (
                    SELECT pq.quoted_at
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id = it.id
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                ),
                (
                    SELECT pq.quoted_at
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id IS NULL
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                )
            ) AS current_quote_quoted_at,
            COALESCE(
                (
                    SELECT pq.source
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id = it.id
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                ),
                (
                    SELECT pq.source
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id IS NULL
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                )
            ) AS current_quote_source,
            COALESCE(
                (
                    SELECT pq.metadata
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id = it.id
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                ),
                (
                    SELECT pq.metadata
                    FROM price_quotes pq
                    WHERE pq.user_id = it.user_id
                      AND pq.asset_id = it.asset_id
                      AND pq.transaction_id IS NULL
                    ORDER BY pq.quoted_at DESC, pq.created_at DESC
                    LIMIT 1
                )
            ) AS current_quote_metadata,
            it.metadata,
            it.movement_type,
            it.gross_amount,
            it.fee_amount,
            it.transaction_date,
            it.created_at,
            it.updated_at,
            rr.quantity AS realized_quantity,
            rr.average_cost AS realized_average_cost,
            rr.gross_proceeds AS realized_gross_proceeds,
            rr.fee_amount AS realized_fee_amount,
            rr.net_proceeds AS realized_net_proceeds,
            rr.net_unit_price AS realized_net_unit_price,
            rr.cost_basis AS realized_cost_basis,
            rr.realized_profit,
            rr.profitability_percent AS realized_profitability_percent,
            rr.tax_rate AS realized_tax_rate,
            rr.tax_amount AS realized_tax_amount,
            rr.net_profit_after_tax AS realized_net_profit_after_tax,
            rr.operation_date AS realized_operation_date,
            rr.metadata AS realized_metadata
        FROM investment_transactions it
        JOIN assets a ON a.id = it.asset_id
        LEFT JOIN investment_realized_results rr
          ON rr.user_id = it.user_id
         AND rr.source_transaction_id = it.id
        WHERE it.user_id = ?
    """
    params = [current_user_id]
    if investment_id:
        query += " AND it.id = ?"
        params.append(investment_id)
    query += f" ORDER BY {order_by} {direction}"
    return conn.execute(query, params).fetchall()


def fetch_investments(current_user_id, investment_id=None):
    """As operacoes em reais (ver o topo do modulo), com o custo medio de cada
    venda (`apply_average_cost`): o que os calculos leem. O custo depende de
    todas as operacoes do ativo, entao uma so (`investment_id`) sai da lista inteira."""
    with get_db() as conn:
        rows = fetch_investment_rows(
            conn,
            current_user_id,
            order_by="it.created_at",
            direction="ASC",
        )
        investments = apply_average_cost(
            investments_in_brl(conn, current_user_id, [serialize_investment(row) for row in rows])
        )
    if investment_id:
        return [item for item in investments if str(item.get("id")) == str(investment_id)]
    return investments


def fetch_position_quantity(conn, current_user_id, asset_class, ticker, exclude_id=None):
    query = """
        SELECT COALESCE(SUM(quantity), 0) AS quantity
        FROM investment_transactions it
        JOIN assets a ON a.id = it.asset_id
        WHERE it.user_id = ?
          AND a.asset_class = ?
          AND a.ticker = ?
    """
    params = [current_user_id, asset_class, ticker_key(ticker)]
    if exclude_id:
        query += " AND it.id <> ?"
        params.append(exclude_id)
    row = conn.execute(query, params).fetchone()
    return safe_float(row["quantity"] if row else 0)


def resolve_catalog_ticker(conn, current_user_id, asset_class, ticker_or_name, quantity):
    """Garante que uma compra de renda variavel use um papel conhecido.

    Devolve sempre o ticker canonico das classes com cotacao (maiusculas, sem o
    sufixo .SA), inclusive nas vendas -- e a normalizacao das duas pontas que
    faz a venda encontrar a posicao criada pela compra. Vendas e resgates nao
    consultam o catalogo (eles se apoiam numa posicao que ja existe) e classes
    sem cotacao (renda fixa, outros) continuam com texto livre, porque ali
    o "ticker" e so o nome que o dono deu ao ativo.

    Posicoes antigas, anteriores ao catalogo, continuam aceitas: se o ativo ja
    existe na carteira do usuario, o lancamento passa mesmo fora da lista.
    """
    ticker = market_catalog.normalize_ticker(ticker_or_name)
    if is_crypto_asset(asset_class, ticker_or_name):
        # "bitcoin", "BTC-BRL" e "BTC" sao a mesma posicao.
        return crypto_ticker(ticker_or_name)
    if asset_class not in QUOTED_ASSET_CLASSES:
        # Renda fixa e outros: o "ticker" e so o nome do ativo, texto livre.
        return ticker_key(ticker_or_name)
    if quantity <= 0:
        # Venda/resgate nao consulta o catalogo, mas usa a mesma normalizacao da
        # compra -- senao "PETR4.SA" nao acha a posicao gravada como "PETR4".
        return ticker

    if not ticker:
        raise ValidationError("Informe o ativo do lancamento.")

    entry = market_listing.lookup(ticker)
    if entry is None:
        # O ticker gravado pode ser o normalizado ou, num ativo antigo, o texto
        # original com sufixo.
        existing = conn.execute(
            """
            SELECT ticker FROM assets
            WHERE user_id = ? AND asset_class = ? AND ticker IN (?, ?)
            """,
            (current_user_id, asset_class, ticker, ticker_key(ticker_or_name)),
        ).fetchone()
        if existing:
            return existing["ticker"]
        raise ValidationError(
            f"Ativo {ticker} nao encontrado na lista da B3. Selecione um papel pela busca."
        )

    if entry["asset_class"] != asset_class:
        expected = ASSET_CLASS_LABELS.get(entry["asset_class"], entry["asset_class"])
        raise ValidationError(
            f"{ticker} e um ativo do tipo {entry['kind_label']}. Selecione o tipo {expected}."
        )

    return entry["ticker"]


def validate_investment_movement(conn, current_user_id, asset_class, ticker_or_name, quantity):
    if quantity >= 0 or asset_class == "FIXED_INCOME":
        return

    available_quantity = fetch_position_quantity(
        conn,
        current_user_id,
        asset_class,
        ticker_or_name,
    )
    if abs(quantity) - available_quantity > 0.000001:
        raise ValidationError("Venda maior que a quantidade disponivel na carteira.")


def movement_sort_key(investment):
    return (
        investment_operation_date(investment),
        str(investment.get("created_at") or ""),
        str(investment.get("id") or ""),
    )


def validate_redemption_date(conn, current_user_id, investment_id, metadata, movement_date):
    """O resgate de um titulo nunca e antes da compra dele, por nenhum dos dois lados.

    A ordem das datas e a ordem das contas: um resgate anterior a compra nao
    baixava o titulo em Bens e Direitos nem na evolucao, e o IR saia com zero
    dias de aplicacao. Quem edita so chama quando a data muda, para um
    registro antigo assim continuar editavel."""
    metadata = metadata or {}
    if metadata.get("is_redemption"):
        purchase = conn.execute(
            "SELECT transaction_date FROM investment_transactions WHERE id = ? AND user_id = ?",
            (str(metadata.get("related_id") or ""), current_user_id),
        ).fetchone()
        if purchase and movement_date < purchase["transaction_date"][:10]:
            bought = parse_iso_date(purchase["transaction_date"]).strftime("%d/%m/%Y")
            raise ValidationError(f"O resgate nao pode ser antes da compra do titulo ({bought}).")
        return
    redemption = conn.execute(
        """
        SELECT MIN(transaction_date) AS first_date FROM investment_transactions
        WHERE user_id = ? AND movement_type = 'REDEMPTION'
          AND CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.related_id') END = ?
        """,
        (current_user_id, investment_id),
    ).fetchone()
    if redemption["first_date"] and movement_date > redemption["first_date"][:10]:
        redeemed = parse_iso_date(redemption["first_date"]).strftime("%d/%m/%Y")
        raise ValidationError(f"A compra nao pode ser depois do resgate dela ({redeemed}).")


def validate_redemption_cost(conn, current_user_id, investment_id, metadata, cost):
    """Os resgates de um titulo nunca baixam mais custo do que a compra dele tem.

    O resgate da Posição ja sai com o custo certo; a "Base de custo resgatada"
    digitada na edicao nao tinha limite: 45.000 numa compra de 1.000 fechava o
    titulo com um prejuizo que nao existiu. Quem edita so chama quando o custo
    aumenta, para um registro antigo assim continuar editavel."""
    metadata = metadata or {}
    if not metadata.get("is_redemption") or not metadata.get("affects_position"):
        return
    related_id = str(metadata.get("related_id") or "")
    purchase = conn.execute(
        "SELECT quantity * unit_price AS cost FROM investment_transactions WHERE id = ? AND user_id = ?",
        (related_id, current_user_id),
    ).fetchone()
    if not purchase:
        return
    redeemed = conn.execute(
        """
        SELECT COALESCE(SUM(ABS(quantity * unit_price)), 0) AS cost FROM investment_transactions
        WHERE user_id = ? AND id <> ? AND movement_type = 'REDEMPTION'
          AND CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.related_id') END = ?
        """,
        (current_user_id, investment_id, related_id),
    ).fetchone()
    # Um centavo: o custo vem da posicao ja arredondada.
    if redeemed["cost"] + cost > purchase["cost"] + 0.01:
        raise ValidationError("A base de custo resgatada passa do valor aplicado que resta no titulo.")


def fetch_asset_transactions_for_backing(conn, current_user_id, asset_id):
    rows = conn.execute(
        """
        SELECT
            it.id,
            it.user_id,
            it.asset_id,
            asset.asset_class,
            asset.ticker AS ticker_or_name,
            it.quantity,
            it.unit_price AS average_price,
            it.gross_amount,
            it.fee_amount,
            it.movement_type,
            it.transaction_date,
            it.metadata,
            it.created_at,
            it.updated_at
        FROM investment_transactions it
        JOIN assets asset ON asset.id = it.asset_id
        WHERE it.user_id = ?
          AND it.asset_id = ?
        """,
        (current_user_id, asset_id),
    ).fetchall()
    return [serialize_investment(row) for row in rows]


def validate_asset_transaction_backing(
    conn,
    current_user_id,
    asset_id,
    *,
    exclude_ids=None,
    replacements=None,
):
    excluded = {str(item_id) for item_id in (exclude_ids or set())}
    transactions = [
        item
        for item in fetch_asset_transactions_for_backing(conn, current_user_id, asset_id)
        if str(item.get("id")) not in excluded
    ]
    transactions.extend(replacements or [])
    transactions = sorted(transactions, key=movement_sort_key)
    remaining_ids = {str(item.get("id")) for item in transactions if item.get("id")}

    for item in transactions:
        metadata = item.get("metadata") or {}
        related_id = metadata.get("related_id")
        if metadata.get("is_redemption") and related_id and str(related_id) not in remaining_ids:
            raise ValidationError(
                "Nao e possivel alterar ou excluir essa compra: ela possui resgate vinculado."
            )

    balance_by_asset = {}
    for item in transactions:
        asset_class = item.get("asset_class")
        if asset_class == "FIXED_INCOME":
            continue

        quantity = safe_float(item.get("quantity"))
        if quantity == 0:
            continue

        key = item.get("asset_id") or asset_id
        next_balance = balance_by_asset.get(key, 0) + quantity
        if next_balance < -0.000001:
            ticker = ticker_key(item.get("ticker_or_name"))
            raise ValidationError(
                f"Nao e possivel alterar ou excluir essa movimentacao: {ticker} ficaria com venda sem lastro de compra anterior."
            )
        balance_by_asset[key] = next_balance
