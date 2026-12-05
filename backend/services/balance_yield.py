"""O rendimento de uma conta que rende e cujo feed da Pluggy nao traz a linha
(dono, 2026-12-05).

A Wise (a Conta global, 047) paga juros todo dia sobre o saldo em dolar, mas a
Pluggy so lista as saidas: o saldo do banco subia (110,27 em 31/10, 110,62 em
30/11, 110,65 em 05/12) sem movimento nenhum, e o app ficava para tras. Depois
de cada pull, numa conta BANK mapeada em outra moeda:

- a Conferencia (`open_finance_check.account_check()`) sem nada em aberto: nada
  so no banco, nada esperando, nada so no app, nada que a Pluggy ainda nao
  teve como ver, nenhum conflito; e nenhuma linha que este pull pulou por ainda
  nao ser movimento (pendente, futura: o banco ja a conta no saldo, a Pluggy a
  lista depois — um estorno pendente viraria rendimento e depois receita);
- o banco tem a mais (saldo da Pluggy - saldo do app ate hoje) um valor
  positivo e crivel: ate 1% do saldo (no minimo 1,00) e ate o que o saldo
  renderia a `MAX_ANNUAL_RATE` desde o ultimo rendimento gravado (ou o ultimo
  lancamento da conta). Um deposito sem linha nunca vira rendimento; fica na
  Conferencia.

Esse valor soma na receita do mes (categoria Receita, descricao "Rendimento
<conta>"), uma linha por conta e mes (`source_type` BALANCE_YIELD, `source_id`
'<conta>:<AAAA-MM>', datada do dia do ultimo acrescimo). Com a Conferencia limpa
e o banco com menos, a linha do mes encolhe (ate sumir). Uma linha que o dono
mudou de conta ou de tipo e dele: o app nao mexe mais nela nesse mes.

A Conferencia deixa essas linhas fora do "so no app"
(`open_finance_check._account_rows()`), senao o mesmo rendimento voltaria a cada
pull, e nenhuma linha do banco ou aviso as toma como par
(`inbox_store.existing_rows()`). A Conta global fica fora de todo total em reais
pela moeda da conta (047).
"""

from datetime import date as date_type

from dates import parse_iso_date
from db import new_id
from money import rounded_money, to_cents
from services import global_account, open_finance_check
from services.accounts import account_balance_until, category_id_for_name
from source_types import BALANCE_YIELD_SOURCE_TYPE

# Rendimento crivel por pull: ate 1% do saldo do banco, no minimo 1,00 na moeda...
YIELD_FLOOR_CENTS = 100
YIELD_SHARE = 0.01
# ...e ate o que o saldo renderia a esta taxa (a Wise paga ~3,5-4% a.a. em
# dolar) nos dias desde o ultimo rendimento, mais 1 centavo de arredondamento.
MAX_ANNUAL_RATE = 0.06
CATEGORY = "Receita"
CLEAR_KEYS = ("bank_only_count", "app_only_count", "awaiting_count", "awaiting_bank_count")


def yield_accounts(conn, current_user_id, of_item_id):
    """As contas BANK mapeadas desta conexao em outra moeda (a Conta global)."""
    rows = conn.execute(
        """
        SELECT o.* FROM open_finance_accounts o
        JOIN accounts a ON a.id = o.account_id AND a.user_id = o.user_id
        WHERE o.user_id = ? AND o.of_item_id = ? AND o.type = 'BANK' AND o.ignored_at IS NULL
          AND o.account_id IS NOT NULL AND a.type <> 'BROKERAGE' AND a.archived_at IS NULL
        """,
        (current_user_id, of_item_id),
    ).fetchall()
    return [dict(row) for row in rows if global_account.is_foreign(conn, current_user_id, row["account_id"])]


def is_clear(check):
    """Puro. A Conferencia da conta sem nada em aberto."""
    if not check:
        return False
    return not any(check.get(key) for key in CLEAR_KEYS) and not check.get("conflicts")


def credible_yield(difference_cents, bank_balance, check, days=None):
    """Puro. Os centavos que viram rendimento, ou 0: a Conferencia sem nada em
    aberto e o banco com um pouco a mais (ate os dois tetos; `days` = dias desde
    o ultimo rendimento ou lancamento, sem ele so o teto de 1%)."""
    if not difference_cents or difference_cents <= 0 or not is_clear(check):
        return 0
    balance_cents = abs(to_cents(bank_balance or 0))
    ceiling = max(YIELD_FLOOR_CENTS, int(balance_cents * YIELD_SHARE))
    if days is not None:
        ceiling = min(ceiling, int(balance_cents * MAX_ANNUAL_RATE * max(days, 1) / 365) + 1)
    return difference_cents if difference_cents <= ceiling else 0


