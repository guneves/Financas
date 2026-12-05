"""Saldo do banco (Pluggy) x saldo do app, por conta mapeada, so lendo.

No servidor (padrao do DEPLOY.md):

    sudo docker compose exec -T -w /app/backend app python scripts/check_bank_reconciliation.py --email X

Abre o SQLite somente leitura (`mode=ro`) e nunca importa `app`, `db` nem
`services` (o import do app migra o banco): as regras abaixo sao copias em SQL
das do app, e mudam junto com elas.

- Saldo do app: `services/accounts.account_balance_until()` no dia de hoje
  (inicial + receitas - despesas -/+ transferencias; a que entra numa conta de
  outra moeda vale `transfer_amount`, e sem ele nada). E o saldo que a
  Conferencia compara (`services/open_finance.list_view()`); na Corretora ela
  usa `broker_cash.settled_balance()`, que da o mesmo ate hoje.
- Diferenca: saldo da Pluggy - saldo do app
  (`open_finance_check.balance_difference()`).
- Pares banco x app (`open_finance_check.account_check()`): primeiro o vinculo
  gravado (`open_finance_transactions.target_id`), depois `match_movements()`
  (mesmo valor com sinal, ate MATCH_DAYS dias, a data mais proxima). Ficam de
  fora, como na Conferencia: as linhas REMOVED, as que sumiram do banco
  (`conflict = 'vanished'`) e as COVERED sem lancamento (parcela 2..n, Rende
  Facil, o caixa das operacoes da Corretora: o app nao as lanca de proposito);
  do lado do app, o caixa das operacoes numa conta BROKERAGE (comparado a parte,
  com as COVERED, no total da janela) e a transferencia que entra de outra moeda (a Wise
  lista o deposito noutra "gaveta", a nao usada).
- Debito automatico da fatura (`invoices.apply_due_autopay()`, CC_AUTOPAY): o
  app lanca no vencimento e o banco debita depois (fim de semana, dia util
  seguinte). Sem linha da Pluggy, sai a parte: explica a diferenca e e
  esperado (dono, 2026-11-05: nao mexer).

O que sobra da diferenca depois do que se explica:
- igual (+-0,05) a uma receita conhecida (recorrente da conta, ou que se
  repetiu em meses diferentes com o mesmo valor e descricao parecida):
  "provavel linha ainda nao enviada pela Pluggy";
- pequena e positiva numa conta sem linha de rendimento no feed da Pluggy (a
  Wise, o Rende Facil do BB): "provavel rendimento".

Veredito por conta: "bate", "explicado: ..." ou "diferenca sem explicacao: X".
Codigo de saida: 0 tudo bate ou se explica, 1 ha diferenca sem explicacao, 2
usuario nao encontrado.
"""

import argparse
import os
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import DATABASE_PATH  # noqa: E402
from dates import local_today, parse_iso_datetime  # noqa: E402
from money import to_cents  # noqa: E402

# open_finance_check.MATCH_DAYS
MATCH_DAYS = 3
# Uma receita conhecida bate com a sobra ate 5 centavos.
TOLERANCE_CENTS = 5
# Rendimento provavel: ate 1% do saldo do banco, no minimo R$ 1,00.
YIELD_FLOOR_CENTS = 100
YIELD_SHARE = 0.01
# Receitas que se repetem: olha os ultimos meses.
INCOME_LOOKBACK_DAYS = 200
MAX_LISTED = 15

# source_types.py (copiados: o script nao importa o que o app importa).
CC_AUTOPAY = "CC_AUTOPAY"
INVESTMENT_CASH = "INVESTMENT_TRANSACTION"
# O rendimento que o app grava pelo saldo (services/balance_yield.py): nunca tem
# linha no banco; a Conferencia o deixa fora do "so no app", aqui tambem.
BALANCE_YIELD = "BALANCE_YIELD"

YIELD_WORDS = re.compile(r"REND|JUROS|INTEREST|REMUNERA", re.IGNORECASE)
# A aplicacao automatica do BB (migracao 046, services/inbox_rules.is_auto_invest()).
AUTO_INVEST_WORDS = re.compile(r"REND(E|\.)? ?F[AÁ]CIL", re.IGNORECASE)
LIVE_LINE = "o.role <> 'REMOVED' AND COALESCE(o.conflict, '') <> 'vanished'"
SYMBOLS = {"BRL": "R$", "USD": "US$"}


