"""Inicio: o saldo em contas, as contas e o fluxo do mes (GET /api/home).

O `buildMonthlyFlow()` + `bankingTransactions()` que o cliente rodava sobre
todo o historico, aqui, em centavos inteiros (proposta home-attention-invoices.md):

1. A visao bancaria. Linha que nao e transferencia numa conta Corretora fica
   de fora; transferencia entre dois bancos (ou entre duas Corretoras) nao e
   fluxo; banco -> Corretora e aporte do lado do banco, e a volta, resgate.
   O caixa da carteira (`INVESTMENT_SOURCE_TYPES`) numa conta de banco tambem
   e aporte (saida) ou resgate (entrada): investimento e a origem da linha,
   nunca a categoria (039).
2. Receita e despesa sao so a parte do dono (032); a dos outros vai para
   `others_received` / `others_paid`. O pagamento de fatura nunca e despesa
   (ele e a soma de compras ja contadas), mas mexe no saldo.
3. A compra no cartao conta inteira no mes da compra, paga ou em aberto; o
   estorno (033) abate inteiro no mes dele e nunca e dividido.
4. O saldo de fim de mes parte do saldo inicial das contas em reais que nao
   sao Corretora (arquivadas inclusive; a Conta global fica de fora) mais tudo antes da janela.

Cada linha vira centavos como no cliente (`Math.round(x * 100)`): a soma e de
inteiros, sem erro de ponto flutuante. `local_today()` e lido por nome aqui.
"""

import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from money import rounded_money
from services import auto_record, review, spending_rules
from services.accounts import account_balance_rows, ensure_default_account, serialize_account
from services.card_invoices import invoice_summary, next_invoices, open_invoices
from services.fx import with_balance_in_brl
from services.investments import PORTFOLIO_ACCOUNT_TYPE
from services.invoices import apply_due_autopay, local_today
from services.proceeds_cash import apply_paid_proceeds
from validators import ValidationError, shift_month

MAX_MONTHS = 24
BRT = timezone(timedelta(hours=-3))


def investment_flow_sql(row="t.", origin="origin.", target="target."):
    """As condicoes SQL de aporte e de resgate vistos das contas.

    Uma regra so para o "Investido" do Inicio (aqui) e o do plano do mes
    (`month_investment_flow()`): os dois nunca discordam. `origin`/`target` sao
    as contas de `account_id` e `transfer_account_id` (LEFT JOIN).
    """
    from_portfolio = spending_rules.brokerage_account_sql(origin)
    to_portfolio = spending_rules.brokerage_account_sql(target)
    # A Reserva (059) nao e banco nem carteira: o que entra e sai dela so
    # muda o saldo em contas (banking_month_rows), nunca e aporte nem resgate.
    from_reserve = spending_rules.reserve_account_sql(origin)
    to_reserve = spending_rules.reserve_account_sql(target)
    from_bank = f"NOT {from_portfolio} AND NOT {from_reserve}"
    portfolio_cash = spending_rules.investment_cash_sql(row)
    return {
        "aporte": (
            f"(({row}type = 'TRANSFER' AND {from_bank} AND {to_portfolio})"
            f" OR ({row}type = 'EXPENSE' AND {from_bank} AND {portfolio_cash}))"
        ),
        "resgate": (
            f"(({row}type = 'TRANSFER' AND {from_portfolio} AND NOT {to_portfolio} AND NOT {to_reserve})"
            f" OR ({row}type = 'INCOME' AND {from_bank} AND {portfolio_cash}))"
        ),
        "from_bank": from_bank,
        "from_reserve": from_reserve,
        "to_portfolio": to_portfolio,
        "to_reserve": to_reserve,
        "portfolio_cash": portfolio_cash,
    }


def _cents(expression):
    return f"CAST(ROUND(({expression}) * 100) AS INTEGER)"


def _others_cents(row=""):
    return _cents(
        f"CASE {row}share_mode WHEN 'OTHERS' THEN {row}amount"
        f" WHEN 'SPLIT' THEN COALESCE({row}share_others_amount, 0) ELSE 0 END"
    )