def days_since_last_change(conn, current_user_id, account_id, today_text):
    """Dias desde o ultimo rendimento gravado na conta, ou, sem nenhum, desde o
    ultimo lancamento dela (ate hoje). None sem nenhum dos dois."""
    row = conn.execute(
        """
        SELECT MAX(date) AS day FROM transactions
        WHERE user_id = ? AND account_id = ? AND source_type = ? AND date <= ?
        """,
        (current_user_id, account_id, BALANCE_YIELD_SOURCE_TYPE, today_text),
    ).fetchone()
    day = row["day"] if row else None
    if not day:
        row = conn.execute(
            """
            SELECT MAX(date) AS day FROM transactions
            WHERE user_id = ? AND (account_id = ? OR transfer_account_id = ?) AND date <= ?
            """,
            (current_user_id, account_id, account_id, today_text),
        ).fetchone()
        day = row["day"] if row else None
    last, today = parse_iso_date(day), parse_iso_date(today_text)
    if last is None or today is None:
        return None
    return (today - last).days


def _month_row(conn, current_user_id, source_id):
    return conn.execute(
        "SELECT id, amount, account_id, type FROM transactions WHERE user_id = ? AND source_type = ? AND source_id = ?",
        (current_user_id, BALANCE_YIELD_SOURCE_TYPE, source_id),
    ).fetchone()


def _apply(conn, current_user_id, account_id, cents, today_text):
    """Soma `cents` (negativo encolhe) na linha do mes. Devolve os centavos
    aplicados de fato."""
    source_id = f"{account_id}:{today_text[:7]}"
    row = _month_row(conn, current_user_id, source_id)
    if row and (row["account_id"] != account_id or row["type"] != "INCOME"):
        return 0  # o dono mudou a linha de conta ou de tipo: e dele agora
    if row:
        current = to_cents(row["amount"])
        total = max(current + cents, 0)
        if total == current:
            return 0
        if total == 0:
            conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (row["id"], current_user_id))
        else:
            conn.execute(
                "UPDATE transactions SET amount = ?, date = ? WHERE id = ? AND user_id = ?",
                (rounded_money(total / 100), today_text, row["id"], current_user_id),
            )
        return total - current
    if cents <= 0:
        return 0
    conn.execute(
        """
        INSERT INTO transactions
        (id, user_id, account_id, amount, date, category, category_id, description, type, source_type, source_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'INCOME', ?, ?)
        """,
        (
            new_id(), current_user_id, account_id, rounded_money(cents / 100), today_text, CATEGORY,
            category_id_for_name(conn, current_user_id, CATEGORY),
            f"Rendimento {global_account.account_name(conn, current_user_id, account_id)}",
            BALANCE_YIELD_SOURCE_TYPE, source_id,
        ),
    )
    return cents


def record(conn, current_user_id, of_item_id, today, held_back=()):
    """Depois do pull: grava (ou encolhe) o rendimento de cada conta que o tem.
    `held_back`: ids das contas da Pluggy em que este pull pulou uma linha que
    ainda nao e movimento. Devolve {conta: centavos aplicados agora}."""
    today_text = today.strftime("%Y-%m-%d") if isinstance(today, date_type) else str(today)[:10]
    applied = {}
    for of_account in yield_accounts(conn, current_user_id, of_item_id):
        account_id = of_account["account_id"]
        if of_account["balance"] is None or of_account["id"] in held_back:
            continue
        app_balance = account_balance_until(conn, current_user_id, account_id, today_text)
        difference = to_cents(rounded_money(of_account["balance"] - app_balance))
        if not difference:
            continue
        check = open_finance_check.account_check(conn, current_user_id, of_account, difference)
        if difference < 0:
            cents = difference if is_clear(check) else 0
        else:
            days = days_since_last_change(conn, current_user_id, account_id, today_text)
            cents = credible_yield(difference, of_account["balance"], check, days)
        if cents:
            done = _apply(conn, current_user_id, account_id, cents, today_text)
            if done:
                applied[account_id] = done
    return applied
