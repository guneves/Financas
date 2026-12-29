"""GET /api/cc-invoices: as faturas em aberto por cartao, somadas no servidor.

Carrega os casos de `attentionRules.test.js` sobre a proxima fatura, a vencida
e a mais proxima (nextInvoices, nearestOpenInvoice), e o agrupamento que a tela
Cartoes fazia (`openInvoicesByCard`): total com sinal (estorno abate), Pagar so
em fatura fechada e sem credito, as futuras dobradas e uma entrada por linha.

Cartao padrao: fecha dia 3, vence dia 10 — uma compra em 10/10 cai na fatura
11/2026, que fecha em 03/11 e vence em 10/11.
"""

import importlib
from datetime import date

import pytest

from finance_world import World, freeze


@pytest.fixture()
def world(client, user):
    return World(client, user)


@pytest.fixture()
def clock(app_module, monkeypatch):
    return freeze(monkeypatch, date(2026, 10, 20))


def invoice(data, card, year, month):
    entry = next(item for item in data["cards"] if item["card_id"] == card["id"])
    return next(item for item in entry["invoices"] if (item["invoice_year"], item["invoice_month"]) == (year, month))


def flagged(data, flag):
    return [
        (card["card_name"], item["invoice_year"], item["invoice_month"], item["total"])
        for card in data["cards"] for item in card["invoices"] if item[flag]
    ]


def test_refund_subtracts_purchase_adds(world, clock):
    card = world.card()
    world.purchase(card, 120.50, "2026-10-10")
    world.refund(card, 40, "2026-10-12")
    other = world.card("Outro")
    world.refund(other, 40, "2026-09-12")
    clock.set("2026-10-05")

    data = world.invoices()
    assert invoice(data, card, 2026, 11)["total"] == 80.50
    credit = invoice(data, other, 2026, 10)
    assert credit["total"] == -40
    assert credit["closed"] is True and credit["payable"] is False
    assert data["open_total"] == 40.50


def test_credit_invoice_is_past_due_not_payable(world, clock):
    card = world.card()
    world.refund(card, 50, "2026-09-12")
    clock.set("2026-10-15")

    data = world.invoices()
    item = invoice(data, card, 2026, 10)
    assert item["past_due"] is True
    assert item["payable"] is False
    # A vencida que conta para "a mais proxima" e so a que cobra algo.
    assert item["nearest"] is False
    assert data["nearest"] is None


def test_two_identical_rides_are_two_purchases(world, clock):
    card = world.card()
    world.purchase(card, 10, "2026-10-10", "Uber")
    world.purchase(card, 10, "2026-10-10", "Uber")

    item = invoice(world.invoices(), card, 2026, 11)
    assert item["total"] == 20
    assert item["item_count"] == 2
    assert len(item["purchases"]) == 2
    assert len({purchase["client_id"] for purchase in item["purchases"]}) == 2


def test_installments_share_the_purchase(world, clock):
    card = world.card()
    world.purchase(card, 100, "2026-10-10", "Geladeira", installments=3)

    data = world.invoices()
    amounts = [invoice(data, card, 2026, month)["purchases"][0] for month in (11, 12)]
    amounts.append(invoice(data, card, 2027, 1)["purchases"][0])
    assert [item["amount"] for item in amounts] == [33.34, 33.33, 33.33]
    assert {item["installments_open"] for item in amounts} == {3}
    assert {item["installments_paid"] for item in amounts} == {0}
    assert [item["installment_info"] for item in amounts] == ["1/3", "2/3", "3/3"]
    assert amounts[1]["installment_current"] == 2 and amounts[1]["installment_total"] == 3


def test_installment_counts(world, clock):
    bank = world.account("Banco", initial=1000)
    card = world.card()
    world.purchase(card, 300, "2026-10-10", "TV", installments=3)
    clock.set("2026-11-05")
    world.pay(card, 11, 2026, bank)

    entry = invoice(world.invoices(), card, 2026, 12)["purchases"][0]
    assert entry["installments_open"] == 2
    assert entry["installments_paid"] == 1


