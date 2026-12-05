"""scripts/check_bank_reconciliation.py: o saldo da Pluggy x o do app por conta
mapeada, so lendo (2026-12-05). O banco e o dos testes (as migracoes de
verdade); as linhas da Pluggy entram por SQL, como o pull as grava, e o script
roda numa copia, com o relogio dele (`--today`) parado num sabado."""

import importlib
import sqlite3
import subprocess
import sys
import uuid

TODAY = "2026-12-05"
STAMP = "2026-12-05T12:00:00.000Z"


def _id():
    return str(uuid.uuid4())


class World:
    """Contas, lancamentos e linhas da Pluggy de um usuario, direto no banco."""

    def __init__(self, user):
        self.user = user
        self.conn = sqlite3.connect(importlib.import_module("config").DATABASE_PATH)
        self.item = _id()
        self.execute(
            "INSERT INTO open_finance_items (id, user_id, pluggy_item_id, connector_name, pluggy_updated_at)"
            " VALUES (?, ?, ?, 'MeuPluggy', ?)",
            (self.item, user["id"], _id(), STAMP),
        )

    def execute(self, sql, params):
        self.conn.execute(sql, params)
        self.conn.commit()

    def account(self, name, initial, bank_balance, currency="BRL", kind="CHECKING"):
        account_id, of_account_id = _id(), _id()
        self.execute(
            "INSERT INTO accounts (id, user_id, name, type, initial_balance, currency) VALUES (?, ?, ?, ?, ?, ?)",
            (account_id, self.user["id"], name, kind, initial, currency),
        )
        self.execute(
            "INSERT INTO open_finance_accounts (id, user_id, of_item_id, pluggy_account_id, type, name, currency,"
            " balance, balance_at, account_id, synced_until) VALUES (?, ?, ?, ?, 'BANK', ?, ?, ?, ?, ?, ?)",
            (of_account_id, self.user["id"], self.item, _id(), f"pluggy {name}", currency, bank_balance, STAMP,
             account_id, TODAY),
        )
        return account_id, of_account_id

    def row(self, account_id, kind, amount, day, description, source_type=None, source_id=None):
        row_id = _id()
        self.execute(
            "INSERT INTO transactions (id, user_id, account_id, amount, date, category, description, type,"
            " source_type, source_id, created_at) VALUES (?, ?, ?, ?, ?, 'Outros', ?, ?, ?, ?, ?)",
            (row_id, self.user["id"], account_id, amount, day, description, kind, source_type, source_id,
             f"{day}T03:00:00.000Z"),
        )
        return row_id

    def line(self, of_account_id, cents, day, description, target=None, role=None):
        line_id = _id()
        self.execute(
            "INSERT INTO open_finance_transactions (id, user_id, of_account_id, pluggy_transaction_id, dedup_key,"
            " direction, amount_cents, raw_amount_cents, date, occurred_at, description, role, target_table, target_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (line_id, self.user["id"], of_account_id, line_id, f"pluggy:{line_id}", "IN" if cents > 0 else "OUT",
             abs(cents), cents, day, day, description, role or ("MATCHED" if target else "SOURCE"),
             "transactions" if target else None, target),
        )

    def card(self, name):
        card_id = _id()
        self.execute(
            "INSERT INTO credit_cards (id, user_id, name, due_day, closing_day) VALUES (?, ?, ?, 5, 28)",
            (card_id, self.user["id"], name),
        )
        return card_id

    def run(self, tmp_path, email=None):
        copy = tmp_path / "copy.db"
        target = sqlite3.connect(copy)
        self.conn.backup(target)
        target.close()
        self.conn.close()
        backend = importlib.import_module("identity_invariants").__file__.rsplit("identity_invariants", 1)[0]
        return subprocess.run(
            [sys.executable, "scripts/check_bank_reconciliation.py", "--email", email or self.user["email"],
             "--db", str(copy), "--today", TODAY],
            cwd=backend, capture_output=True, text=True, check=False,
        )