# ---------------------------------------------------------------------------
# Formatacao
# ---------------------------------------------------------------------------

def money_text(cents, currency, signed=False):
    sign = "-" if cents < 0 else ("+" if signed and cents > 0 else "")
    whole, part = divmod(abs(int(cents)), 100)
    digits = f"{whole:,}".replace(",", ".")
    return f"{sign}{SYMBOLS.get(currency, currency)} {digits},{part:02d}"


def day_text(value):
    text = str(value)[:10]
    return f"{text[8:10]}/{text[5:7]}/{text[:4]}"


def month_text(month):
    return f"{month[5:7]}/{month[:4]}"


def moment_text(value):
    moment = parse_iso_datetime(value)
    if not moment:
        return "?"
    return moment.astimezone().strftime("%d/%m/%Y %H:%M")


def description_key(text):
    """As tres primeiras palavras (so letras) da descricao: 'ORDEM BANCARIA
    33654831000136 CONSELHO' e 'Ordem Bancaria ... Conselho' sao a mesma."""
    words = re.findall(r"[A-Z]{3,}", str(text or "").upper())
    return " ".join(words[:3])


# ---------------------------------------------------------------------------
# Leitura (copias das regras do app; ver o docstring)
# ---------------------------------------------------------------------------

def mapped_accounts(conn, user_id):
    return conn.execute(
        """
        SELECT oa.id, oa.name AS pluggy_name, oa.balance, oa.balance_at, oa.account_id,
               i.connector_name, i.pluggy_updated_at,
               a.name, a.type, COALESCE(a.currency, 'BRL') AS currency
        FROM open_finance_accounts oa
        JOIN open_finance_items i ON i.id = oa.of_item_id AND i.user_id = oa.user_id
        JOIN accounts a ON a.id = oa.account_id AND a.user_id = oa.user_id
        WHERE oa.user_id = ? AND i.archived_at IS NULL AND oa.ignored_at IS NULL
        ORDER BY a.name COLLATE NOCASE
        """,
        (user_id,),
    ).fetchall()


def app_balance_cents(conn, user_id, account_id, day):
    """services/accounts.account_balance_until()."""
    row = conn.execute(
        """
        SELECT
            a.initial_balance
              + COALESCE((
                    SELECT SUM(CASE t.type
                        WHEN 'INCOME' THEN t.amount
                        WHEN 'EXPENSE' THEN -t.amount
                        WHEN 'TRANSFER' THEN -t.amount
                        ELSE 0 END)
                    FROM transactions t
                    WHERE t.user_id = a.user_id AND t.account_id = a.id AND t.date <= ?
                ), 0)
              + COALESCE((
                    SELECT SUM(COALESCE(
                        t.transfer_amount,
                        CASE WHEN COALESCE(o.currency, 'BRL') = COALESCE(a.currency, 'BRL') THEN t.amount ELSE 0 END
                    ))
                    FROM transactions t
                    LEFT JOIN accounts o ON o.id = t.account_id AND o.user_id = t.user_id
                    WHERE t.user_id = a.user_id AND t.type = 'TRANSFER'
                      AND t.transfer_account_id = a.id AND t.date <= ?
                ), 0) AS balance
        FROM accounts a
        WHERE a.user_id = ? AND a.id = ?
        """,
        (day, day, user_id, account_id),
    ).fetchone()
    return to_cents(row["balance"] or 0)


def bank_lines(conn, user_id, of_account_id):
    """As linhas vivas da Pluggy na conta. `cents` com sinal (+ entra); o valor
    que o banco mudou depois da edicao do dono vale (open_finance_check)."""
    rows = conn.execute(
        f"""
        SELECT o.id, o.date, o.direction, o.amount_cents, o.conflict, o.conflict_amount_cents, o.description,
               o.role, o.target_table, o.target_id, i.state AS item_state
        FROM open_finance_transactions o
        LEFT JOIN inbox_items i ON i.id = o.item_id AND i.user_id = o.user_id
        WHERE o.user_id = ? AND o.of_account_id = ? AND {LIVE_LINE}
        ORDER BY o.date, o.id
        """,
        (user_id, of_account_id),
    ).fetchall()
    lines = []
    for row in rows:
        cents = row["amount_cents"]
        if row["conflict"] == "changed" and row["conflict_amount_cents"]:
            cents = row["conflict_amount_cents"]
        lines.append({
            "id": row["id"], "date": str(row["date"])[:10], "cents": -cents if row["direction"] == "OUT" else cents,
            "description": row["description"], "role": row["role"],
            "target": row["target_id"] if row["target_table"] == "transactions" else None,
            "awaiting": row["item_state"] == "PENDING",
        })
    return lines