def banking_month_rows(conn, current_user_id):
    """Por mes (AAAA-MM), em centavos: cash, income, expense, invested,
    redeemed, others_paid e others_received das contas, na visao bancaria."""
    cases = investment_flow_sql()
    from_bank = cases["from_bank"]
    amount = _cents("t.amount")
    others = _others_cents("t.")
    # Despesa ou receita de verdade: o pagamento de fatura nao e nenhuma das
    # duas (dono 2026-11-13); ele so mexe no saldo (`cash`).
    plain = (
        f"t.type != 'TRANSFER' AND {from_bank} AND NOT {cases['portfolio_cash']}"
        f" AND NOT {spending_rules.month_summary_sql('t.')}"
        f" AND NOT {spending_rules.invoice_payment_sql('t.')}"
    )
    # A transferencia com a conta global (outra moeda) muda o saldo em reais.
    origin_reais = spending_rules.reais_account_sql("origin.")
    target_reais = spending_rules.reais_account_sql("target.")
    leaves_reais = f"(t.type = 'TRANSFER' AND {origin_reais} AND NOT {target_reais})"
    enters_reais = f"(t.type = 'TRANSFER' AND NOT {origin_reais} AND {target_reais})"
    # Banco <-> Reserva: o dinheiro sai do saldo em contas (ou volta a ele).
    bank_target = f"NOT {cases['to_portfolio']} AND NOT {cases['to_reserve']} AND {target_reais}"
    to_reserve = f"(t.type = 'TRANSFER' AND {from_bank} AND {origin_reais} AND {cases['to_reserve']})"
    from_reserve = f"(t.type = 'TRANSFER' AND {cases['from_reserve']} AND {bank_target})"
    return conn.execute(
        f"""
        SELECT
          substr(t.date, 1, 7) AS month,
          SUM(CASE
                WHEN {leaves_reais} THEN -{amount}
                WHEN {enters_reais} THEN {_cents("COALESCE(t.transfer_amount, 0)")}
                WHEN {to_reserve} THEN -{amount}
                WHEN {from_reserve} THEN {amount}
                WHEN t.type = 'TRANSFER' AND {cases['aporte']} THEN -{amount}
                WHEN t.type = 'TRANSFER' AND {cases['resgate']} THEN {amount}
                WHEN t.type = 'TRANSFER' OR NOT {from_bank} THEN 0
                WHEN t.type = 'INCOME' THEN {amount}
                WHEN t.type = 'EXPENSE' THEN -{amount}
                ELSE 0 END) AS cash,
          SUM(CASE WHEN {cases['aporte']} THEN {amount} ELSE 0 END) AS invested,
          SUM(CASE WHEN {cases['resgate']} THEN {amount} ELSE 0 END) AS redeemed,
          SUM(CASE WHEN {plain} AND t.type = 'INCOME' THEN {amount} - {others} ELSE 0 END) AS income,
          SUM(CASE WHEN {plain} AND t.type = 'INCOME' THEN {others} ELSE 0 END) AS others_received,
          SUM(CASE WHEN {plain} AND t.type = 'EXPENSE' THEN {amount} - {others} ELSE 0 END) AS expense,
          SUM(CASE WHEN {plain} AND t.type = 'EXPENSE' THEN {others} ELSE 0 END) AS others_paid
        FROM transactions t
        LEFT JOIN accounts origin ON origin.id = t.account_id AND origin.user_id = t.user_id
        LEFT JOIN accounts target ON target.id = t.transfer_account_id AND target.user_id = t.user_id
        WHERE t.user_id = ?
          -- A conta global (outra moeda) fica fora dos totais em reais; a
          -- transferencia para ela e so transferencia.
          AND (t.type = 'TRANSFER' OR COALESCE(origin.currency, 'BRL') = 'BRL')
        GROUP BY substr(t.date, 1, 7)
        """,
        (current_user_id,),
    ).fetchall()


def card_month_rows(conn, current_user_id, first_month, last_month):
    """Compras no cartao por mes da compra, pagas e em aberto, em centavos."""
    amount = _cents("amount")
    others = _others_cents()
    return conn.execute(
        f"""
        SELECT
          substr(purchase_date, 1, 7) AS month,
          SUM(CASE WHEN kind = 'REFUND' THEN -{amount} ELSE {amount} - {others} END) AS expense,
          SUM(CASE WHEN kind = 'REFUND' THEN 0 ELSE {others} END) AS others_paid
        FROM cc_expenses
        WHERE user_id = ? AND substr(purchase_date, 1, 7) BETWEEN ? AND ?
        GROUP BY substr(purchase_date, 1, 7)
        """,
        (current_user_id, first_month, last_month),
    ).fetchall()


