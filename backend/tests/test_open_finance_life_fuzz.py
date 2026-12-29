"""Seis semanas de banco sorteadas, com o ruido que a Pluggy faz (2026-12-29).

Um Itau (conta e dois cartoes) e um BB, mais uma conta sem Open Finance (Flash).
Todo dia acontecem coisas (compras iguais no mesmo dia, salario com e sem
portabilidade, portabilidade cancelada, Pix para fora, transferencia entre as contas,
fatura paga, estorno) e a leitura vem com defeito: a pendente liquida com outra id ou
outro dia, uma transacao some de um ou mais pulls e volta, a conexao e refeita com
outras ids. No fim, com o banco listando tudo:

- o saldo de cada conta do app e o do banco;
- um lancamento por movimento, nem engolido nem em dobro;
- cada pagamento quitou a fatura do cartao certo;
- puxar de novo nao muda nada.

O sorteio e fixo por semente; OPEN_FINANCE_FUZZ_SEEDS roda mais fora da suite.
"""

import os
import random
from collections import Counter
from datetime import date, timedelta

import pytest

from finance_world import freeze
from identity_check import assert_identity
from open_finance_world import World, bank_tx, card_tx, fake_pluggy, open_finance_module  # noqa: F401
from test_open_finance_auto import auto_on, run_sql

SEEDS = range(int(os.environ.get("OPEN_FINANCE_FUZZ_FIRST", 0)),
                 int(os.environ.get("OPEN_FINANCE_FUZZ_FIRST", 0)) + int(os.environ.get("OPEN_FINANCE_FUZZ_SEEDS", 3)))
FIRST, LAST = date(2026, 9, 28), date(2026, 11, 12)
PAYMENT, PIX, SALARY = "05100000", "05070000", "01010000"


