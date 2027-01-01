"""Desconectar e conectar o banco de novo (bug hunt 2026-12-28).

Desconectar apaga o item na Pluggy: a conexao nova traz as mesmas transacoes, e
as mesmas operacoes da corretora, com outras ids. O que estes testes protegem:

- nada do que ja estava no app entra de novo: conta, cartao, parcela, estorno,
  pagamento de fatura, transferencia, extrato da corretora e a carteira;
- o que esperava no Aprovar, foi recusado ou o dono mudou fica como estava;
- o que e novo entra uma vez.
"""

import importlib
import time
from datetime import date

import pytest

from finance_world import freeze
from identity_check import assert_identity
from open_finance_world import World, bank_tx, card_tx, fake_pluggy, open_finance_module  # noqa: F401
from test_open_finance_auto import auto_on

PAYMENT = "05100000"
TRANSFER = "04000000"


@pytest.fixture()
def world(client, auth, fake_pluggy):
    return World(client, auth, fake_pluggy)


def rows_of(table, user_id):
    with importlib.import_module("db").get_db() as conn:
        return [dict(row) for row in conn.execute(f"SELECT * FROM {table} WHERE user_id = ?", (user_id,)).fetchall()]


def renewed(txs):
    """The same movements as another connection lists them."""
    return [{**tx, "id": f"{tx['id']}-novo"} for tx in txs]


class Itau:
    def __init__(self, world):
        self.world = world
        self.account = world.account("Itaú")
        self.card = world.card("Itaú Visa")
        self.item_id = None

    def connect(self, bank=(), card=()):
        fake = self.world.fake
        pluggy_item = fake.add_item("Itaú")
        self.bank_pluggy = fake.add_account(pluggy_item, "BANK", number="1")
        self.card_pluggy = fake.add_account(pluggy_item, "CREDIT", name="Visa Itaú", number="4444", balance=-10)
        fake.transactions[self.bank_pluggy] = list(bank)
        fake.transactions[self.card_pluggy] = list(card)
        body = self.world.connect(pluggy_item)
        self.item_id = body["item_id"]
        item = next(entry for entry in body["items"] if entry["id"] == self.item_id)
        for entry in item["accounts"]:
            target = {"card_id": self.card} if entry["type"] == "CREDIT" else {"account_id": self.account}
            self.world.map(entry["id"], **target)
        self.sync()

    def sync(self):
        self.world.sync(self.item_id)
        self.world.sync(self.item_id)

    def disconnect(self):
        self.world.call("delete", f"/api/open-finance/items/{self.item_id}", json={"confirm": "Itaú"})

    def snapshot(self):
        return (
            sorted((row["id"], row["type"], row["amount"], row["date"]) for row in self.world.transactions()),
            sorted((row["id"], row["amount"], row["kind"], row["installment_info"], row["status"], row["invoice_month"])
                   for row in self.world.card_rows(self.card)),
        )


def test_nothing_already_recorded_comes_again(world, user):
    itau = Itau(world)
    fake = world.fake
    # Outro banco, que fica conectado: a outra ponta da transferencia.
    other = fake.add_item("Banco do Brasil")
    other_pluggy = fake.add_account(other, "BANK", name="Conta BB", number="77")
    fake.add_tx(other_pluggy, bank_tx(500, "2026-10-21", "PIX TRANSF", category_id=TRANSFER))
    body = world.connect(other)
    world.map(body["items"][0]["accounts"][0]["id"], account_id=world.account("BB", institution="Banco do Brasil"))
    bank = [
        bank_tx(-300, "2026-10-10", "PAGAMENTO FATURA", category_id=PAYMENT),
        bank_tx(-10, "2026-10-18", "CAFE"), bank_tx(-10, "2026-10-19", "CAFE"),
        bank_tx(-500, "2026-10-21", "PIX TRANSF", category_id=TRANSFER),
    ]
    card = [
        card_tx(300, "2026-09-28", "LOJA GRANDE"),
        card_tx(-300, "2026-10-10", "PAGAMENTO RECEBIDO", category_id=PAYMENT),
        card_tx(90, "2026-10-15", "PARCELADA", installment=1, total_installments=3, purchase_date="2026-10-15"),
        card_tx(-25, "2026-10-16", "ESTORNO LOJA"),
    ]
    itau.connect(bank, card)
    auto_on(world)
    itau.sync()
    before = itau.snapshot()
    assert (len(before[0]), len(before[1])) == (4, 5)
    itau.disconnect()
    itau.connect([*renewed(bank), bank_tx(-10, "2026-10-20", "CAFE")], renewed(card))
    world.sync(body["item_id"])
    after = itau.snapshot()
    assert after[1] == before[1]
    assert set(before[0]) <= set(after[0])
    assert [entry[1:] for entry in after[0] if entry not in before[0]] == [("EXPENSE", 10.0, "2026-10-20")]
    assert world.pending() == []
    assert_identity(user["id"])