def app_rows(conn, user_id, account_id, currency, today):
    """Os lancamentos da conta ate hoje, com o sinal do saldo (a mesma regra de
    app_balance_cents)."""
    rows = conn.execute(
        """
        SELECT t.id, t.date, t.type, t.amount, t.transfer_amount, t.account_id, t.transfer_account_id,
               t.description, t.source_type, t.source_id, t.created_at, COALESCE(o.currency, 'BRL') AS origin
        FROM transactions t
        LEFT JOIN accounts o ON o.id = t.account_id AND o.user_id = t.user_id
        WHERE t.user_id = ? AND (t.account_id = ? OR (t.type = 'TRANSFER' AND t.transfer_account_id = ?))
          AND t.date <= ?
        ORDER BY t.date, t.id
        """,
        (user_id, account_id, account_id, today),
    ).fetchall()
    found = []
    for row in rows:
        incoming = row["type"] == "TRANSFER" and row["transfer_account_id"] == account_id
        if row["type"] == "INCOME":
            value = row["amount"]
        elif incoming:
            if row["transfer_amount"] is not None:
                value = row["transfer_amount"]
            else:
                value = row["amount"] if row["origin"] == currency else 0
        else:
            value = -row["amount"]
        cents = to_cents(value or 0)
        if not cents:
            continue
        found.append({
            "id": row["id"], "date": str(row["date"])[:10], "cents": cents, "type": row["type"],
            "description": row["description"], "source_type": row["source_type"], "source_id": row["source_id"],
            "created_at": row["created_at"],
            "exchange": incoming and row["transfer_amount"] is not None and row["origin"] != currency,
        })
    return found


def match_movements(bank, app, days=MATCH_DAYS):
    """open_finance_check.match_movements() com tolerancia zero: um para um,
    mesmo sinal, mesmo valor, ate `days` dias, a data mais proxima primeiro.
    Devolve (banco sem par, app sem par)."""
    free = list(range(len(app)))
    unmatched = []
    for entry in sorted(bank, key=lambda item: (item["date"], str(item["id"]))):
        day = date.fromisoformat(entry["date"]).toordinal()
        best = None
        for index in free:
            candidate = app[index]
            if candidate["cents"] != entry["cents"]:
                continue
            distance = abs(date.fromisoformat(candidate["date"]).toordinal() - day)
            if distance > days:
                continue
            if best is None or distance < best[0]:
                best = (distance, index)
        if best is None:
            unmatched.append(entry)
        else:
            free.remove(best[1])
    return unmatched, [app[index] for index in sorted(free)]


def card_names(conn, user_id):
    return {row["id"]: row["name"] for row in conn.execute(
        "SELECT id, name FROM credit_cards WHERE user_id = ?", (user_id,),
    ).fetchall()}


def yield_label(lines):
    """Como chamar uma sobra pequena e positiva, ou None quando o feed da
    Pluggy ja traz o rendimento da conta como linha (BTG: 'Valor Rendimento
    Saldo Remunerado'): ai a sobra nao e rendimento. As COVERED nao contam (o
    resgate do Rende Facil nao e rendimento)."""
    if any(
        line["role"] != "COVERED" and line["cents"] > 0 and YIELD_WORDS.search(line["description"] or "")
        for line in lines
    ):
        return None
    if any(line["role"] == "COVERED" and AUTO_INVEST_WORDS.search(line["description"] or "") for line in lines):
        return "provável rendimento (Rende Fácil)"
    return "provável rendimento (o feed não traz linha de rendimento)"


