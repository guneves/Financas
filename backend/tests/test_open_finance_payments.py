"""O pagamento de fatura que o banco traz (services/open_finance_invoices.py):
de qual cartao ele e, e o que acontece quando ele some do banco.

O que estes testes protegem:
- o credito na conta de um cartao explica UM pagamento, tambem entre um pull e
  outro: dois cartoes pagos com o mesmo valor em dias perto baixam cada um a sua.
"""

import pytest

from identity_check import assert_identity
from open_finance_world import World, bank_tx, card_tx, fake_pluggy, open_finance_module  # noqa: F401
from test_open_finance_auto import auto_on, of_tx, rows_of

PAYMENT = "05100000"


@pytest.fixture()
def world(client, auth, fake_pluggy):
    return World(client, auth, fake_pluggy)


def bill(amount, day, tx_id=None, **extra):
    return bank_tx(-amount, day, "PAGAMENTO FATURA", category_id=PAYMENT, tx_id=tx_id, **extra)


def received(amount, day):
    return card_tx(-amount, day, "PAGAMENTO RECEBIDO", category_id=PAYMENT, docs_sign=True)


class Bank:
    """Uma conexao com uma conta e dois cartoes, gravando sozinha."""

    def __init__(self, world, bank=(), first=(), second=()):
        self.world, fake = world, world.fake
        self.pluggy_item = fake.add_item("Itaú")
        self.bank = fake.add_account(self.pluggy_item, "BANK", number="1")
        self.first = fake.add_account(self.pluggy_item, "CREDIT", name="Visa", number="1111", balance=-1)
        self.second = fake.add_account(self.pluggy_item, "CREDIT", name="Master", number="2222", balance=-1)
        fake.transactions.update({self.bank: list(bank), self.first: list(first), self.second: list(second)})
        world.call("patch", "/api/open-finance/settings", json={"first_sync_days": 90})
        body = world.connect(self.pluggy_item)
        self.item_id = body["item_id"]
        self.account = world.account("Itaú")
        self.cards = {"1111": world.card("Visa"), "2222": world.card("Master")}
        for entry in body["items"][0]["accounts"]:
            target = {"card_id": self.cards[entry["number"]]} if entry["type"] == "CREDIT" else {"account_id": self.account}
            world.map(entry["id"], **target)
        auto_on(world)

    def sync(self):
        self.world.sync(self.item_id)

    def payments(self):
        return {row["date"]: row for row in self.world.transactions(self.account)
                if row["source_type"] == "CC_INVOICE_PAYMENT"}


class TestWhichCard:
    @pytest.mark.parametrize("together", [False, True])
    def test_two_cards_paid_with_the_same_amount(self, world, user, together):
        # O primeiro ainda tem outra fatura aberta; a do segundo nao fecha no centavo.
        bank = Bank(
            world, bank=[bill(100, "2026-10-08")],
            first=[card_tx(100, "2026-08-20", "LOJA A", docs_sign=True),
                   card_tx(70, "2026-09-20", "LOJA B", docs_sign=True), received(100, "2026-10-08")],
            second=[card_tx(101, "2026-09-20", "LOJA C", docs_sign=True)],
        )
        if not together:
            bank.sync()
        world.fake.add_tx(bank.second, received(100, "2026-10-10"))
        world.fake.add_tx(bank.bank, bill(100, "2026-10-10"))
        bank.sync()
        bank.sync()
        paid = {day: row["source_id"].split(":")[0] for day, row in bank.payments().items()}
        assert paid == {"2026-10-08": bank.cards["1111"], "2026-10-10": bank.cards["2222"]}
        assert_identity(user["id"])


def refund(amount, day):
    return card_tx(-amount, day, "ESTORNO LOJA", docs_sign=True)


def bought(amount, day):
    return card_tx(amount, day, "LOJA", docs_sign=True)


class TestInvoiceCredit:
    """O credito de um estorno abate as faturas seguintes, uma vez so
    (invoices.invoice_open_lines): o banco cobra o que falta, nao o total."""

    # Cartoes do World: fecha dia 3, vence dia 10.
    REFUND, COVERED, OWED = "2026-08-01", "2026-08-20", "2026-09-20"

    def _open(self, bank):
        rows = rows_of("cc_expenses", "card_id = ? AND status = 'OPEN'", (bank.cards["1111"],))
        return sorted(row["amount"] for row in rows)

    @pytest.mark.parametrize("claimed", [True, False])
    def test_the_payment_of_what_is_left_pays_that_invoice(self, world, user, claimed):
        first = [refund(50, self.REFUND), bought(30, self.COVERED), bought(40, self.OWED)]
        bank = Bank(world, bank=[bill(20, "2026-10-10")], first=first + ([received(20, "2026-10-10")] if claimed else []))
        bank.sync()
        [payment] = bank.payments().values()
        assert payment["source_id"].startswith(f"{bank.cards['1111']}:2026-10:") and payment["amount"] == 20
        assert self._open(bank) == []

    def test_a_covered_invoice_of_the_same_value_does_not_take_it(self, world, user):
        bank = Bank(world, bank=[bill(30, "2026-10-10")],
                    first=[refund(50, self.REFUND), bought(30, self.COVERED), bought(50, self.OWED)])
        bank.sync()
        [payment] = bank.payments().values()
        assert payment["source_id"].startswith(f"{bank.cards['1111']}:2026-10:")
        assert self._open(bank) == []

    def test_the_gross_total_still_pays_it(self, world, user):
        bank = Bank(world, bank=[bill(40, "2026-10-10")], first=[refund(20, self.COVERED), bought(40, self.OWED)])
        bank.sync()
        [payment] = bank.payments().values()
        assert payment["source_id"].startswith(f"{bank.cards['1111']}:2026-10:") and payment["amount"] == 40
        assert self._open(bank) == []

    def test_a_payment_of_the_covered_invoice_leaves_the_next_open(self, world, user):
        bank = Bank(world, bank=[bill(30, "2026-10-10")], first=[
            refund(50, self.REFUND), bought(30, self.COVERED), bought(60, self.OWED), received(30, "2026-10-10")])
        bank.sync()
        [payment] = bank.payments().values()
        assert payment["source_id"].startswith("pluggy:")
        assert 60 in self._open(bank)