def test_what_waited_was_denied_or_edited_stays_so(world, user):
    itau = Itau(world)
    bank = [bank_tx(-11, "2026-10-18", "ESPERA"), bank_tx(-22, "2026-10-19", "RECUSADA"),
            bank_tx(-33, "2026-10-20", "MUDADA")]
    itau.connect(bank)
    items = {item["amount"]: item for item in world.pending()}
    world.call("post", f"/api/inbox/{items[22.0]['id']}/deny", json={"version": items[22.0]["version"]})
    world.approve(items[33.0], amount=35.0)
    itau.disconnect()
    itau.connect(renewed(bank))
    assert [(item["id"], item["amount"]) for item in world.pending()] == [(items[11.0]["id"], 11.0)]
    assert [row["amount"] for row in world.transactions()] == [35.0]
    assert_identity(user["id"])


def test_the_broker_and_the_portfolio_are_not_doubled(world, user):
    corretora = world.account("BTG Corretora", type_="BROKERAGE")
    lines = [bank_tx(-12.3, "2026-10-20", "TAXA DE CUSTODIA"), bank_tx(-400, "2026-10-20", "COMPRA CDB BANCO X")]

    def connect(txs):
        fake = world.fake
        pluggy_item = fake.add_item("MeuPluggy")
        pluggy_account = fake.add_account(pluggy_item, "BANK", name="BTG Investimentos", number="9", balance=5000.0)
        fake.add_tx(pluggy_account, *txs)
        position = fake.add_position(pluggy_item, "PETR4", 170, value=38.5)
        # Duas ordens iguais no mesmo dia continuam duas.
        fake.add_operation(position, "BUY", 100, 38.5, "2026-10-20")
        fake.add_operation(position, "BUY", 100, 38.5, "2026-10-20")
        fake.add_operation(position, "SELL", 30, 39, "2026-10-21")
        waiting = fake.add_position(pluggy_item, "ZZZZ3", 10)
        fake.add_operation(waiting, "BUY", 10, 5, "2026-10-20")
        body = world.connect(pluggy_item)
        item = next(entry for entry in body["items"] if entry["id"] == body["item_id"])
        world.map(item["accounts"][0]["id"], account_id=corretora)
        world.sync(body["item_id"])
        return body["item_id"]

    def portfolio():
        return sorted((row["id"], row["quantity"]) for row in world.call("get", "/api/investments"))

    first = connect(lines)
    before = portfolio()
    cash = sorted((row["type"], row["amount"]) for row in world.transactions(corretora))
    assert (sorted(quantity for _id, quantity in before), len(cash)) == ([-30, 100, 100], 5)
    # Uma operacao que o dono apagou no Extrato continua apagada.
    sold = next(movement for movement, quantity in before if quantity == -30)
    world.call("delete", f"/api/investments/{sold}", expected=(200, 204))
    world.sync(first)
    world.call("delete", f"/api/open-finance/items/{first}", json={"confirm": "BTG Pactual"})
    connect(renewed(lines))
    assert portfolio() == [entry for entry in before if entry[0] != sold]
    assert len(world.transactions(corretora)) == 4
    operations = rows_of("open_finance_investment_operations", user["id"])
    assert sorted(row["state"] for row in operations) == ["DISMISSED", "HELD", "RECORDED", "RECORDED"]
    assert_identity(user["id"])


def test_the_same_purchase_before_the_new_window_is_another_one(world, user, monkeypatch, invoices_module):
    """A conexao nova so lista a partir da janela dela: o cafe de 01/10 nao esta
    nela, e o de 03/10 (mesmo valor e texto) e outro cafe, nao o de 01/10."""
    itau = Itau(world)
    itau.connect([bank_tx(-10, "2026-10-01", "CAFE"), bank_tx(-7, "2026-10-02", "PAO")])
    auto_on(world)
    itau.sync()
    itau.disconnect()
    freeze(monkeypatch, date(2026, 11, 2))
    itau.connect([bank_tx(-10, "2026-10-03", "CAFE"), bank_tx(-3, "2026-10-05", "SUCO")])
    assert sorted((row["amount"], row["date"]) for row in world.transactions()) == [
        (3.0, "2026-10-05"), (7.0, "2026-10-02"), (10.0, "2026-10-01"), (10.0, "2026-10-03")]
    assert_identity(user["id"])