def test_next_closes_before_due_is_this_months(world, clock):
    card = world.card()
    world.purchase(card, 1000, "2026-10-10")
    world.purchase(card, 200, "2026-10-11")
    world.purchase(card, 50, "2026-11-04")
    clock.set("2026-11-05")

    data = world.invoices()
    november = invoice(data, card, 2026, 11)
    assert november["next"] is True
    assert november["total"] == 1200
    assert november["closed"] is True and november["payable"] is True
    assert november["item_count"] == 2
    assert november["closing_date"] == "2026-11-03" and november["due_date"] == "2026-11-10"
    assert invoice(data, card, 2026, 12)["next"] is False


def test_due_day_is_not_past_due(world, clock):
    card = world.card()
    world.purchase(card, 100, "2026-10-10")
    world.purchase(card, 40, "2026-11-04")

    clock.set("2026-11-10")
    data = world.invoices()
    assert invoice(data, card, 2026, 11)["next"] is True
    assert invoice(data, card, 2026, 11)["past_due"] is False

    clock.set("2026-11-11")
    data = world.invoices()
    november = invoice(data, card, 2026, 11)
    assert invoice(data, card, 2026, 12)["next"] is True
    assert november["past_due"] is True and november["nearest"] is True
    assert data["nearest"] == {"card_id": card["id"], "invoice_month": 11, "invoice_year": 2026}


def test_next_closes_after_due_is_next_months(world, clock):
    card = world.card("Tarde", due_day=5, closing_day=25)
    world.purchase(card, 300, "2026-11-10")
    clock.set("2026-11-26")

    december = invoice(world.invoices(), card, 2026, 12)
    assert december["next"] is True
    assert december["total"] == 300
    assert december["closed"] is True
    assert december["closing_date"] == "2026-11-25"


def test_one_next_per_card_by_due_date_paid_ignored(world, clock):
    bank = world.account("Banco", initial=5000)
    nubank = world.card("Nubank")
    late = world.card("Tarde", due_day=5, closing_day=25)
    world.purchase(nubank, 100, "2026-10-10")
    clock.set("2026-11-05")
    world.pay(nubank, 11, 2026, bank)
    world.purchase(nubank, 80, "2026-11-05")
    world.purchase(late, 300, "2026-11-10")
    clock.set("2026-11-12")

    assert flagged(world.invoices(), "next") == [("Nubank", 2026, 12, 80), ("Tarde", 2026, 12, 300)]
    home = world.home()
    assert [(item["card_name"], item["invoice_month"], item["total"]) for item in home["next_invoices"]] == [
        ("Tarde", 12, 300), ("Nubank", 12, 80),
    ]


def test_nearest_overdue_first_else_first_next(world, clock):
    assert world.invoices() == {"today": "2026-10-20", "nearest": None, "open_total": 0, "cards": [], "debit_cards": []}

    card = world.card()
    late = world.card("Tarde", due_day=5, closing_day=25)
    world.purchase(card, 100, "2026-10-10")
    world.purchase(late, 70, "2026-11-10")
    clock.set("2026-11-05")
    assert world.invoices()["nearest"] == {"card_id": card["id"], "invoice_month": 11, "invoice_year": 2026}

    clock.set("2026-11-20")
    data = world.invoices()
    assert data["nearest"] == {"card_id": card["id"], "invoice_month": 11, "invoice_year": 2026}
    assert flagged(data, "nearest") == [("Nubank", 2026, 11, 100)]


def test_future_is_after_first_not_closed(world, clock):
    card = world.card()
    world.purchase(card, 90, "2026-09-10")
    world.purchase(card, 300, "2026-10-10", installments=3)
    clock.set("2026-11-05")

    data = world.invoices()
    flags = [(item["key"], item["closed"], item["future"]) for item in data["cards"][0]["invoices"]]
    assert flags == [
        ("2026-10", True, False),
        ("2026-11", True, False),
        ("2026-12", False, False),
        ("2027-01", False, True),
    ]


def test_sorted_by_card_name_then_month_then_purchase_date(world, clock):
    """As compras de uma fatura vao pela data da compra, a mais nova primeiro
    (dono, 2026-10-28), nunca pela descricao nem pela ordem em que entraram."""
    zeta = world.card("Zeta")
    alamo = world.card("álamo")
    beta = world.card("Beta")
    for card in (zeta, alamo, beta):
        world.purchase(card, 10, "2026-11-04", "uber")
        world.purchase(card, 10, "2026-11-06", "Água")
        world.purchase(card, 10, "2026-11-05", "Bar")
        world.purchase(card, 10, "2026-10-10", "Antes")

    data = world.invoices()
    assert [card["card_name"] for card in data["cards"]] == ["álamo", "Beta", "Zeta"]
    first = data["cards"][0]
    assert [item["key"] for item in first["invoices"]] == ["2026-11", "2026-12"]
    assert [item["description"] for item in first["invoices"][1]["purchases"]] == ["Água", "Bar", "uber"]
    assert [item["purchase_date"] for item in first["invoices"][1]["purchases"]] == [
        "2026-11-06", "2026-11-05", "2026-11-04",
    ]
    assert first["total"] == 40 and data["open_total"] == 120