class Life:
    def __init__(self, world, monkeypatch, seed):
        self.world, self.fake, self.rng = world, world.fake, random.Random(seed)
        self.clock = freeze(monkeypatch, FIRST)
        self.n = 0
        self.real = {}  # (conta) -> as transacoes do banco, como elas sao
        self.hidden = {}  # id -> quantos pulls ainda sem ela
        self.settling = []  # pendentes: (conta, transacao)
        self.cycle = {"Visa": 0, "Master": 0}
        self.bills = {}  # id do pagamento -> cartao
        self.sent = 0  # o que o dono mandou para a Flash
        self.apps = {name: world.account(name) for name in ("Itaú", "Banco do Brasil", "Flash")}
        self.cards = {name: world.card(name) for name in ("Visa", "Master")}
        self.items = {}
        self.accounts = {}
        for bank in ("Itaú", "Banco do Brasil"):
            self.connect(bank)
        auto_on(world)

    # -- a conexao --------------------------------------------------------
    def connect(self, bank):
        fake = self.fake
        old = self.items.get(bank)
        names = [bank, "Visa", "Master"] if bank == "Itaú" else [bank]
        if old:
            self.world.call("delete", f"/api/open-finance/items/{old}", json={"confirm": bank})
        item = fake.add_item(bank)
        numbers = {bank: "1" if bank == "Itaú" else "9", "Visa": "1111", "Master": "2222"}
        for name in names:
            kind = "BANK" if name == bank else "CREDIT"
            rows = self.real.get(name, [])
            for row in rows:
                was = row["id"]
                row["id"] = f"{was}r"
                self.hidden.pop(was, None)
                if was in self.bills:
                    self.bills[row["id"]] = self.bills.pop(was)
            self.real[name] = rows
            self.accounts[name] = fake.add_account(item, kind, name=bank if kind == "BANK" else name, number=numbers[name],
                                                   balance=-1 if kind == "CREDIT" else 1000)
        self.show()
        body = self.world.connect(item)
        self.items[bank] = body["item_id"]
        run_sql("UPDATE open_finance_accounts SET created_at = ? WHERE of_item_id = ?",
                (f"{self.clock.value.isoformat()}T15:00:00.000Z", body["item_id"]))
        entries = next(entry for entry in body["items"] if entry["id"] == body["item_id"])["accounts"]
        for entry in entries:
            if entry["type"] == "BANK":
                self.world.map(entry["id"], account_id=self.apps[bank])
            else:
                self.world.map(entry["id"], card_id=self.cards["Visa" if entry["number"] == "1111" else "Master"])

    def show(self):
        for name, rows in self.real.items():
            self.fake.transactions[self.accounts[name]] = [dict(row) for row in rows if row["id"] not in self.hidden]

    def pull(self):
        self.show()
        for bank in ("Itaú", "Banco do Brasil"):
            self.world.sync(self.items[bank])
        self.hidden = {tx_id: left - 1 for tx_id, left in self.hidden.items() if left > 1}

    # -- o que acontece ---------------------------------------------------
    def add(self, name, row):
        self.n += 1
        row["id"] = f"t{self.n}"
        self.real[name].append(row)
        return row

    def spend(self, name, amount, description, **extra):
        row = self.add(name, bank_tx(-amount, self.today, description, **extra))
        if self.rng.random() < 0.4:
            row["status"] = "PENDING"
            self.settling.append((name, row))
        return row

    def day(self):
        rng, self.today = self.rng, self.clock.value.isoformat()
        for name, row in self.settling:
            row["status"] = "POSTED"
            if rng.random() < 0.6:
                self.n += 1
                self.hidden.pop(row["id"], None)
                row["id"] = f"t{self.n}"
            if rng.random() < 0.3:
                row["date"] = f"{self.today}{row['date'][10:]}"
        self.settling = []
        day = self.clock.value.day
        for name in ("Itaú", "Banco do Brasil"):
            for _ in range(rng.choice([0, 0, 1, 1, 2])):
                self.spend(name, rng.choice([5, 5, 5, 12.5, round(rng.uniform(1, 90), 2)]), rng.choice(["CAFE", "CAFE", "PADARIA"]))
        if rng.random() < 0.12:
            self.spend("Itaú", rng.choice([50, 80]), "PIX ENVIADO MARIA", category_id=PIX, payment_method="PIX",
                       counterparty="Maria Teste", doc="99988877766")
        if rng.random() < 0.12:
            amount = rng.choice([200, 300])
            who = {"category_id": "04000000", "payment_method": "PIX"}
            self.add("Itaú", bank_tx(-amount, self.today, "PIX ENVIADO BANCO DO BRASIL", **who))
            self.add("Banco do Brasil", bank_tx(amount, self.today, "PIX RECEBIDO ITAU", **who))
        if rng.random() < 0.12:
            amount = rng.choice([100, 150])
            self.world.call("post", "/api/transfers", json={
                "account_id": self.apps["Itaú"], "transfer_account_id": self.apps["Flash"], "amount": amount, "date": self.today,
            })
            self.sent += amount
            self.spend("Itaú", amount, *rng.choice([("FLASH TECNOLOGIA",), ("PIX ENVIADO FLASH",)]),
                       category_id=rng.choice(["16000000", PIX, "11000000"]))
        if day in (5, 20):
            pay = 3000 + day
            self.add("Itaú", bank_tx(pay, self.today, "SALARIO", category_id=SALARY))
            if rng.random() < 0.7:
                gone = self.add("Itaú", bank_tx(-pay, self.today, "PORTABILIDADE SALARIO", category_id=SALARY))
                if rng.random() < 0.4:
                    self.cancelled = (gone["id"], self.clock.value + timedelta(days=rng.randint(1, 4)))
        cancelled = getattr(self, "cancelled", None)
        if cancelled and self.clock.value >= cancelled[1]:
            self.real["Itaú"] = [row for row in self.real["Itaú"] if row["id"].rstrip("r") != cancelled[0]]
            self.cancelled = None
        for card in ("Visa", "Master"):
            if not 2 <= day <= 9:
                for _ in range(rng.choice([0, 1, 1])):
                    amount = rng.choice([30, 30, 45.5, round(rng.uniform(5, 200), 2)])
                    self.add(card, card_tx(amount, self.today, rng.choice(["LOJA", "MERCADO"]), docs_sign=True))
                    self.cycle[card] = round(self.cycle[card] + amount, 2)
                if rng.random() < 0.1 and self.cycle[card] > 40:
                    self.add(card, card_tx(-20.25, self.today, "ESTORNO LOJA", docs_sign=True))
                    self.cycle[card] = round(self.cycle[card] - 20.25, 2)
            if day == 1:
                self.hidden = {tx_id: left for tx_id, left in self.hidden.items()
                               if tx_id not in {row["id"] for row in self.real[card]}}
            if day == 6 and self.cycle[card] > 0:
                amount, self.cycle[card] = self.cycle[card], 0
                paid = self.add("Itaú", bank_tx(-amount, self.today, "PAGAMENTO FATURA", category_id=PAYMENT))
                self.bills[paid["id"]] = card
                if rng.random() < 0.7:
                    self.add(card, card_tx(-amount, self.today, "PAGAMENTO RECEBIDO", category_id=PAYMENT, docs_sign=True))

    def noise(self):
        rng = self.rng
        for name, rows in self.real.items():
            if name in self.cards and 1 <= self.clock.value.day <= 9:
                continue  # paga com uma compra fora da lista, a fatura do app nao tem o valor do pagamento
            for row in rows[-25:]:
                # Mais velha, ela voltaria depois de o pull ja nao pedir o dia dela (35 dias).
                recent = row["date"][:10] >= (self.clock.value - timedelta(days=25)).isoformat()
                if recent and row["id"] not in self.hidden and rng.random() < 0.02:
                    self.hidden[row["id"]] = rng.choice([1, 1, 2, 3])

    def live(self):
        renew = {FIRST + timedelta(days=self.rng.randint(8, 40)): bank for bank in ("Itaú", "Banco do Brasil")
                 if self.rng.random() < 0.5}
        while self.clock.value <= LAST:
            self.day()
            if self.clock.value in renew:
                self.settling = []
                self.connect(renew[self.clock.value])
            if self.rng.random() < 0.8:
                self.noise()
                self.pull()
            self.clock.value += timedelta(days=1)
        self.hidden = {}
        for _ in range(4):
            self.pull()

    # -- o que tem que valer ----------------------------------------------
    def app_side(self, name):
        """As parcelas do saldo desta conta no app, uma por lancamento."""
        mine, found = self.apps[name], Counter()
        for row in self.world.transactions():
            cents = round(row["amount"] * 100)
            if row["type"] == "TRANSFER":
                if row["account_id"] == mine:
                    found[-cents] += 1
                if row["transfer_account_id"] == mine:
                    found[cents] += 1
            elif row["account_id"] == mine:
                found[cents if row["type"] == "INCOME" else -cents] += 1
        return found

    def bank_side(self, name):
        rows = list(self.real[name])
        for debit in [row for row in rows if row["description"].startswith("PORTABILIDADE")]:
            credit = next(row for row in rows if row["amount"] == -debit["amount"] and row["description"] == "SALARIO")
            rows = [row for row in rows if row is not debit and row is not credit]
        return Counter(round(row["amount"] * 100) for row in rows)

    def check(self):
        for name in ("Itaú", "Banco do Brasil"):
            app, bank = self.app_side(name), self.bank_side(name)
            assert app == bank, (name, "a mais no app", app - bank, "so no banco", bank - app)
        assert sum(self.app_side("Flash").elements()) == self.sent * 100
        paid = Counter()
        for row in self.world.transactions(self.apps["Itaú"]):
            if row["source_type"] == "CC_INVOICE_PAYMENT":
                paid[row["source_id"].split(":")[0]] += 1
        assert paid == Counter(self.cards[card] for card in self.bills.values())
        for card, card_id in self.cards.items():
            app = Counter(round(row["amount"] * 100) for row in self.world.card_rows(card_id))
            bank = Counter(round(abs(row["amount"]) * 100) for row in self.real[card]
                           if row["description"] != "PAGAMENTO RECEBIDO")
            assert app == bank, (card, "a mais no app", app - bank, "so no banco", bank - app)


@pytest.mark.parametrize("seed", SEEDS)
def test_the_app_ends_like_the_bank(client, auth, user, fake_pluggy, monkeypatch, seed):  # noqa: F811
    life = Life(World(client, auth, fake_pluggy), monkeypatch, seed)
    life.live()
    life.check()
    before = life.world.transactions()
    life.pull()
    assert life.world.transactions() == before
    assert_identity(user["id"])