def known_incomes(conn, user_id, account_id, lines, rows, today):
    """[(centavos, descricao)]: as recorrentes de receita ativas da conta e as
    receitas que se repetiram (mesmo valor, descricao parecida) em pelo menos
    dois meses, pelas linhas da Pluggy e pelos lancamentos do app."""
    found = {}
    for row in conn.execute(
        """
        SELECT amount, description, category FROM recurring_transactions
        WHERE user_id = ? AND account_id = ? AND type = 'INCOME' AND active = 1
          AND (end_date IS NULL OR end_date >= ?)
        """,
        (user_id, account_id, today),
    ).fetchall():
        cents = to_cents(row["amount"])
        found.setdefault(cents, f"recorrente: {row['description'] or row['category']}")
    since = (date.fromisoformat(today) - timedelta(days=INCOME_LOOKBACK_DAYS)).isoformat()
    months = defaultdict(set)
    sample = {}
    seen = [(line["date"], line["cents"], line["description"]) for line in lines]
    seen += [(row["date"], row["cents"], row["description"]) for row in rows if row["type"] == "INCOME"]
    for day, cents, description in seen:
        if cents <= 0 or day < since:
            continue
        key = (cents, description_key(description))
        months[key].add(day[:7])
        sample.setdefault(key, description)
    for key, seen_months in months.items():
        if len(seen_months) >= 2:
            found.setdefault(key[0], f"{sample[key]} (em {len(seen_months)} meses)")
    return sorted(found.items())


# ---------------------------------------------------------------------------
# Conferencia de uma conta
# ---------------------------------------------------------------------------

def reconcile(conn, user_id, account, today, cards):
    currency = account["currency"]
    app_cents = app_balance_cents(conn, user_id, account["account_id"], today)
    report = {"account": account, "app": app_cents, "bank": None}
    if account["balance"] is None:
        return report
    bank_cents = to_cents(account["balance"])
    report["bank"] = bank_cents
    difference = bank_cents - app_cents
    report["difference"] = difference

    lines = bank_lines(conn, user_id, account["id"])
    rows = app_rows(conn, user_id, account["account_id"], currency, today)
    brokerage = account["type"] == "BROKERAGE"
    window = min((line["date"] for line in lines), default=today)
    report["window"] = window

    by_id = {row["id"]: row for row in rows}
    linked = defaultdict(list)
    loose_lines = []
    # Na Corretora: [banco (as COVERED: liquidacoes e a conta remunerada), app
    # (o caixa das operacoes)]. So o total da janela: o banco liquida por pregao
    # e varre o caixa para a conta remunerada, entao nao ha par linha a linha.
    operations = [0, 0]
    for line in lines:
        if line["target"] in by_id:
            linked[line["target"]].append(line)
        elif line["role"] == "COVERED":
            if brokerage:
                operations[0] += line["cents"]
        else:
            loose_lines.append(line)

    value_gaps = []
    loose_rows = []
    exchange = []
    yields = []
    for row in rows:
        if row["id"] in linked:
            gap = sum(line["cents"] for line in linked[row["id"]]) - row["cents"]
            if gap:
                value_gaps.append({**row, "gap": gap})
        elif row["date"] < window:
            continue
        elif brokerage and row["source_type"] == INVESTMENT_CASH:
            operations[1] += row["cents"]
        elif row["exchange"]:
            exchange.append(row)
        elif row["source_type"] == BALANCE_YIELD:
            yields.append(row)
        else:
            loose_rows.append(row)

    bank_only, app_only = match_movements(loose_lines, loose_rows)
    stamp = account["pluggy_updated_at"] or ""
    autopays = [row for row in app_only if row["source_type"] == CC_AUTOPAY]
    for row in autopays:
        row["card"] = cards.get(str(row["source_id"] or "").split(":")[0])
    newer = [
        row for row in app_only
        if row["source_type"] != CC_AUTOPAY and stamp and (str(row["created_at"] or "") >= stamp or row["date"] >= stamp[:10])
    ]
    newer_ids = {row["id"] for row in newer} | {row["id"] for row in autopays}
    app_only = [row for row in app_only if row["id"] not in newer_ids]
    awaiting = [line for line in bank_only if line["awaiting"]]
    bank_only = [line for line in bank_only if not line["awaiting"]]

    report.update(
        autopays=autopays, newer=newer, awaiting=awaiting, bank_only=bank_only, app_only=app_only,
        value_gaps=value_gaps, exchange=exchange, yields=yields, operations=operations if operations[0] != operations[1] else None,
    )

    # O que se explica (esperado) e o que e diferenca de movimento (o dono resolve).
    explained = []
    if autopays:
        total = -sum(row["cents"] for row in autopays)
        explained.append((total, "débito automático ainda não debitado pelo banco: " + ", ".join(
            f"{money_text(-row['cents'], currency)} ({row['card'] or 'cartão'}, {day_text(row['date'])})"
            for row in autopays
        )))
    if newer:
        explained.append((-sum(row["cents"] for row in newer),
                          f"{len(newer)} lançamento(s) depois da última leitura do banco"))
    if awaiting:
        explained.append((sum(line["cents"] for line in awaiting), f"{len(awaiting)} movimento(s) esperando no Aprovar"))
    movements = (
        sum(line["cents"] for line in bank_only) - sum(row["cents"] for row in app_only)
        + sum(row["gap"] for row in value_gaps)
        + (operations[0] - operations[1])
    )
    explained_cents = sum(cents for cents, _text in explained)
    rest = difference - explained_cents - movements

    yield_max = max(YIELD_FLOOR_CENTS, int(abs(bank_cents) * YIELD_SHARE))
    label = yield_label(lines)
    incomes = known_incomes(conn, user_id, account["account_id"], lines, rows, today)
    guess = guess_rest(rest, incomes, yield_max, label, currency)
    if guess:
        explained.extend(guess)
        rest -= sum(cents for cents, _text in guess)
    report["explained"] = explained
    report["movements"] = movements
    report["unexplained"] = rest + movements
    return report