def test_card_fields_and_only_open_rows(world, clock):
    bank = world.account("Banco", initial=1000)
    clock.set("2026-09-01")  # o debito automatico vale das faturas que vencem dai em diante
    card = world.card(autopay_account_id=bank["id"])
    world.purchase(card, 100, "2026-09-10")
    world.purchase(card, 25, "2026-10-10")
    clock.set("2026-10-11")  # o debito automatico paga a de outubro na leitura

    data = world.invoices()
    entry = data["cards"][0]
    assert {key: entry[key] for key in ("card_name", "due_day", "closing_day", "autopay_account_id", "credit_enabled")} == {
        "card_name": "Nubank", "due_day": 10, "closing_day": 3,
        "autopay_account_id": bank["id"], "credit_enabled": True,
    }
    assert [item["key"] for item in entry["invoices"]] == ["2026-11"]
    assert entry["total"] == 25


def test_the_credit_of_an_earlier_invoice_lowers_what_the_next_one_pays(world, clock):
    # Fatura 10 em credito (50 - 150 = -100): o pagamento da 11 a leva junto
    # (`invoice_open_lines()`), entao o Pagar diz o que sai da conta: 200, nao 300.
    bank = world.account("Banco", initial=1000)
    card = world.card()
    world.purchase(card, 50, "2026-09-10")
    world.refund(card, 150, "2026-09-12")
    world.purchase(card, 300, "2026-10-10")
    clock.set("2026-11-05")

    item = invoice(world.invoices(), card, 2026, 11)
    assert (item["total"], item["payment_total"], item["payable"]) == (300, 200, True)
    home = next(entry for entry in world.home()["next_invoices"] if entry["card_id"] == card["id"])
    assert (home["total"], home["payment_total"]) == (300, 200)
    payable = next(entry for entry in world.attention() if entry["kind"] == "INVOICE_PAYABLE")
    assert payable["total"] == 200

    assert world.pay(card, 11, 2026, bank)["transaction"]["amount"] == item["payment_total"]


def test_a_next_invoice_still_in_credit_after_the_earlier_one_is_not_payable(world, clock):
    world.account("Banco", initial=1000)
    card = world.card()
    world.refund(card, 500, "2026-09-12")
    world.purchase(card, 300, "2026-10-10")
    clock.set("2026-11-05")

    item = invoice(world.invoices(), card, 2026, 11)
    assert (item["total"], item["payment_total"], item["payable"]) == (300, -200, False)
    response = world.call("post", "/api/cc-expenses/pay-invoice", expected=409, json={
        "card_id": card["id"], "invoice_month": 11, "invoice_year": 2026,
    })
    assert "credito" in response.get_json()["error"]


def credit_chain(world, account_id=None):
    """Faturas 10 em -50, 11 em +30 e 12 em +40: o cartao deve 20, na 12."""
    card = world.card(**({"autopay_account_id": account_id} if account_id else {}))
    world.refund(card, 50, "2026-09-12")
    world.purchase(card, 30, "2026-10-10")
    world.purchase(card, 40, "2026-11-10")
    return card


