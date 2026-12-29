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