def _verdicts(stdout):
    return [line.strip() for line in stdout.splitlines() if line.strip().startswith("Veredito:")]


def test_linked_and_paired_movements_match(client, user, tmp_path):
    world = World(user)
    account, of_account = world.account("BB", 100.0, 120.0)
    pix = world.row(account, "INCOME", 50.0, "2026-11-10", "Pix recebido")
    world.line(of_account, 5000, "2026-11-10", "PIX RECEBIDO", target=pix)
    # Sem vinculo gravado: o mesmo valor ate 3 dias depois faz o par.
    world.row(account, "EXPENSE", 30.0, "2026-11-20", "Mercado")
    world.line(of_account, -3000, "2026-11-22", "COMPRA MERCADO")
    result = world.run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Diferença:        R$ 0,00" in result.stdout
    assert _verdicts(result.stdout) == ["Veredito: bate"]


def test_pending_autopay_is_listed_apart_and_explains_the_gap(client, user, tmp_path):
    world = World(user)
    account, of_account = world.account("BTG", 1000.0, 1000.0)
    card = world.card("BTG black")
    salary = world.row(account, "INCOME", 200.0, "2026-11-30", "Salario")
    world.line(of_account, 20000, "2026-11-30", "SALARIO", target=salary)
    world.row(account, "EXPENSE", 200.0, "2026-12-01", "Aluguel")
    world.line(of_account, -20000, "2026-12-01", "ALUGUEL")
    world.row(account, "EXPENSE", 938.33, TODAY, "Fatura 12/2026", "CC_AUTOPAY", f"{card}:2026-12")
    result = world.run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Diferença:        +R$ 938,33" in out
    assert "Débito automático lançado no app e ainda não debitado pelo banco" in out
    assert "05/12/2026        -R$ 938,33  Fatura 12/2026 (BTG black)" in out
    assert "nenhum movimento sem par" in out
    assert _verdicts(out) == [
        "Veredito: explicado: débito automático ainda não debitado pelo banco: R$ 938,33 (BTG black, 05/12/2026)"
    ]


def test_a_repeated_income_missing_from_the_feed_explains_the_rest(client, user, tmp_path):
    world = World(user)
    # A bolsa de 700,00 caiu em outubro e novembro (a de novembro digitada com
    # outro nome); em dezembro o banco ja tem e a Pluggy ainda nao mandou a linha.
    account, of_account = world.account("BB", 0.0, 1400.02 + 700.0)
    october = world.row(account, "INCOME", 700.0, "2026-10-02", "Ordem Bancaria 33654831000136 Conselho Nac")
    world.line(of_account, 70000, "2026-10-02", "ORDEM BANCARIA 33654831000136 CONSELHO NAC", target=october)
    november = world.row(account, "INCOME", 700.0, "2026-11-07", "Bolsa IC")
    world.line(of_account, 70000, "2026-11-09", "ORDEM BANCARIA 33654831000136 CONSELHO NAC", target=november)
    world.line(of_account, -2, "2026-12-03", "BB Rende Fácil", role="COVERED")
    # Outra conta: a sobra e uma recorrente de receita dela.
    flash, _flash_of = world.account("Flash", 0.0, 1050.0)
    world.execute(
        "INSERT INTO recurring_transactions (id, user_id, account_id, category, description, type, amount, frequency,"
        " start_date, next_run_date) VALUES (?, ?, ?, 'Receita', 'VA', 'INCOME', 1050, 'MONTHLY', '2026-11-27',"
        " '2026-12-27')",
        (_id(), user["id"], flash),
    )
    result = world.run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    bb, va = _verdicts(result.stdout)
    assert bb == (
        "Veredito: explicado: R$ 700,00 = ORDEM BANCARIA 33654831000136 CONSELHO NAC (em 2 meses): provável linha "
        "ainda não enviada pela Pluggy; R$ 0,02: provável rendimento (Rende Fácil)"
    )
    assert va == "Veredito: explicado: R$ 1.050,00 = recorrente: VA: provável linha ainda não enviada pela Pluggy"