def test_a_movement_the_bank_moved_a_day_is_still_the_same(world, user):
    itau = Itau(world)
    itau.connect([bank_tx(-10, "2026-10-20", "CAFE"), bank_tx(-7, "2026-10-02", "PAO", tx_id="pao")])
    auto_on(world)
    itau.sync()
    itau.disconnect()
    itau.connect([bank_tx(-10, "2026-10-21", "CAFE"), bank_tx(-7, "2026-10-02", "PAO")])
    assert sorted(row["amount"] for row in world.transactions()) == [7.0, 10.0]


def test_an_invoice_payment_the_owner_undid_stays_undone(world, user):
    itau = Itau(world)
    bank = [bank_tx(-300, "2026-10-10", "PAGAMENTO FATURA", category_id=PAYMENT), bank_tx(-1, "2026-10-11", "PAO")]
    itau.connect(bank)
    auto_on(world)
    itau.sync()
    [payment] = [row for row in world.transactions() if row["amount"] == 300]
    world.call("delete", f"/api/cc-expenses/payments/{payment['id']}")
    itau.sync()
    assert [row["amount"] for row in world.transactions()] == [1.0]
    itau.disconnect()
    itau.connect(renewed(bank))
    assert [row["amount"] for row in world.transactions()] == [1.0]
    assert_identity(user["id"])


@pytest.mark.parametrize("where", ["bank", "card"])
def test_two_equal_purchases_on_the_same_day_stay_two(world, user, where):
    itau = Itau(world)

    def coffee():
        return bank_tx(-10, "2026-10-20", "CAFE") if where == "bank" else card_tx(10, "2026-10-20", "CAFE", docs_sign=True)

    two = [coffee(), coffee()]
    itau.connect(**{where: two})
    auto_on(world)
    itau.sync()
    before = itau.snapshot()
    assert len(before[0]) + len(before[1]) == 2
    itau.disconnect()
    # Uma terceira igual, feita depois da ultima leitura da conexao antiga.
    itau.connect(**{where: [*renewed(two), coffee()]})
    after = itau.snapshot()
    assert len(after[0]) + len(after[1]) == 3
    assert set(before[0] + before[1]) <= set(after[0] + after[1])


@pytest.mark.parametrize("how", ["same_pull", "later", "reconnected"])
def test_an_entry_the_owner_deleted_does_not_come_back_with_another_id(world, user, how):
    itau = Itau(world)
    kept, gone = bank_tx(-1, "2026-10-21", "PAO"), bank_tx(-45.9, "2026-10-20", "PADARIA")
    itau.connect([kept, gone])
    auto_on(world)
    itau.sync()
    [entry] = [row for row in world.transactions() if row["amount"] == 45.9]
    world.call("delete", f"/api/transactions/{entry['id']}")
    itau.sync()
    if how == "reconnected":
        itau.disconnect()
        itau.connect(renewed([kept, gone]))
    else:
        world.fake.drop_tx(itau.bank_pluggy, gone["id"])
        if how == "later":
            itau.sync()
        world.fake.add_tx(itau.bank_pluggy, *renewed([gone]))
        itau.sync()
    assert [row["amount"] for row in world.transactions()] == [1.0]
    assert world.pending() == []


@pytest.mark.parametrize("how", ["other_id", "gone_then_other_id", "renewed", "gone_then_renewed"])
def test_an_expense_the_owner_called_a_transfer_stays_one(world, user, how):
    """O dono disse que a saida "Servicos" foi para outra conta dele: de volta com
    outra id, ou por uma conexao nova, ela nao vira tambem uma despesa."""
    itau = Itau(world)
    itau.connect([bank_tx(-5, "2026-10-22", "CAFE")])
    auto_on(world)
    service = bank_tx(-50, "2026-10-20", "PAGAMENTO", category_id="16000000", tx_id="servico")
    world.fake.add_tx(itau.bank_pluggy, service)
    itau.sync()
    [row] = [row for row in world.transactions() if row["amount"] == 50]
    world.call("patch", f"/api/transactions/{row['id']}", json={
        "type": "TRANSFER", "account_id": itau.account, "transfer_account_id": world.account("Vale"),
    })
    everything = list(world.fake.transactions[itau.bank_pluggy])
    if how != "renewed":
        world.fake.drop_tx(itau.bank_pluggy, "servico")
    if how.startswith("gone"):
        itau.sync()
    if how.endswith("renewed"):
        itau.disconnect()
        itau.connect(renewed(everything))
    else:
        world.fake.add_tx(itau.bank_pluggy, {**service, "id": "outra"})
        itau.sync()
    assert [(row["id"], row["type"]) for row in world.transactions() if row["amount"] == 50] == [(row["id"], "TRANSFER")]
    assert_identity(user["id"])


