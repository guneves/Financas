"""O pagamento de fatura que o banco traz (services/open_finance_invoices.py):
de qual cartao ele e, e o que acontece quando ele some do banco.

O que estes testes protegem:
- o credito na conta de um cartao explica UM pagamento, tambem entre um pull e
  outro: dois cartoes pagos com o mesmo valor em dias perto baixam cada um a sua;
- o que falta pagar, com o credito de um estorno abatido, tambem acha a fatura;
- o pagamento gravado que some do banco fica no app e aparece em "so no app" na
  Conferencia, ate voltar ou o dono decidir; nunca por uma troca de id, uma leitura
  que falhou ou uma conexao refeita.
"""

import pluggy_client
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


    def _paid_card(self, bank):
        [payment] = bank.payments().values()
        return next(number for number, card in bank.cards.items() if payment["source_id"].startswith(f"{card}:"))

    def test_a_covered_invoice_of_the_first_card_does_not_take_it(self, world, user):
        """Dois cartoes no mesmo banco: a fatura do primeiro, ja coberta por um credito,
        ficava com o pagamento da do segundo, que continuava aberta."""
        bank = Bank(world, bank=[bill(100, "2026-10-10")],
                    first=[refund(100, "2026-08-20"), bought(100, "2026-09-20")], second=[bought(100, "2026-09-20")])
        bank.sync()
        assert self._paid_card(bank) == "2222"
        assert_identity(user["id"])

    def test_the_whole_invoice_comes_before_what_is_left_of_another(self, world, user):
        bank = Bank(world, bank=[bill(100, "2026-10-10")],
                    first=[refund(50, "2026-08-20"), bought(150, "2026-09-20")], second=[bought(100, "2026-09-20")])
        bank.sync()
        assert self._paid_card(bank) == "2222"

    def test_the_card_that_received_it_wins_over_an_equal_invoice(self, world, user):
        """O credito no cartao prova qual foi pago: o mesmo valor na fatura do outro nao o toma."""
        bank = Bank(world, bank=[bill(100, "2026-10-10")], first=[bought(100, "2026-09-20")],
                    second=[bought(101, "2026-09-20"), received(100, "2026-10-10")])
        bank.sync()
        assert self._paid_card(bank) == "2222"
        assert rows_of("cc_expenses", "card_id = ?", (bank.cards["1111"],))[0]["status"] == "OPEN"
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