def test_a_credit_is_used_once_from_the_oldest_invoice_on(world, clock):
    """Como no banco: -50 abate a de 30 (sobram -20) e depois a de 40 (paga 20).
    O credito inteiro ia para cada fatura e nenhuma das duas podia ser paga."""
    bank = world.account("Banco", initial=1000)
    card = credit_chain(world)
    clock.set("2026-12-05")

    data = world.invoices()
    assert [(item["payment_total"], item["payable"]) for item in data["cards"][0]["invoices"]] == [
        (-50, False), (-20, False), (20, True),
    ]
    assert data["open_total"] == 20
    # A de 30 venceu em 10/11, coberta pelo credito: nao esta em atraso nem cobra nada.
    assert invoice(data, card, 2026, 11)["past_due"] is False
    assert data["nearest"] == {"card_id": card["id"], "invoice_month": 12, "invoice_year": 2026}
    assert [(item["kind"], item["total"]) for item in world.attention()] == [("INVOICE_PAYABLE", 20)]

    payment = world.pay(card, 12, 2026, bank)["transaction"]
    assert payment["amount"] == 20
    assert world.invoices()["cards"] == []

    # Desfazer reabre as tres, com as mesmas contas.
    world.call("delete", f"/api/cc-expenses/payments/{payment['id']}")
    assert [item["payment_total"] for item in world.invoices()["cards"][0]["invoices"]] == [-50, -20, 20]


def test_the_autopay_debits_what_is_left_after_the_credit(world, clock):
    bank = world.account("Banco", initial=1000)
    clock.set("2026-09-01")
    credit_chain(world, bank["id"])
    clock.set("2026-12-10")

    assert world.invoices()["cards"] == []
    payments = [row for row in world.get("/api/transactions") if row["source_type"] == "CC_AUTOPAY"]
    assert [(row["amount"], row["date"]) for row in payments] == [(20, "2026-12-10")]


def test_the_credit_belongs_to_the_older_invoice_even_when_the_newer_is_paid_first(world, clock):
    bank = world.account("Banco", initial=1000)
    card = world.card()
    world.refund(card, 50, "2026-09-12")
    world.purchase(card, 80, "2026-10-10")
    world.purchase(card, 40, "2026-11-10")
    clock.set("2026-12-05")

    totals = [item["payment_total"] for item in world.invoices()["cards"][0]["invoices"]]
    assert totals == [-50, 30, 40]
    # A vencida diz o que falta pagar dela, ja com o credito.
    [overdue] = [item for item in world.attention() if item["kind"] == "INVOICE_OVERDUE"]
    assert (overdue["total"], overdue["invoices"][0]["total"]) == (30, 30)

    assert world.pay(card, 12, 2026, bank)["transaction"]["amount"] == 40
    assert world.pay(card, 11, 2026, bank)["transaction"]["amount"] == 30
    assert world.invoices()["cards"] == []


def test_invoices_the_credit_covers_to_the_cent_close_with_the_next_payment(world, clock):
    bank = world.account("Banco", initial=1000)
    card = world.card()
    world.refund(card, 30, "2026-09-12")
    world.purchase(card, 30, "2026-10-10")
    world.purchase(card, 40, "2026-11-10")
    clock.set("2026-12-05")

    assert [item["payment_total"] for item in world.invoices()["cards"][0]["invoices"]] == [-30, 0, 40]
    assert [item["kind"] for item in world.attention()] == ["INVOICE_PAYABLE"]
    assert world.pay(card, 12, 2026, bank)["transaction"]["amount"] == 40
    assert world.invoices()["cards"] == []


def test_the_debit_month_total_counts_every_purchase(world, clock):
    """A lista mostra as 200 mais novas; o total do mes soma todas."""
    bank = world.account("Banco", initial=100000)
    card = world.card("Flash", credit_enabled=False, debit_account_id=bank["id"])
    db = importlib.import_module("db")
    with db.get_db() as conn:
        conn.executemany(
            """
            INSERT INTO transactions (id, user_id, account_id, card_id, amount, date, category, type)
            VALUES (?, ?, ?, ?, 10.1, ?, 'Outros', 'EXPENSE')
            """,
            [(f"d-{card['id']}-{index}", world.user["id"], bank["id"], card["id"], f"2026-10-{index % 20 + 1:02d}")
             for index in range(205)]
            + [(f"d-{card['id']}-old", world.user["id"], bank["id"], card["id"], "2026-09-30")],
        )

    [debit] = world.invoices()["debit_cards"]
    assert len(debit["purchases"]) == 200
    assert debit["month_total"] == 2070.5


def test_user_isolation(client, world, other_user, clock):
    card = world.card()
    world.purchase(card, 100, "2026-10-10")
    other = World(client, other_user)
    assert other.invoices()["cards"] == []
    assert other.home()["next_invoices"] == []


def autopay_of(world):
    return {item["key"]: item["autopay"] for item in world.invoices()["cards"][0]["invoices"]}


