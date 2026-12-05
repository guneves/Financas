"""O rendimento de uma conta que rende e cujo feed da Pluggy nao traz a linha
(dono, 2026-12-05).

A Wise (a Conta global, 047) paga juros todo dia sobre o saldo em dolar, mas a
Pluggy so lista as saidas: o saldo do banco subia (110,27 em 31/10, 110,62 em
30/11, 110,65 em 05/12) sem movimento nenhum, e o app ficava para tras. Depois
de cada pull, numa conta BANK mapeada em outra moeda:

- a Conferencia (`open_finance_check.account_check()`) sem nada em aberto: nada
  so no banco, nada esperando, nada so no app, nada que a Pluggy ainda nao
  teve como ver, nenhum conflito;
- o banco tem a mais (saldo da Pluggy - saldo do app ate hoje) um valor
  positivo e pequeno: ate o maior de `YIELD_FLOOR` e `YIELD_SHARE` do saldo.
  Um deposito sem linha (maior) nunca vira rendimento; fica na Conferencia.

Esse valor soma na receita "Rendimento" do mes, uma linha por conta e mes
(`source_type` BALANCE_YIELD, `source_id` '<conta>:<AAAA-MM>', datada do dia do
ultimo acrescimo). Nunca baixa: uma diferenca negativa so aponta. A Conferencia
deixa essas linhas fora do "so no app" (`open_finance_check._account_rows()`),
senao o mesmo rendimento voltaria a cada pull. A Conta global fica fora de todo
total em reais pela moeda da conta (047): nada a mais a fazer aqui.
"""

from money import rounded_money, to_cents
from services import global_account, open_finance_check
from services.accounts import account_balance_rows, account_balance_until, category_id_for_name
from db import new_id
from source_types import BALANCE_YIELD_SOURCE_TYPE

# Rendimento crivel por pull: ate 1% do saldo do banco, no minimo 1,00 na moeda.
YIELD_FLOOR_CENTS = 100
YIELD_SHARE = 0.01
CATEGORY = "Receita"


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


def credible_yield(difference_cents, bank_balance, check):
    """Puro. Os centavos que viram rendimento, ou 0: a Conferencia sem nada em
    aberto e o banco com um pouco a mais (ate o teto)."""
    if not difference_cents or difference_cents <= 0 or not check:
        return 0
    if any(check.get(key) for key in ("bank_only_count", "app_only_count", "awaiting_count", "awaiting_bank_count")):
        return 0
    if check.get("conflicts"):
        return 0
    ceiling = max(YIELD_FLOOR_CENTS, int(abs(to_cents(bank_balance or 0)) * YIELD_SHARE))
    return difference_cents if difference_cents <= ceiling else 0


def _add_to_month(conn, current_user_id, account_id, cents, today_text, account_name):
    source_id = f"{account_id}:{today_text[:7]}"
    row = conn.execute(
        "SELECT id, amount FROM transactions WHERE user_id = ? AND source_type = ? AND source_id = ?",
        (current_user_id, BALANCE_YIELD_SOURCE_TYPE, source_id),
    ).fetchone()
    amount = rounded_money(cents / 100)
    if row:
        conn.execute(
            "UPDATE transactions SET amount = ?, date = ? WHERE id = ? AND user_id = ?",
            (rounded_money(row["amount"] + amount), today_text, row["id"], current_user_id),
        )
        return row["id"]
    row_id = new_id()
    conn.execute(
        """
        INSERT INTO transactions
        (id, user_id, account_id, amount, date, category, category_id, description, type, source_type, source_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'INCOME', ?, ?)
        """,
        (
            row_id, current_user_id, account_id, amount, today_text, CATEGORY,
            category_id_for_name(conn, current_user_id, CATEGORY), f"Rendimento {account_name}".strip(),
            BALANCE_YIELD_SOURCE_TYPE, source_id,
        ),
    )
    return row_id


def record(conn, current_user_id, of_item_id, today):
    """Depois do pull: grava o rendimento de cada conta que o tem. Devolve
    {conta: centavos gravados agora}."""
    today_text = today.strftime("%Y-%m-%d") if hasattr(today, "strftime") else str(today)[:10]
    recorded = {}
    for of_account in yield_accounts(conn, current_user_id, of_item_id):
        account_id = of_account["account_id"]
        if of_account["balance"] is None:
            continue
        balance_row = next(
            (row for row in account_balance_rows(conn, current_user_id) if row["id"] == account_id), None,
        )
        settled = account_balance_until(conn, current_user_id, account_id, today_text) if balance_row else None
        _app, difference = open_finance_check.balance_difference(of_account, balance_row, settled)
        check = open_finance_check.account_check(conn, current_user_id, of_account, difference)
        cents = credible_yield(difference, of_account["balance"], check)
        if cents:
            name = global_account.account_name(conn, current_user_id, account_id) or ""
            _add_to_month(conn, current_user_id, account_id, cents, today_text, name)
            recorded[account_id] = cents
    return recorded