def test_a_small_rest_is_yield_only_without_yield_lines(client, user, tmp_path):
    world = World(user)
    wise, wise_of = world.account("Wise", 100.0, 110.65, currency="USD")
    sent = world.row(wise, "EXPENSE", 10.0, "2026-07-26", "Transfer sent")
    world.line(wise_of, -1000, "2026-07-26", "Transfer sent", target=sent)
    world.row(wise, "INCOME", 20.27, "2026-10-06", "Money added")
    world.line(wise_of, 2027, "2026-10-06", "Money added")
    # O BTG manda o rendimento como linha: a mesma sobra la nao e rendimento.
    btg, btg_of = world.account("BTG", 100.0, 100.39)
    paid = world.row(btg, "INCOME", 0.01, "2026-12-01", "Rendimento")
    world.line(btg_of, 1, "2026-12-01", "ValorRendimentoSaldoRemunerado", target=paid)
    result = world.run(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Diferença:        +US$ 0,38 (Pluggy - app)" in result.stdout
    btg_verdict, wise_verdict = _verdicts(result.stdout)
    assert wise_verdict == "Veredito: explicado: US$ 0,38: provável rendimento (o feed não traz linha de rendimento)"
    assert btg_verdict == "Veredito: diferença sem explicação: +R$ 0,38"


def test_yield_the_app_recorded_by_the_balance_is_not_app_only(client, user, tmp_path):
    # services/balance_yield.py gravou os 0,38 (BALANCE_YIELD): sem linha no
    # banco de proposito; como na Conferencia, nao e "so no app" e a conta bate.
    world = World(user)
    wise, wise_of = world.account("Wise", 100.0, 100.38, currency="USD")
    world.row(wise, "INCOME", 0.38, "2026-12-05", "Rendimento Wise", source_type="BALANCE_YIELD",
              source_id=f"{wise}:2026-12")
    sent = world.row(wise, "EXPENSE", 10.0, "2026-11-26", "Transfer sent")
    world.line(wise_of, -1000, "2026-11-26", "Transfer sent", target=sent)
    world.row(wise, "INCOME", 10.0, "2026-11-20", "Money added")
    world.line(wise_of, 1000, "2026-11-20", "Money added")
    result = world.run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Diferença:        US$ 0,00" in result.stdout
    assert _verdicts(result.stdout) == ["Veredito: bate"]


def test_a_bank_line_missing_in_the_app_is_unexplained(client, user, tmp_path):
    world = World(user)
    account, of_account = world.account("Corretora", 0.0, -180.70, kind="BROKERAGE")
    world.line(of_account, -18070, "2026-11-12", "LIQ BOLSA SLCE3")
    deposit = world.row(account, "INCOME", 50.0, "2026-11-01", "Aporte")
    world.line(of_account, 5000, "2026-11-01", "TED RECEBIDA", target=deposit)
    world.line(of_account, -5000, "2026-11-03", "LIQ BOLSA PETR4", role="COVERED")
    world.row(account, "EXPENSE", 50.0, "2026-11-03", "Compra de investimento: PETR4", "INVESTMENT_TRANSACTION", _id())
    world.row(account, "EXPENSE", 12.5, "2026-11-20", "Taxa que o banco nao cobrou")
    result = world.run(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    out = result.stdout
    assert "Diferença:        -R$ 168,20 (Pluggy - app)" in out
    assert "11/2026: só no banco -R$ 180,70 (1); só no app -R$ 12,50 (1) => -R$ 168,20 na diferença" in out
    assert "12/11/2026        -R$ 180,70  LIQ BOLSA SLCE3  [só no banco]" in out
    assert "Operações da carteira" not in out
    assert _verdicts(out) == [
        "Veredito: diferença sem explicação: -R$ 168,20 (-R$ 168,20 nos movimentos sem par e nas operações acima)"
    ]


def test_unknown_email_exits_2(client, user, tmp_path):
    result = World(user).run(tmp_path, email="ninguem@example.com")
    assert result.returncode == 2