def person_key(name):
    """O nome de quem pagou, para comparar: sem acento, caixa ou espaco a mais.
    O repasse sem nome ("Outra pessoa") e de qualquer um (`ANYONE`)."""
    text = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    key = " ".join(text.lower().split())
    return ANYONE if key in ("", "outra pessoa") else key


ANYONE = ""


def _add(months, moment_key, person, cents):
    people = months.setdefault(moment_key, {})
    key = person_key(person)
    people[key] = people.get(key, 0) + int(cents or 0)


def settled_others_by_month(conn, current_user_id):
    """{mes: {pessoa: centavos}} do que outras pessoas ja pagaram sem dizer com que
    receita, pelo dia (local) em que o dono marcou: a parte dos outros de despesas
    e compras no cartao. A que tem `share_paid_by` (a receita existe) ja sai dessa
    receita (`services.sharing.link_income()`) e fica de fora."""
    months = {}
    linked = (
        " AND NOT EXISTS (SELECT 1 FROM transactions paid WHERE paid.id = {row}share_paid_by"
        " AND paid.user_id = {row}user_id AND paid.type = 'INCOME')"
    )
    queries = (
        f"SELECT t.share_settled_at AS settled, t.share_person AS person, {_others_cents('t.')} AS cents"
        " FROM transactions t"
        " LEFT JOIN accounts a ON a.id = t.account_id AND a.user_id = t.user_id"
        " WHERE t.user_id = ? AND t.type = 'EXPENSE' AND t.share_mode IS NOT NULL"
        " AND t.share_settled_at IS NOT NULL AND COALESCE(a.currency, 'BRL') = 'BRL'"
        + linked.format(row="t."),
        f"SELECT c.share_settled_at AS settled, c.share_person AS person, {_others_cents('c.')} AS cents"
        " FROM cc_expenses c"
        " WHERE c.user_id = ? AND c.share_mode IS NOT NULL AND c.share_settled_at IS NOT NULL"
        + linked.format(row="c."),
    )
    for query in queries:
        for row in conn.execute(query, (current_user_id,)).fetchall():
            moment = datetime.fromisoformat(row["settled"].replace("Z", "+00:00")).astimezone(BRT)
            _add(months, moment.strftime("%Y-%m"), row["person"], row["cents"])
    return months


def received_others_by_month(conn, current_user_id):
    """{mes: {pessoa: centavos}} dos repasses: a parte dos outros das receitas em
    reais que nao pagou um item de A receber com nome (essas ja se acertaram)."""
    months = {}
    rows = conn.execute(
        f"""
        SELECT substr(t.date, 1, 7) AS month, t.share_person AS person, {_others_cents('t.')} AS cents
        FROM transactions t
        LEFT JOIN accounts a ON a.id = t.account_id AND a.user_id = t.user_id
        WHERE t.user_id = ? AND t.type = 'INCOME' AND t.share_mode IS NOT NULL
          AND COALESCE(a.currency, 'BRL') = 'BRL'
          AND COALESCE(a.type, '') != '{PORTFOLIO_ACCOUNT_TYPE}'
          AND NOT EXISTS (SELECT 1 FROM transactions x WHERE x.user_id = t.user_id AND x.share_paid_by = t.id)
          AND NOT EXISTS (SELECT 1 FROM cc_expenses x WHERE x.user_id = t.user_id AND x.share_paid_by = t.id)
        """,
        (current_user_id,),
    ).fetchall()
    for row in rows:
        _add(months, row["month"], row["person"], row["cents"])
    return months