def test_autopay_is_told_per_invoice(world, clock):
    """`autopay`: o debito automatico ainda vai pagar ESTA fatura. Desfeito o
    pagamento dela, nao vai mais (037), e a tela nao pode prometer o debito."""
    bank = world.account("Banco", initial=1000)
    clock.set("2026-09-01")
    card = world.card(autopay_account_id=bank["id"])
    world.purchase(card, 200, "2026-10-12", installments=2)   # 11 e 12/2026
    clock.set("2026-11-05")
    assert autopay_of(world) == {"2026-11": True, "2026-12": True}

    payment = world.pay(card, 11, 2026, bank)["transaction"]
    world.call("delete", f"/api/cc-expenses/payments/{payment['id']}")
    assert autopay_of(world) == {"2026-11": False, "2026-12": True}
    # E cumpre: no vencimento de dezembro so ela sai da conta.
    clock.set("2026-12-10")
    assert autopay_of(world) == {"2026-11": False}

    # Trocar a conta nao traz a desfeita de volta; sem debito, nenhuma tem.
    world.call("patch", f"/api/credit-cards/{card['id']}", json={"autopay_account_id": None})
    world.purchase(card, 10, "2026-12-12")
    assert set(autopay_of(world).values()) == {False}


def test_autopay_is_false_where_the_debit_never_runs(world, clock):
    """Vencida antes de ligar o debito, ou com o debito dela ja feito e uma linha
    que entrou depois: as duas ficam para o dono."""
    bank = world.account("Banco", initial=1000)
    card = world.card()
    world.purchase(card, 30, "2026-10-12")
    world.purchase(card, 40, "2026-11-12")
    clock.set("2026-11-20")
    world.call("patch", f"/api/credit-cards/{card['id']}", json={"autopay_account_id": bank["id"]})
    assert autopay_of(world) == {"2026-11": False, "2026-12": True}

    clock.set("2026-12-10")
    assert autopay_of(world) == {"2026-11": False}
    world.set_rows(
        "UPDATE cc_expenses SET status = 'OPEN', paid_by = NULL WHERE card_id = ? AND invoice_month = 12", (card["id"],)
    )
    assert autopay_of(world) == {"2026-11": False, "2026-12": False}
    assert len([row for row in world.get("/api/transactions") if row["source_type"] == "CC_AUTOPAY"]) == 1


def test_autopay_is_false_on_a_global_account(world, clock):
    """A conta do debito virou global (dolar) depois: ela nao paga fatura (047)."""
    wise = world.account("Wise")
    clock.set("2026-09-01")
    card = world.card(autopay_account_id=wise["id"])
    world.purchase(card, 100, "2026-10-12")
    assert autopay_of(world) == {"2026-11": True}
    world.call("patch", f"/api/accounts/{wise['id']}", json={"currency": "USD"})
    assert autopay_of(world) == {"2026-11": False}


def test_autopay_on_a_connected_card_follows_the_bank(world, clock):
    """Cartao conectado a Pluggy: o debito do app vale ate 5 dias depois do
    vencimento e nunca com o pagamento do banco ja no extrato."""
    bank = world.account("Banco", initial=10)
    clock.set("2026-09-01")
    card = world.card(autopay_account_id=bank["id"])
    world.purchase(card, 100, "2026-10-12")
    item = f"of-{card['id']}"
    world.set_rows(
        "INSERT INTO open_finance_items (id, user_id, pluggy_item_id) VALUES (?, ?, ?)", (item, world.user["id"], item),
    )
    world.set_rows(
        "INSERT INTO open_finance_accounts (id, user_id, of_item_id, pluggy_account_id, type, name, card_id)"
        " VALUES (?, ?, ?, ?, 'CREDIT', 'Cartao', ?)",
        (item, world.user["id"], item, item, card["id"]),
    )
    clock.set("2026-11-15")
    assert autopay_of(world) == {"2026-11": True}
    clock.set("2026-11-16")
    assert autopay_of(world) == {"2026-11": False}

    clock.set("2026-11-08")
    payment = world.insert_tx("EXPENSE", 99, "2026-11-08", bank, source_type="CC_INVOICE_PAYMENT")
    world.set_rows("UPDATE transactions SET source_id = 'pluggy:x' WHERE id = ?", (payment,))
    assert autopay_of(world) == {"2026-11": False}