class TestPaymentGoneFromTheBank:
    """Dono, 2026-12-29: o pagamento que some do banco fica, com um aviso discreto."""

    def _paid(self, world):
        bank = Bank(world, bank=[bill(100, "2026-10-10", tx_id="pago"), bank_tx(-5, "2026-10-12", "CAFE")],
                    first=[bought(100, "2026-09-20")])
        bank.sync()
        [payment] = bank.payments().values()
        return bank, payment

    def _bank_moves_on(self, bank, times=2):
        for _ in range(times):
            bank.world.fake.items[bank.pluggy_item]["lastUpdatedAt"] = "2099-01-01T00:00:00.000Z"
            bank.sync()

    def _gone(self, bank, times=2):
        bank.world.fake.drop_tx(bank.bank, "pago")
        self._bank_moves_on(bank, times)

    def _check(self, bank, item=0):
        [entry] = [entry for entry in bank.world.overview()["items"][item]["accounts"] if entry["type"] == "BANK"]
        return entry["check"]

    def _warned(self, bank):
        check = self._check(bank)
        assert check["conflicts"] == []
        return [(row["id"], row["reason"]) for row in check["app_only"]]

    def _same(self, bank, payment):
        [now] = bank.payments().values()
        assert {key: now[key] for key in ("id", "amount", "date", "category")} == {
            key: payment[key] for key in ("id", "amount", "date", "category")}
        assert rows_of("cc_expenses", "card_id = ?", (bank.cards["1111"],))[0]["paid_by"] == payment["id"]

    def test_it_is_shown_and_nothing_changes(self, world, user):
        bank, payment = self._paid(world)
        self._bank_moves_on(bank)
        assert self._warned(bank) == []
        self._gone(bank)
        assert self._warned(bank) == [(payment["id"], "not_in_bank")]
        self._bank_moves_on(bank, 5)
        assert self._warned(bank) == [(payment["id"], "not_in_bank")]
        self._same(bank, payment)
        assert_identity(user["id"])

    def test_one_reading_without_it_says_nothing(self, world):
        bank, payment = self._paid(world)
        self._gone(bank, times=1)
        assert self._warned(bank) == []

    @pytest.mark.parametrize("tx_id", ["pago", "outra-id"])
    def test_it_leaves_when_the_payment_returns(self, world, user, tx_id):
        bank, payment = self._paid(world)
        self._gone(bank)
        world.fake.add_tx(bank.bank, bill(100, "2026-10-10", tx_id=tx_id))
        self._bank_moves_on(bank, 1)
        assert self._warned(bank) == []
        self._same(bank, payment)
        assert of_tx(user["id"], tx_id)["target_id"] == payment["id"]
        assert_identity(user["id"])

    def test_it_returns_days_later_with_another_id(self, world, user):
        """Fora da janela da sucessao: o mesmo pagamento, nunca um segundo."""
        bank, payment = self._paid(world)
        self._gone(bank)
        world.fake.add_tx(bank.bank, bill(100, "2026-10-15", tx_id="depois"))
        self._bank_moves_on(bank, 2)
        assert self._warned(bank) == []
        [now] = bank.payments().values()
        assert (now["id"], now["amount"], now["date"]) == (payment["id"], 100, "2026-10-15")
        assert now["source_id"].endswith(":depois")
        assert_identity(user["id"])

    def test_a_new_id_in_the_same_reading_is_no_warning(self, world):
        bank, payment = self._paid(world)
        world.fake.drop_tx(bank.bank, "pago")
        world.fake.add_tx(bank.bank, bill(100, "2026-10-11", tx_id="liquidada"))
        self._bank_moves_on(bank, 3)
        assert self._warned(bank) == []
        assert [row["id"] for row in bank.payments().values()] == [payment["id"]]

    def test_a_failed_or_empty_reading_is_no_warning(self, world):
        bank, payment = self._paid(world)
        rows = list(world.fake.transactions[bank.bank])
        world.fake.fail_with = pluggy_client.PluggyError("fora do ar", status=500)
        for _ in range(3):
            world.client.post(f"/api/open-finance/items/{bank.item_id}/sync", json={}, headers=world.auth)
        world.fake.fail_with = None
        assert self._warned(bank) == []
        world.fake.transactions[bank.bank] = []
        self._bank_moves_on(bank, 3)
        assert self._warned(bank) == []
        world.fake.transactions[bank.bank] = rows
        self._bank_moves_on(bank, 1)
        assert self._warned(bank) == []
        self._same(bank, payment)

    @pytest.mark.parametrize("gone_first", [False, True])
    def test_a_renewed_connection_is_no_warning(self, world, user, gone_first):
        bank, payment = self._paid(world)
        if gone_first:
            self._gone(bank)
        world.call("delete", f"/api/open-finance/items/{bank.item_id}", json={"confirm": "Itaú"})
        fake = world.fake
        bank.pluggy_item = fake.add_item("Itaú")
        bank.bank = fake.add_account(bank.pluggy_item, "BANK", number="1")
        fake.add_tx(bank.bank, bill(100, "2026-10-10", tx_id="nova"), bank_tx(-5, "2026-10-12", "CAFE"))
        body = world.connect(bank.pluggy_item)
        bank.item_id = body["item_id"]
        [entry] = next(item for item in body["items"] if item["id"] == bank.item_id)["accounts"]
        world.map(entry["id"], account_id=bank.account)
        self._bank_moves_on(bank, 3)
        assert len(world.overview()["items"]) == 1
        assert self._warned(bank) == []
        self._same(bank, payment)
        assert_identity(user["id"])

    def test_the_owner_keeps_it(self, world):
        bank, payment = self._paid(world)
        self._gone(bank)
        world.call("post", "/api/open-finance/check/confirm", json={"table": "transactions", "id": payment["id"]})
        self._bank_moves_on(bank)
        assert self._warned(bank) == []
        assert [row["id"] for row in self._check(bank)["confirmed"]] == [payment["id"]]
        self._same(bank, payment)

    def test_the_owner_undoes_it(self, world, user):
        bank, payment = self._paid(world)
        self._gone(bank)
        world.call("delete", f"/api/cc-expenses/payments/{payment['id']}")
        self._bank_moves_on(bank)
        assert self._warned(bank) == [] and bank.payments() == {}
        assert rows_of("cc_expenses", "card_id = ?", (bank.cards["1111"],))[0]["status"] == "OPEN"
        assert_identity(user["id"])

    @pytest.mark.parametrize("tx_id", ["pago", "outra-id"])
    def test_undone_and_then_back_at_the_bank_is_a_payment_again(self, world, user, tx_id):
        bank, payment = self._paid(world)
        self._gone(bank)
        world.call("delete", f"/api/cc-expenses/payments/{payment['id']}")
        world.fake.add_tx(bank.bank, bill(100, "2026-10-10", tx_id=tx_id))
        self._bank_moves_on(bank, 2)
        [again] = bank.payments().values()
        assert again["amount"] == 100
        assert rows_of("cc_expenses", "card_id = ?", (bank.cards["1111"],))[0]["paid_by"] == again["id"]
        assert self._warned(bank) == []
        assert_identity(user["id"])

    def test_undone_while_the_bank_listed_it_stays_undone(self, world, user):
        """O dono desfez com o pagamento no banco: sumir e voltar depois nao muda a decisao."""
        bank, payment = self._paid(world)
        world.call("delete", f"/api/cc-expenses/payments/{payment['id']}")
        bank.sync()
        self._gone(bank, times=3)
        world.fake.add_tx(bank.bank, bill(100, "2026-10-10", tx_id="pago"))
        self._bank_moves_on(bank, 2)
        assert bank.payments() == {} and self._warned(bank) == []

    def test_another_payment_of_that_day_does_not_take_its_entry(self, world, user):
        """O de R$ 500, do outro cartao, ficava com o lancamento de R$ 100 que sumiu."""
        bank = Bank(world, bank=[bill(100, "2026-10-10", tx_id="pago"), bank_tx(-5, "2026-10-12", "CAFE")],
                    first=[bought(100, "2026-09-20"), received(100, "2026-10-10")], second=[bought(500, "2026-09-20")])
        bank.sync()
        self._gone(bank, times=3)
        world.fake.add_tx(bank.second, received(500, "2026-10-10"))
        world.fake.add_tx(bank.bank, bill(500, "2026-10-10", tx_id="outro"))
        self._bank_moves_on(bank, 2)
        paid = [(row["amount"], row["source_id"].split(":")[0]) for row in world.transactions(bank.account)
                if row["source_type"] == "CC_INVOICE_PAYMENT"]
        assert sorted(paid) == [(100, bank.cards["1111"]), (500, bank.cards["2222"])]
        assert_identity(user["id"])

    def test_back_after_an_equal_one_took_its_entry_both_count(self, world, user):
        """O banco lista os dois: sao dois pagamentos, e o que voltou nao e engolido."""
        bank = Bank(world, bank=[bill(100, "2026-10-10", tx_id="pago"), bank_tx(-5, "2026-10-12", "CAFE")],
                    first=[bought(100, "2026-09-20"), received(100, "2026-10-10")], second=[bought(100, "2026-09-20")])
        bank.sync()
        self._gone(bank, times=3)
        world.fake.add_tx(bank.second, received(100, "2026-10-12"))
        world.fake.add_tx(bank.bank, bill(100, "2026-10-12", tx_id="outro"))
        self._bank_moves_on(bank, 2)
        world.fake.add_tx(bank.bank, bill(100, "2026-10-10", tx_id="pago"))
        self._bank_moves_on(bank, 2)
        assert sorted(bank.payments()) == ["2026-10-10", "2026-10-12"]
        for card in bank.cards.values():
            assert rows_of("cc_expenses", "card_id = ?", (card,))[0]["status"] == "PAID"
        assert_identity(user["id"])

    def test_the_balance_proof_never_deletes_it(self, world):
        """O banco confirma a diferenca (o saldo sem o pagamento): quem decide e o dono."""
        bank, payment = self._paid(world)
        self._gone(bank)
        [account] = [row for row in world.call("get", "/api/accounts") if row["id"] == bank.account]
        [raw] = [row for row in world.fake.accounts[bank.pluggy_item] if row["id"] == bank.bank]
        raw["balance"] = account["balance"] + 100
        self._bank_moves_on(bank, 3)
        self._same(bank, payment)

    def test_a_payment_that_was_never_recorded_leaves(self, world):
        """Sumiu antes de o dono ligar o gravar sozinho: ligar depois nao o grava."""
        bank, _payment = self._paid(world)
        world.call("patch", "/api/open-finance/settings", json={"auto_record": False})
        world.fake.add_tx(bank.bank, bill(40, "2026-10-20", tx_id="fantasma"))
        bank.sync()
        world.fake.drop_tx(bank.bank, "fantasma")
        self._bank_moves_on(bank)
        auto_on(world)
        bank.sync()
        assert [row["amount"] for row in bank.payments().values()] == [100]