def apply_settled_others(by_month, settled, received):
    """O dinheiro pago para os outros abate a receita ao ser marcado como pago: quem
    pagou mandou o dinheiro, e o Pix dele entrou como receita. O repasse do mes da
    **mesma pessoa** (ou um sem nome) e o que dele sobrou do mes anterior cobrem
    primeiro: nada abate duas vezes, e o repasse do pai nunca cobre o que o tio
    pagou. A diferenca passa de receita a repasse; o resultado do mes nao muda."""
    spare = {}
    for key in sorted(set(settled) | set(received)):
        got = received.get(key, {})
        available = {person: got.get(person, 0) + spare.get(person, 0) for person in set(got) | set(spare)}
        uncovered = 0
        for person, cents in sorted(settled.get(key, {}).items(), key=lambda item: item[0] == ANYONE):
            for source in (person, ANYONE):
                take = min(available.get(source, 0), cents)
                available[source] = available.get(source, 0) - take
                cents -= take
            uncovered += cents
        spare = {person: min(value, got.get(person, 0)) for person, value in available.items()}
        month = by_month.get(key)
        if month is None:
            continue
        cut = min(uncovered, month["income"])
        month["income"] -= cut
        month["others_received"] += cut


def income_after_settled(conn, current_user_id, month, income):
    """A receita do mes (reais) depois do que `apply_settled_others()` abate: o plano
    e o Resumo dizem o mesmo numero."""
    cents = int(Decimal(str(income or 0)).scaleb(2).to_integral_value())
    by_month = {month: {"income": cents, "others_received": 0}}
    apply_settled_others(
        by_month, settled_others_by_month(conn, current_user_id), received_others_by_month(conn, current_user_id)
    )
    return _reais(by_month[month]["income"])


def is_portfolio(account):
    return account.get("type") == PORTFOLIO_ACCOUNT_TYPE


def is_reserve(account):
    """A conta Reserva (059): fora do saldo em contas, mostrada a parte."""
    return bool(account.get("is_reserve"))


def is_foreign(account):
    """A Conta global (047): conta em outra moeda. Fica fora do saldo em contas
    (dono, 2026-10-30): so aparece na propria tela e em Ajustes > Contas."""
    return str(account.get("currency") or "BRL").upper() != "BRL"


def _reais(cents):
    return rounded_money(Decimal(int(cents or 0)) / 100)


FLOW_FIELDS = ("income", "expense", "invested", "redeemed", "others_paid", "others_received")


def monthly_flow(conn, current_user_id, accounts, keys):
    """`flow` de /api/home: um item por mes de `keys`, em reais."""
    by_month = {key: dict.fromkeys((*FLOW_FIELDS, "cash"), 0) for key in keys}
    opening = sum(
        int(Decimal(str(account.get("initial_balance") or 0)).scaleb(2).to_integral_value())
        for account in accounts
        if not is_portfolio(account) and not is_foreign(account) and not is_reserve(account)
    )
    for row in banking_month_rows(conn, current_user_id):
        month = row["month"] or ""
        if month < keys[0]:
            opening += int(row["cash"] or 0)
            continue
        target = by_month.get(month)
        if target is None:
            continue
        for field in (*FLOW_FIELDS, "cash"):
            target[field] += int(row[field] or 0)
    for row in card_month_rows(conn, current_user_id, keys[0], keys[-1]):
        target = by_month.get(row["month"])
        if target is not None:
            target["expense"] += int(row["expense"] or 0)
            target["others_paid"] += int(row["others_paid"] or 0)
    apply_settled_others(
        by_month, settled_others_by_month(conn, current_user_id), received_others_by_month(conn, current_user_id)
    )

    flow = []
    running = opening
    for key in keys:
        month = by_month[key]
        running += month["cash"]
        net = (
            month["income"] - month["expense"] - month["invested"] + month["redeemed"]
            + month["others_received"] - month["others_paid"]
        )
        flow.append({
            "month": key,
            **{field: _reais(month[field]) for field in FLOW_FIELDS},
            "net": _reais(net),
            "balance": _reais(running),
        })
    return flow


def parse_months(raw):
    if raw in (None, ""):
        return 1
    try:
        months = int(str(raw).strip())
    except ValueError:
        raise ValidationError("Meses deve ser um numero inteiro.") from None
    if not 1 <= months <= MAX_MONTHS:
        raise ValidationError(f"Meses deve ficar entre 1 e {MAX_MONTHS}.")
    return months