def guess_rest(rest, incomes, yield_max, label, currency):
    """A sobra (centavos) como uma receita conhecida (+ rendimento) ou so
    rendimento; `label` None: a conta tem linha de rendimento, nada e
    rendimento. Devolve [(centavos, texto)], ou None se nada explica."""
    if not rest:
        return []
    best = None
    for cents, description in incomes:
        remainder = rest - cents
        fits = abs(remainder) <= TOLERANCE_CENTS or (label and 0 < remainder <= yield_max)
        if fits and (best is None or abs(remainder) < abs(best[1])):
            best = (cents, remainder, description)
    if best:
        cents, remainder, description = best
        parts = [(cents, f"{money_text(cents, currency)} = {description}: provável linha ainda não enviada pela Pluggy")]
        if remainder > 0 and label:
            parts.append((remainder, f"{money_text(remainder, currency)}: {label}"))
        elif remainder:
            parts.append((remainder, f"{money_text(remainder, currency, signed=True)}: arredondamento"))
        return parts
    if label and 0 < rest <= yield_max:
        return [(rest, f"{money_text(rest, currency)}: {label}")]
    return None


# ---------------------------------------------------------------------------
# Saida
# ---------------------------------------------------------------------------

def _line(row, currency, note="", indent="    "):
    text = f"{indent}{day_text(row['date'])}  {money_text(row['cents'], currency, signed=True):>16}  {row['description'] or ''}"
    return f"{text}{note}"