def test_a_purchase_another_equal_one_took_over_is_not_lost(world, user):
    """Num pull sem o primeiro cafe, o segundo (igual) passou por ele com outra id. O
    banco lista os dois de novo: sao dois, e o primeiro era ignorado para sempre."""
    itau = Itau(world)
    itau.connect([bank_tx(-5, "2026-10-22", "PAO")])
    auto_on(world)
    first = bank_tx(-10, "2026-10-20", "CAFE", tx_id="primeiro")
    world.fake.add_tx(itau.bank_pluggy, first)
    itau.sync()
    world.fake.drop_tx(itau.bank_pluggy, "primeiro")
    world.fake.add_tx(itau.bank_pluggy, bank_tx(-10, "2026-10-21", "CAFE", tx_id="segundo"))
    itau.sync()
    world.fake.add_tx(itau.bank_pluggy, first)
    itau.sync()
    assert sorted(row["amount"] for row in world.transactions()) == [5.0, 10.0, 10.0]
    assert_identity(user["id"])


@pytest.mark.parametrize("pending", [False, True])
def test_an_id_the_bank_takes_back_is_the_same_movement(world, user, pending):
    itau = Itau(world)
    itau.connect([bank_tx(-5, "2026-10-22", "PAO")])
    auto_on(world)
    first = bank_tx(-10, "2026-10-20", "CAFE", tx_id="primeiro", status="PENDING" if pending else "POSTED")
    world.fake.add_tx(itau.bank_pluggy, first)
    itau.sync()
    [row] = [row for row in world.transactions() if row["amount"] == 10]
    world.fake.drop_tx(itau.bank_pluggy, "primeiro")
    world.fake.add_tx(itau.bank_pluggy, bank_tx(-10, "2026-10-20", "CAFE", tx_id="segundo"))
    itau.sync()
    if not pending:
        world.fake.drop_tx(itau.bank_pluggy, "segundo")
    world.fake.add_tx(itau.bank_pluggy, first)
    itau.sync()
    assert [row["id"] for row in world.transactions() if row["amount"] == 10] == [row["id"]]
    assert_identity(user["id"])


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="so o Unix troca o fuso do processo")
def test_the_window_of_a_connection_made_at_night_counts_from_the_local_day(world, user, monkeypatch, invoices_module):
    """Conectada as 22 h (ja amanha em UTC): o primeiro dia da janela ficava fora dela, e
    o cafe que o banco passou para o dia seguinte entrava de novo."""
    itau = Itau(world)
    itau.connect([bank_tx(-10, "2026-10-01", "CAFE"), bank_tx(-7, "2026-10-01", "PAO")])
    auto_on(world)
    itau.sync()
    itau.disconnect()
    freeze(monkeypatch, date(2026, 10, 31))
    monkeypatch.setenv("TZ", "America/Sao_Paulo")
    time.tzset()
    try:
        itau.connect([])
        with importlib.import_module("db").get_db() as conn:
            conn.execute("UPDATE open_finance_accounts SET created_at = '2026-11-01T01:00:00.000Z' WHERE of_item_id = ?",
                         (itau.item_id,))
        world.fake.add_tx(itau.bank_pluggy, bank_tx(-10, "2026-10-02", "CAFE"))
        itau.sync()
    finally:
        monkeypatch.undo()
        time.tzset()
    assert sorted(row["amount"] for row in world.transactions()) == [7.0, 10.0]


def test_the_search_among_old_connections_reads_only_their_days(world, user):
    """Ela lia todas as transacoes do dono a cada linha nova: com 20 mil, a primeira
    leitura de um banco levava 18 s segurando o banco de dados."""
    itau = Itau(world)
    itau.connect([bank_tx(-10, "2026-10-20", "CAFE", tx_id="cafe")])
    inbox = importlib.import_module("services.open_finance_inbox")
    with importlib.import_module("db").get_db() as conn:
        row = dict(conn.execute("SELECT * FROM open_finance_transactions WHERE user_id = ?", (user["id"],)).fetchone())
        account = inbox.fetch_account(conn, user["id"], row["of_account_id"])
        asked = []
        conn.set_trace_callback(asked.append)
        assert inbox._retired_twin(conn, user["id"], row, account) is None
        conn.set_trace_callback(None)
        [query] = asked
        plan = [step["detail"] for step in conn.execute(f"EXPLAIN QUERY PLAN {query}").fetchall()]
    assert any("idx_open_finance_transactions_account" in step and "date>" in step for step in plan), plan