def prepare_reads(conn, current_user_id, today):
    """O que as leituras substituidas faziam antes de ler: a conta padrao, o
    debito automatico vencido, os proventos pagos e o que esperava o prazo
    para gravar sozinho (045: o Samsung sem o banco, a transferencia sem par)."""
    ensure_default_account(conn, current_user_id)
    auto_record.record_due(conn, current_user_id, today=today)
    apply_due_autopay(conn, current_user_id, today=today)
    apply_paid_proceeds(conn, current_user_id)


def account_list(conn, current_user_id):
    """Todas as contas, arquivadas e Corretora inclusive, com `balance_brl`:
    o que GET /api/accounts?include_archived=1 devolve."""
    return [
        with_balance_in_brl(conn, current_user_id, serialize_account(row))
        for row in account_balance_rows(conn, current_user_id)
    ]


def consolidated_balance(accounts):
    """Saldo em contas: a soma do saldo de toda conta em reais que nao e
    Corretora, arquivadas inclusive. A Conta global (dono, 2026-10-28) fica de
    fora: o saldo dela so aparece na tela dela, em dolar. A Reserva (059) tambem:
    e dinheiro guardado, mostrado a parte (`reserve_balance()`)."""
    total = sum(
        (Decimal(str(account["balance_brl"])) for account in accounts
         if not is_portfolio(account) and not is_foreign(account) and not is_reserve(account)
         and account.get("balance_brl") is not None),
        Decimal("0"),
    )
    return rounded_money(total)


def reserve_balance(accounts):
    """O que esta guardado: a soma das contas Reserva (arquivadas inclusive)."""
    total = sum(
        (Decimal(str(account["balance_brl"])) for account in accounts
         if is_reserve(account) and account.get("balance_brl") is not None),
        Decimal("0"),
    )
    return rounded_money(total)


def balance_projections(balance, invoices, today):
    """O cabecalho de Extrato e Cartoes: o saldo em contas menos o cartao em
    aberto — ate a fatura do mes que vem (`next_month`) ou todo (`global`).
    Estorno abate (o total da fatura ja e com sinal)."""
    next_key = shift_month(today.strftime("%Y-%m"), 1)
    up_to_next = sum(
        (item["total"] for item in invoices if item["key"] <= next_key), Decimal("0")
    )
    everything = sum((item["total"] for item in invoices), Decimal("0"))
    base = Decimal(str(balance))
    return {
        "next_month": rounded_money(base - up_to_next),
        "global": rounded_money(base - everything),
    }


def build_home(conn, current_user_id, months=1):
    today = local_today()
    prepare_reads(conn, current_user_id, today)
    accounts = account_list(conn, current_user_id)
    current = today.strftime("%Y-%m")
    keys = [shift_month(current, offset) for offset in range(-(months - 1), 1)]
    flow = monthly_flow(conn, current_user_id, accounts, keys)
    last = flow[-1]

    invoices = open_invoices(conn, current_user_id, today)["invoices"]
    upcoming = next_invoices(invoices)
    closing_dates = sorted(item["closing_date"] for item in upcoming if not item["closed"])
    balance = consolidated_balance(accounts)
    return {
        "today": today.strftime("%Y-%m-%d"),
        "month": current,
        "consolidated_balance": balance,
        # A Reserva (059): fora do saldo em contas e dos investimentos.
        "reserve_balance": reserve_balance(accounts),
        # Gravados sozinhos que esperam o dono dizer "e meu" e a categoria (045).
        "review_count": review.count(conn, current_user_id),
        "projections": balance_projections(balance, invoices, today),
        "accounts": accounts,
        "summary": {
            "income": last["income"],
            "expense": last["expense"],
            "result": rounded_money(Decimal(str(last["income"])) - Decimal(str(last["expense"]))),
            "invested": last["invested"],
            "redeemed": last["redeemed"],
            "investment_net": rounded_money(Decimal(str(last["invested"])) - Decimal(str(last["redeemed"]))),
            "others_paid": last["others_paid"],
            "others_received": last["others_received"],
            "others_net": rounded_money(Decimal(str(last["others_received"])) - Decimal(str(last["others_paid"]))),
        },
        "flow": flow,
        "next_invoices": [invoice_summary(item) for item in upcoming],
        "next_invoices_total": rounded_money(sum((item["total"] for item in upcoming), Decimal("0"))),
        "next_closing_date": closing_dates[0] if closing_dates else None,
    }