def print_report(report, today):
    account = report["account"]
    currency = account["currency"]
    print(f"== {account['name']} (Pluggy: {account['pluggy_name']}, {account['connector_name']}) ==")
    print(f"  Saldo no app:     {money_text(report['app'], currency)} (até {day_text(today)})")
    if report["bank"] is None:
        print("  Saldo na Pluggy:  sem saldo")
        print("  Veredito: sem saldo do banco para conferir")
        return True
    print(f"  Saldo na Pluggy:  {money_text(report['bank'], currency)} (lido em {moment_text(account['balance_at'])};"
          f" o banco falou com a Pluggy em {moment_text(account['pluggy_updated_at'])})")
    print(f"  Diferença:        {money_text(report['difference'], currency, signed=True)} (Pluggy - app)")
    if not report["difference"]:
        print("  Veredito: bate")
        return True

    if report["autopays"]:
        print("  Débito automático lançado no app e ainda não debitado pelo banco (esperado, não mexer):")
        for row in report["autopays"]:
            print(_line(row, currency, note=f" ({row['card'] or 'cartão'})"))
    if report["newer"]:
        print("  Lançados depois da última leitura do banco (a Pluggy ainda não teve como trazer):")
        for row in report["newer"][:MAX_LISTED]:
            print(_line(row, currency))
    if report["awaiting"]:
        print("  Esperando no Aprovar:")
        for line in report["awaiting"][:MAX_LISTED]:
            print(_line(line, currency))
    if report.get("yields"):
        total = sum(row["cents"] for row in report["yields"])
        print(f"  Rendimento que o app já lançou pelo saldo (sem linha no banco): {len(report['yields'])}, "
              f"{money_text(total, currency, signed=True)}")
    if report["exchange"]:
        total = sum(row["cents"] for row in report["exchange"])
        print(f"  Entradas de câmbio sem linha nesta conta (a Pluggy as lista noutra gaveta): "
              f"{len(report['exchange'])}, {money_text(total, currency, signed=True)}")

    if report["operations"]:
        bank, app = report["operations"]
        print(f"  Operações da carteira desde {day_text(report['window'])}: o banco liquidou "
              f"{money_text(bank, currency, signed=True)} (linhas cobertas), o app tem "
              f"{money_text(app, currency, signed=True)} => {money_text(bank - app, currency, signed=True)} na diferença")

    months = defaultdict(lambda: {"bank": [], "app": [], "gaps": []})
    for line in report["bank_only"]:
        months[line["date"][:7]]["bank"].append(line)
    for row in report["app_only"]:
        months[row["date"][:7]]["app"].append(row)
    for row in report["value_gaps"]:
        months[row["date"][:7]]["gaps"].append(row)
    print(f"  Por mês (desde {day_text(report['window'])}, o início das linhas da Pluggy):")
    if not months:
        print("    nenhum movimento sem par")
    for month in sorted(months):
        entry = months[month]
        bank = sum(line["cents"] for line in entry["bank"])
        app = sum(row["cents"] for row in entry["app"])
        gaps = sum(row["gap"] for row in entry["gaps"])
        net = bank - app + gaps
        parts = []
        if entry["bank"]:
            parts.append(f"só no banco {money_text(bank, currency, signed=True)} ({len(entry['bank'])})")
        if entry["app"]:
            parts.append(f"só no app {money_text(app, currency, signed=True)} ({len(entry['app'])})")
        if entry["gaps"]:
            parts.append(f"valor diferente {money_text(gaps, currency, signed=True)} ({len(entry['gaps'])})")
        print(f"    {month_text(month)}: {'; '.join(parts)} => {money_text(net, currency, signed=True)} na diferença")
        for line in entry["bank"][:MAX_LISTED]:
            print(_line(line, currency, note="  [só no banco]", indent="      "))
        for row in entry["app"][:MAX_LISTED]:
            print(_line(row, currency, note="  [só no app]", indent="      "))
        for row in entry["gaps"][:MAX_LISTED]:
            print(_line(row, currency, note=f"  [banco difere em {money_text(row['gap'], currency, signed=True)}]", indent="      "))

    reasons = [text for _cents, text in report["explained"]]
    if not report["unexplained"]:
        print(f"  Veredito: explicado: {'; '.join(reasons)}")
        return True
    notes = []
    if report["movements"]:
        notes.append(f"{money_text(report['movements'], currency, signed=True)} nos movimentos sem par e nas operações acima")
    if reasons:
        notes.append(f"já explicado: {'; '.join(reasons)}")
    detail = f" ({'; '.join(notes)})" if notes else ""
    print(f"  Veredito: diferença sem explicação: {money_text(report['unexplained'], currency, signed=True)}{detail}")
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Confere o saldo de cada conta mapeada na Pluggy com o do app, so lendo.")
    parser.add_argument("--email", required=True, help="O e-mail exato do usuario.")
    parser.add_argument("--db", "--database", dest="database", default=DATABASE_PATH,
                        help="O arquivo do banco (padrao: o do app).")
    parser.add_argument("--today", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    path = os.path.abspath(args.database).replace("\\", "/")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        user = conn.execute("SELECT id FROM users WHERE email = ?", (args.email,)).fetchone()
        if not user:
            print(f"Usuario nao encontrado: {args.email}", file=sys.stderr)
            return 2
        today = (date.fromisoformat(args.today) if args.today else local_today()).isoformat()
        cards = card_names(conn, user["id"])
        reports = [reconcile(conn, user["id"], account, today, cards) for account in mapped_accounts(conn, user["id"])]
    finally:
        conn.close()
    print(f"Conciliação bancária em {day_text(today)}: {len(reports)} conta(s) mapeada(s) na Pluggy")
    ok = True
    for report in reports:
        print()
        ok = print_report(report, today) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
