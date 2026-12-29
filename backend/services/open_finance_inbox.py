"""Open Finance -> Aprovar (043): cada transacao da Pluggy vira, no maximo, um
item do Aprovar — nada e gravado sem o dono aprovar.

Duas metades:

1. **Ler a Pluggy** (puro): `normalize_transaction()` tira de uma transacao da
   API o que o app usa — direcao, valor em centavos, data local, parcela, se e
   transferencia ou pagamento de fatura, quem esta do outro lado.
   - Conta (BANK): `type` DEBIT sai, CREDIT entra (o sinal do valor, se faltar
     o tipo). Visto no sandbox: DEBIT negativo, CREDIT positivo.
   - Cartao (CREDIT): nem `type` nem o sinal valem as cegas. A doc da Pluggy
     diz "positivo e debito"; o sandbox manda compras negativas com type
     CREDIT. Cada cartao aprende o sinal de uma compra (`learn_charge_sign()`):
     um pagamento de fatura no pull (categoria 05100000, entrada por
     definicao) decide; senao a maioria (>= 3 transacoes); senao a doc (+).
   - Data: a Pluggy manda AAAA-MM-DDT03:00:00.000Z (sandbox) ou T00:00:00.000Z
     (doc) para "so a data"; outra hora e um instante, convertido para -03:00.
2. **Por no Aprovar** (`ingest()`), reusando services/inbox.py:
   - a mesma compra que uma notificacao ja trouxe e o MESMO item
     (`inbox.notification_item_for_open_finance()`; o contrario, a notificacao
     depois, em `inbox.open_finance_item_for_detection()`);
   - as duas pontas de uma transferencia entre contas do dono (ambas
     conectadas, ou uma notificada) sao UM item TRANSFER (`transfer_partner`);
   - parcela 2..n de uma compra no cartao: COVERED, nunca item — aprovar a
     compra (`POST /api/cc-expenses/purchases`, a parcela 1 com o total) ja
     gera todas, na fatura que `compute_invoice_start()` diz;
   - pagamento de fatura (na conta ou no cartao): nunca despesa; na conta ele
     paga a fatura depois do pull (services/open_finance_invoices.py);
   - credito no cartao (estorno): item CARD de entrada, vira kind REFUND (033);
   - o resto: item novo, com os lancamentos parecidos ja gravados.
   - A categoria: a regra de importacao do dono pela descricao; senao a da
     Pluggy traduzida (open_finance_categories.py); senao a padrao.
   - Na Corretora (a conta "BTG Investimentos"), so a transferencia com o
     banco vira item (aporte/resgate, 039); o resto e do caixa da carteira
     (services/broker_statement.py): as operacoes explicam o bruto do pregao,
     o resto vira linha, e o saldo da Corretora fica o do banco.
   - O pagamento de fatura na conta liga ao pagamento que o app ja tem
     (pay-invoice), nunca grava outro; sem ele, o pull o grava pela baixa da
     fatura (services/open_finance_invoices.py).

Com o interruptor ligado (044, services/open_finance_auto.py), o item pronto
nao espera o dono: e aprovado na hora. Uma transacao ja gravada sozinha que
muda de valor ou some e corrigida/apagada so se o lancamento esta como nasceu
(`apply_change()` / `apply_vanish()`); editado, fica `conflict`.

Idempotente pela chave `pluggy:<id>` por usuario: puxar de novo, a folga de
dias e reconectar nao duplicam. Uma transacao que some, ou muda de valor,
antes da aprovacao faz o que o Aprovar ja faz quando a fonte some: o item
sai (REMOVED) se nao tiver outra fonte.
"""

import calendar
import re
from datetime import date, timedelta
from decimal import Decimal

import money
import statement_import
from dates import parse_iso_datetime
from db import new_id, row_to_dict, utc_timestamp
from open_finance_categories import (
    cnae_categories,
    display_name,
    expected_type,
    keyword_categories,
    plain_text,
    pluggy_category_names,
)
from services import auto_decisions, broker_statement, fx, global_account, inbox, reserve, review
from services.accounts import category_id_for_name, fetch_category
from services.import_rules import import_rules_for_matching
from services.invoices import purchase_invoices, refund_invoice
from services.open_finance_rows import (  # noqa: F401  (reexportados: o resto do app os le daqui)
    BILL_CATEGORIES,
    BRT,
    DEDUP_PREFIX,
    INCOME_CATEGORY_PREFIX,
    INVOICE_PAYMENT_CATEGORY,
    INVOICE_PAYMENT_LINK_DAYS,
    INVOICE_PAYMENT_TEXT,
    MIN_SIGN_SAMPLE,
    PORTABILITY_TEXT,
    SALARY_TEXT,
    SELF_TRANSFER_PREFIX,
    STATUS_NOT_YET_REAL,
    STATUS_SKIPPED_FUTURE,
    STATUS_SKIPPED_PENDING,
    STATUS_SKIPPED_PENDING_CREDIT,
    TRANSFER_CATEGORIES,
    TRANSFER_METHODS,
    Skip,
    _bill_month,
    _digits,
    _positive_int,
    _text,
    counterparty_doc,
    is_income_row,
    is_invoice_payment,
    learn_charge_sign,
    local_moment,
    movement_of,
    normalize_transaction,
    to_cents,
)
from services.recorded_snapshot import (  # noqa: F401  (reexportados: quem chamava daqui continua)
    CARD_SNAPSHOT_COLUMNS,
    TRANSACTION_SNAPSHOT_COLUMNS,
    _dump,
    mark_auto_recorded,
    refresh_snapshots,
    snapshot_amount_cents,
    snapshot_unchanged,
    target_snapshot,
    untouched,
)
from source_types import (
    BANK_INVESTMENT_SOURCE_TYPE,
    INVOICE_PAYMENT_SOURCE_TYPES,
    OPEN_FINANCE_SOURCE_TYPE,
    PLUGGY_OWNED_SOURCE_TYPES,
)

# ---------------------------------------------------------------------------
# Por no Aprovar
# ---------------------------------------------------------------------------

ROW_FIELDS = (
    "pluggy_transaction_id", "dedup_key", "direction", "amount_cents", "raw_amount_cents", "currency", "date",
    "occurred_at", "description", "pluggy_type", "pluggy_category", "pluggy_category_id", "movement",
    "installment_number", "total_installments", "counterparty", "counterparty_doc", "merchant_name",
    "merchant_cnpj", "merchant_cnae", "posted_on", "bill_month", "original_currency",
)


def fetch_row(conn, current_user_id, dedup_key):
    return conn.execute(
        "SELECT * FROM open_finance_transactions WHERE user_id = ? AND dedup_key = ?",
        (current_user_id, dedup_key),
    ).fetchone()


def fetch_account(conn, current_user_id, of_account_id):
    return conn.execute(
        "SELECT * FROM open_finance_accounts WHERE id = ? AND user_id = ?",
        (of_account_id, current_user_id),
    ).fetchone()


def _update_row(conn, current_user_id, row_id, **changes):
    changes["updated_at"] = utc_timestamp()
    assignments = ", ".join(f"{column} = ?" for column in changes)
    conn.execute(
        f"UPDATE open_finance_transactions SET {assignments} WHERE id = ? AND user_id = ?",
        (*changes.values(), row_id, current_user_id),
    )


def mapped_target(account):
    """(entry_type, account_id, card_id) do mapeamento, ou None sem mapeamento."""
    if account["type"] == "CREDIT":
        return ("CARD", None, account["card_id"]) if account["card_id"] else None
    return (None, account["account_id"], None) if account["account_id"] else None


def _entry_type(account, direction):
    if account["type"] == "CREDIT":
        return "CARD"
    return "EXPENSE" if direction == "OUT" else "INCOME"


def ingest(conn, current_user_id, account, tx, rules=None, seen_at=None, missing=None, pulled=None):
    """Grava (ou reconhece) uma transacao normalizada e a poe no Aprovar.
    Devolve o status: new, merged, matched, denied, covered, invoice_payment,
    unmapped, succeeded ou known. `missing`: as transacoes desta conta que o
    pull nao devolveu (missing_rows); uma id nova que continua uma delas a
    sucede no lugar (hand_over), nunca vira um segundo movimento. `pulled`: as
    transacoes novas da conta neste pull (o "um de cada lado" da sucessao com
    outro valor)."""
    seen_at = seen_at or utc_timestamp()
    existing = fetch_row(conn, current_user_id, tx["dedup_key"])
    if existing is None:
        old = successor_for(conn, current_user_id, account, tx, missing, pulled)
        if old is not None:
            status = hand_over(conn, current_user_id, old, tx, account, seen_at)
            if not _same_amount(
                old["amount_cents"], tx["amount_cents"], inbox.open_finance_rounds_up(conn, current_user_id, account["id"]),
            ):
                follow_after_succession(conn, current_user_id, fetch_row(conn, current_user_id, tx["dedup_key"]), tx)
            return status
        row_id = new_id()
        values = {"id": row_id, "user_id": current_user_id, "of_account_id": account["id"], "role": "UNMAPPED",
                  "last_seen_at": seen_at}
        values.update({field: tx[field] for field in ROW_FIELDS})
        conn.execute(
            f"INSERT INTO open_finance_transactions ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
            tuple(values.values()),
        )
        return place(conn, current_user_id, row_to_dict(_by_id(conn, current_user_id, row_id)), account, rules)

    existing = row_to_dict(existing)
    _update_row(conn, current_user_id, existing["id"], last_seen_at=seen_at)
    if existing["role"] == "REMOVED" and existing.get("superseded_by"):
        status = relisted(conn, current_user_id, existing, account, tx, seen_at, missing)
        if status:
            return status
        existing["superseded_by"] = None
    if existing["conflict"] == "vanished" and _undone_payment(conn, current_user_id, existing):
        # O dono desfez o pagamento porque ele sumira do banco: listado de novo, vale.
        existing.update(role="REMOVED", target_table=None, target_id=None, conflict=None)
        _update_row(
            conn, current_user_id, existing["id"], role="REMOVED", target_table=None, target_id=None, conflict=None,
            conflict_at=None,
        )
    changed = (existing["amount_cents"], existing["direction"]) != (tx["amount_cents"], tx["direction"])
    if changed and existing["role"] == "INVOICE_PAYMENT" and existing["target_id"]:
        return apply_payment_change(conn, current_user_id, existing, tx)
    if changed:
        if existing["role"] in ("SOURCE", "PAIRED", "MATCHED") and not _item_pending(conn, current_user_id, existing):
            # Ja decidido: so o gravado sozinho e ainda intocado se corrige;
            # o resto fica como esta, apontado na Conferencia.
            return apply_change(conn, current_user_id, existing, tx)
        if existing["role"] == "SOURCE":
            vanish(conn, current_user_id, existing, reason="changed")
        _update_row(
            conn, current_user_id, existing["id"], role="UNMAPPED", item_id=None, target_table=None, target_id=None,
            **{field: tx[field] for field in ROW_FIELDS if field != "dedup_key"},
        )
        status = place(
            conn, current_user_id, row_to_dict(_by_id(conn, current_user_id, existing["id"])), account, rules,
        )
        if existing["role"] == "COVERED" and account["type"] == "BANK" and _portability_side(existing):
            # Um lado da portabilidade mudou de valor: o outro ja nao se anula com ele.
            free_portability_partner(conn, current_user_id, existing)
        return status
    if _conflict_is_over(conn, current_user_id, existing, tx):
        _update_row(
            conn, current_user_id, existing["id"], conflict=None, conflict_amount_cents=None, conflict_at=None,
            conflict_direction=None,
        )
        existing["conflict"] = None
    details = {field: tx[field] for field in ROW_FIELDS if field != "dedup_key" and existing[field] != tx[field]}
    if details:
        # Mesmo valor, outros detalhes (a pendente que liquidou): a linha
        # acompanha; o item do Aprovar fica como o dono o deixou.
        _update_row(conn, current_user_id, existing["id"], **details)
        existing.update(details)
    if existing["role"] == "REMOVED" or (existing["role"] == "UNMAPPED" and mapped_target(account)):
        return place(conn, current_user_id, existing, account, rules)
    return "known"


def relisted(conn, current_user_id, row, account, tx, seen_at, missing):
    """Uma id ja sucedida que o banco lista de novo (bug hunt 2026-12-29):
    - a sucessora sumiu neste pull: o banco desfez a troca, e o movimento volta
      para esta id, com o lancamento dele;
    - a sucessora continua e esta ainda e pendente: a mesma, contada uma vez;
    - as duas lancadas: sao dois movimentos (num pull sem esta, outra compra igual
      passou por ela). Devolve None, e quem chama a poe como um novo: engolida, a
      compra nunca entrava no app."""
    successor = row
    while successor is not None and successor.get("superseded_by"):
        found = _by_id(conn, current_user_id, successor["superseded_by"])
        successor = row_to_dict(found) if found else None
    if successor is not None and successor["role"] != "REMOVED":
        gone = next((entry for entry in missing or [] if entry["id"] == successor["id"]), None)
        if gone is not None:
            missing.remove(gone)
            conn.execute(
                "DELETE FROM open_finance_transactions WHERE id = ? AND user_id = ?", (row["id"], current_user_id),
            )
            status = hand_over(conn, current_user_id, successor, tx, account, seen_at)
            if int(successor["amount_cents"]) != int(tx["amount_cents"]):
                follow_after_succession(conn, current_user_id, fetch_row(conn, current_user_id, tx["dedup_key"]), tx)
            return status
        if tx.get("pending"):
            return "known"
    _update_row(conn, current_user_id, row["id"], superseded_by=None)
    return None


def _by_id(conn, current_user_id, row_id):
    return conn.execute(
        "SELECT * FROM open_finance_transactions WHERE id = ? AND user_id = ?", (row_id, current_user_id),
    ).fetchone()


def _conflict_is_over(conn, current_user_id, row, tx):
    """The bank agrees with the row again: a transaction flagged `vanished` is
    listed once more, or a `changed` amount went back to the recorded one. Left
    flagged, the entry stayed free for another transaction of the same amount
    (`pluggy_claimed()`), and after 7 days `conflict_resolution` wrote the stale
    amount. Kept: the flag that an undone resolution put back (its amount is this
    one), the row a salary portability cancelled, and an entry that another
    transaction of the same side already took."""
    if row.get("conflict") == "changed":
        return row.get("conflict_amount_cents") != tx["amount_cents"] or (
            row.get("conflict_direction") or tx["direction"]
        ) != tx["direction"]
    if row.get("conflict") != "vanished" or _cancelled_by_portability(conn, current_user_id, row):
        return False
    return conn.execute(
        """
        SELECT 1 FROM open_finance_transactions
        WHERE user_id = ? AND id <> ? AND target_table = ? AND target_id = ? AND direction = ?
          AND role <> 'REMOVED' AND COALESCE(conflict, '') <> 'vanished'
        LIMIT 1
        """,
        (current_user_id, row["id"], row["target_table"], row["target_id"], row["direction"]),
    ).fetchone() is None


def _of_item(conn, current_user_id, row):
    """A conexao de uma transacao."""
    return conn.execute(
        """
        SELECT i.* FROM open_finance_items i
        JOIN open_finance_accounts a ON a.of_item_id = i.id AND a.user_id = i.user_id
        WHERE a.id = ? AND a.user_id = ?
        """,
        (row["of_account_id"], current_user_id),
    ).fetchone()


def _item_pending(conn, current_user_id, row):
    if not row.get("item_id"):
        return True
    item = inbox.fetch_item(conn, current_user_id, row["item_id"])
    return bool(item) and item["state"] == inbox.PENDING


def place(conn, current_user_id, row, account, rules=None):
    """Decide o papel de uma linha ja gravada e liga ao item certo."""
    target = mapped_target(account)
    if target is None:
        _update_row(conn, current_user_id, row["id"], role="UNMAPPED", item_id=None)
        return "unmapped"
    if row["role"] == "UNMAPPED":
        old = _retired_twin(conn, current_user_id, row, account)
        if old is not None and take_over_retired(conn, current_user_id, old, row, account):
            return "succeeded"
    if row["movement"] == "INVOICE_PAYMENT":
        link = invoice_payment_link(conn, current_user_id, row, account) if account["type"] == "BANK" else None
        if link:
            # O dia do banco: o debito automatico do app cai no vencimento, o banco
            # debita quando tem saldo (BB, 12/2026: venceu 05/12, saiu 07/12); no dia
            # do app o saldo da conta ficaria negativo, coisa que o banco nunca foi.
            conn.execute(
                "UPDATE transactions SET date = ? WHERE id = ? AND user_id = ?", (row["date"], link, current_user_id),
            )
            take_place_of_gone_payment(conn, current_user_id, row, link)
        _update_row(
            conn, current_user_id, row["id"], role="INVOICE_PAYMENT", item_id=None,
            target_table="transactions" if link else None, target_id=link,
        )
        return "invoice_payment"
    if (
        account["type"] == "BANK" and not is_broker_transfer(row)
        and is_brokerage(conn, current_user_id, account["account_id"])
    ):
        # O caixa da carteira (services/broker_statement.py): compra, venda e
        # provento ja tem o caminho deles; a taxa, o IR e a renda fixa viram linha.
        role, entry = broker_statement.settle_line(conn, current_user_id, row, account["account_id"])
        _update_row(
            conn, current_user_id, row["id"], role=role, item_id=None,
            target_table="transactions" if entry else None, target_id=entry,
        )
        return "matched" if entry else "covered"
    if account["type"] == "CREDIT" and row["direction"] == "OUT" and (row["installment_number"] or 1) > 1:
        _update_row(conn, current_user_id, row["id"], role="COVERED", item_id=None)
        return "covered"
    if account["type"] == "BANK" and portability_pass_through(conn, current_user_id, row):
        # A portabilidade de salario: o credito e o repasse se anulam nesta
        # conta; a receita e a do banco de destino. Nunca no app.
        return "covered"
    if account["type"] == "BANK" and reserve.is_reserve_row(row):
        # O Tesouro Reserva (services/reserve.py): o caixa de uma compra ou de um
        # resgate do titulo da Reserva, nunca despesa ou receita. A operacao na
        # carteira vem depois do pull (reserve.move_recorded()).
        entry = reserve.place_row(conn, current_user_id, row, account["account_id"])
        _update_row(conn, current_user_id, row["id"], role="MATCHED", item_id=None, target_table="transactions", target_id=entry)
        return "matched"
    if account["type"] == "BANK" and is_auto_invest_row(row):
        if inbox.is_auto_invest(row["description"]) or not SOLD_INVESTMENT_TEXT.search(inbox.normalized(row["description"])):
            # A aplicacao automatica (Rende Facil, conta remunerada): nunca no app,
            # nem na conferencia.
            _update_row(conn, current_user_id, row["id"], role="COVERED", item_id=None)
            return "covered"
        # O resgate de outra aplicacao (Tesouro Reserva) e dinheiro de verdade.
        entry = broker_statement.write_line(conn, current_user_id, row, account["account_id"])
        _update_row(conn, current_user_id, row["id"], role="MATCHED", item_id=None, target_table="transactions", target_id=entry)
        return "matched"

    entry_type = _entry_type(account, row["direction"])
    _, account_id, card_id = target
    cents = int(row["amount_cents"])

    # 1. Uma notificacao ja trouxe este movimento: o mesmo item.
    partner = inbox.notification_item_for_open_finance(
        conn, current_user_id, entry_type=entry_type, direction=row["direction"], cents=cents,
        date_text=row["date"], account_id=account_id, card_id=card_id,
        rounds_up=inbox.open_finance_rounds_up(conn, current_user_id, account["id"]),
    )
    if partner:
        return _join_item(conn, current_user_id, row, inbox.item_dict(partner), entry_type, account_id, card_id)

    # 1b. Uma transferencia que o app ja tem com uma conta sem Pluggy (a Flash):
    #     esta transacao e a ponta do banco dela, nunca um segundo movimento.
    if account["type"] == "BANK":
        recorded = recorded_transfer_for_row(conn, current_user_id, row, account_id, cents)
        if recorded:
            _update_row(
                conn, current_user_id, row["id"], role="MATCHED", item_id=None,
                target_table="transactions", target_id=recorded,
            )
            return "matched"

    # 2. A outra ponta de uma transferencia para a conta global (em dolar):
    #    o par e pela contraparte e pelo dia, nunca pelos centavos.
    if account["type"] == "BANK":
        crossed = _place_cross_currency(conn, current_user_id, row, account_id, cents)
        if crossed:
            return crossed

    # 3. A outra ponta de uma transferencia entre contas do dono.
    if account["type"] == "BANK" and row["movement"] in ("TRANSFER", "SELF_TRANSFER"):
        approved = inbox.approved_transfer_awaiting(
            conn, current_user_id, account_id=account_id, direction=row["direction"], cents=cents,
            date_text=row["date"],
        )
        if approved:
            _update_row(
                conn, current_user_id, row["id"], role="MATCHED", item_id=approved["id"],
                target_table="transactions", target_id=approved["target_id"],
            )
            inbox.settle_transfer_review(conn, current_user_id, approved["id"])
            return "matched"
        # A transferencia que um aviso gravou com este lado adivinhado noutra
        # conta: o lado passa a ser o do banco, e esta transacao a fonte dele.
        counterparty = {
            "counterparty": row["counterparty"], "counterparty_doc": row["counterparty_doc"], "movement": row["movement"],
        }
        guessed = inbox.guessed_transfer_awaiting(
            conn, current_user_id, account_id=account_id, direction=row["direction"], cents=cents,
            date_text=row["date"], counterparty=counterparty,
        )
        if guessed and inbox.move_guessed_side(conn, current_user_id, guessed, row["direction"], account_id):
            _update_row(
                conn, current_user_id, row["id"], role="MATCHED", item_id=guessed["id"],
                target_table="transactions", target_id=guessed["target_id"],
            )
            inbox.settle_transfer_review(conn, current_user_id, guessed["id"])
            return "matched"
        other = inbox.transfer_partner(
            conn, current_user_id, account_id=account_id, direction=row["direction"], cents=cents,
            date_text=row["date"], detection=counterparty,
        )
        if other and _is_movement_item(conn, current_user_id, other):
            _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=other["id"])
            inbox.make_transfer(
                conn, current_user_id, inbox.item_dict(other), account_id=account_id, direction=row["direction"],
            )
            return "merged"
        # A outra ponta ja virou despesa/receita sozinha (notificacao ou Pluggy):
        # a mesma linha vira a transferencia (inbox.absorb_recorded_side).
        absorbed = inbox.absorb_recorded_side(
            conn, current_user_id, account_id=account_id, direction=row["direction"], cents=cents,
            date_text=row["date"], occurred_at=row["occurred_at"],
            counterparty=counterparty, description=row["description"],
        )
        if absorbed:
            _update_row(
                conn, current_user_id, row["id"], role="SOURCE", item_id=absorbed["id"],
                target_table="transactions", target_id=absorbed["target_id"],
            )
            inbox.finish_absorb(conn, current_user_id, absorbed)
            return "merged"

    # 4. Um item novo.
    new_item_for_row(conn, current_user_id, row, account, rules)
    return "new"


def _retired_twin(conn, current_user_id, row, account):
    """The same bank movement as a disconnected connection brought it. Disconnecting
    deletes the item at Pluggy, so connecting the bank again gives every account and
    transaction another id: without this, each movement of the first window was
    recorded a second time. Same target, direction, amount (or the bank amount a
    `changed` flag keeps) and installment; same day, or up to SUCCESSION_DAYS with
    the same text. None when a row of this account with that text is the better one."""
    column = "card_id" if account["type"] == "CREDIT" else "account_id"
    cents, wanted = int(row["amount_cents"]), plain_text(row["description"] or "")
    found = [
        row_to_dict(entry) for entry in conn.execute(
            f"""
            SELECT o.* FROM open_finance_accounts a
            JOIN open_finance_items i ON i.id = a.of_item_id AND i.user_id = a.user_id
            CROSS JOIN open_finance_transactions o ON o.of_account_id = a.id AND o.user_id = a.user_id
            WHERE a.user_id = ? AND i.archived_at IS NOT NULL AND a.type = ? AND a.{column} = ? AND a.id <> ?
              AND o.role NOT IN ('REMOVED', 'UNMAPPED') AND o.direction = ? AND o.date BETWEEN ? AND ?
              AND (o.amount_cents = ? OR (o.conflict = 'changed' AND o.conflict_amount_cents = ?))
              AND COALESCE(o.installment_number, 1) = ? AND COALESCE(o.total_installments, 1) = ?
            ORDER BY o.created_at, o.id
            """,
            (
                current_user_id, account["type"], account[column], account["id"], row["direction"],
                inbox._shift(row["date"], -SUCCESSION_DAYS), inbox._shift(row["date"], SUCCESSION_DAYS), cents, cents,
                row["installment_number"] or 1, row["total_installments"] or 1,
            ),
        ).fetchall()
    ]
    # CROSS JOIN: das contas desligadas para as transacoes delas, pelo indice de conta e
    # dia. Na outra ordem, cada linha nova lia o historico inteiro (20 mil: 12 ms).

    def same_text(entry):
        return plain_text(entry["description"] or "") == wanted

    found = [entry for entry in found if entry["date"] == row["date"] or same_text(entry)]
    if not found:
        return None
    # Another day is the same movement only if this connection could have listed the
    # old day too: before its first window, the old row is another purchase (the same
    # coffee two days earlier), and the new one was swallowed.
    first_day = _first_listed_day(conn, current_user_id, account)
    found = [
        entry for entry in found
        if entry["date"] == row["date"] or str(entry["posted_on"] or entry["date"]) >= first_day
    ]
    if not found:
        return None
    best = min(found, key=lambda entry: (not same_text(entry), inbox._date_gap(entry["date"], row["date"])))
    if same_text(best):
        return best
    text = plain_text(best["description"] or "")
    rivals = conn.execute(
        """
        SELECT description FROM open_finance_transactions
        WHERE user_id = ? AND of_account_id = ? AND id <> ? AND role = 'UNMAPPED' AND direction = ?
          AND amount_cents = ? AND date = ?
        """,
        (current_user_id, account["id"], row["id"], row["direction"], cents, best["date"]),
    ).fetchall()
    return None if any(plain_text(entry["description"] or "") == text for entry in rivals) else best


def _first_listed_day(conn, current_user_id, account):
    """The first day this account's connection asked for: the owner's window counted
    from when it was connected, or an older day it already brought."""
    first = conn.execute(
        """
        SELECT MIN(COALESCE(posted_on, date)) AS first FROM open_finance_transactions
        WHERE user_id = ? AND of_account_id = ? AND role <> 'COVERED'
        """,
        (current_user_id, account["id"]),
    ).fetchone()["first"]
    days = inbox.first_sync_days(conn, current_user_id)
    # O dia local de quando ela conectou (o banco de dados guarda a hora em UTC).
    window = inbox._shift(parse_iso_datetime(account["created_at"]).astimezone().date().isoformat(), -days)
    return min(window, first or window)


def flag_gone_payment(conn, current_user_id, row):
    """O pagamento de fatura gravado que sumiu do banco (dono, 2026-12-29): o
    lancamento fica como esta, e a Conferencia o mostra em "so no app" ("Aconteceu"
    mantem, desfazer o pagamento apaga). So no segundo pull seguido sem ele, como em
    release_portability: a pendente que liquida com outra id pode faltar num pull. O
    que nunca virou lancamento sai: ligar o gravar sozinho nao o grava depois."""
    if row.get("conflict") == "vanished" or not _gone_again(conn, current_user_id, row):
        return
    if _undone_payment(conn, current_user_id, row):
        # Desfeito antes de sumir: nada a avisar, e a volta dele ao banco nao o grava.
        return
    if row["target_id"]:
        _flag(conn, current_user_id, row, "vanished")
    elif row["direction"] == "OUT":
        _update_row(conn, current_user_id, row["id"], role="REMOVED")


def take_place_of_gone_payment(conn, current_user_id, row, payment_id):
    """O pagamento que sumiu voltou como `row`, com outra id: a linha velha sai, e o
    lancamento passa a ser desta (a id no fim do source_id, como em hand_over)."""
    for old in conn.execute(
        """
        SELECT id, pluggy_transaction_id FROM open_finance_transactions
        WHERE user_id = ? AND id <> ? AND target_table = 'transactions' AND target_id = ?
          AND role = 'INVOICE_PAYMENT' AND conflict = 'vanished'
        """,
        (current_user_id, row["id"], payment_id),
    ).fetchall():
        conn.execute(
            "UPDATE transactions SET source_id = replace(source_id, ?, ?) WHERE id = ? AND user_id = ?",
            (old["pluggy_transaction_id"], row["pluggy_transaction_id"], payment_id, current_user_id),
        )
        _update_row(
            conn, current_user_id, old["id"], role="REMOVED", superseded_by=row["id"], target_table=None,
            target_id=None, conflict=None, conflict_at=None,
        )


def take_over_retired(conn, current_user_id, old, row, account):
    """The new connection's row takes the place of `old` (hand_over). True when it
    is done; False when the old row only let go of its entry and `row` is placed as
    usual: an invoice payment finds the app's one again, and a broker statement line
    is written under the new id. The payment the owner undid stays undone."""
    broker = account["type"] == "BANK" and is_brokerage(conn, current_user_id, account["account_id"])
    undone = row["movement"] == "INVOICE_PAYMENT" and old["conflict"] != "vanished" and _undone_payment(
        conn, current_user_id, old)
    if not undone and (
        old["role"] in ("COVERED", "INVOICE_PAYMENT") or row["movement"] == "INVOICE_PAYMENT"
        or (broker and not old.get("item_id"))
    ):
        if _broker_line(old):
            broker_statement.remove_line(conn, current_user_id, old)
        _update_row(
            conn, current_user_id, old["id"], role="REMOVED", superseded_by=row["id"], item_id=None, target_table=None,
            target_id=None, conflict=None, conflict_amount_cents=None,
        )
        return False
    conn.execute(
        "DELETE FROM open_finance_transactions WHERE id = ? AND user_id = ?", (row["id"], current_user_id),
    )
    hand_over(conn, current_user_id, old, row, account, row["last_seen_at"])
    if int(old["amount_cents"]) != int(row["amount_cents"]):
        follow_after_succession(conn, current_user_id, fetch_row(conn, current_user_id, row["dedup_key"]), row)
    return True


def _undone_payment(conn, current_user_id, row):
    """The owner undid the invoice payment of this row: its entry no longer exists."""
    return row["role"] == "INVOICE_PAYMENT" and bool(row["target_id"]) and not conn.execute(
        "SELECT 1 FROM transactions WHERE id = ? AND user_id = ?", (row["target_id"], current_user_id),
    ).fetchone()


def is_spending_or_income(row):
    """A Pluggy diz que e gasto ou renda (a categoria), e nao transferencia,
    boleto ou pagamento de fatura: nunca a ponta de uma transferencia do dono."""
    return row["movement"] is None and bool(pluggy_category_names(row["pluggy_category_id"]))


def recorded_transfer_for_row(conn, current_user_id, row, account_id, cents):
    """A transferencia ja gravada (esta conta deste lado, mesmo valor, ate
    TRANSFER_MATCH_DAYS dias) que so espera esta ponta: a outra conta nao tem
    Pluggy, entao ela nunca vem, ou o dono apontou como transferencia uma linha
    que a Pluggy trouxe da outra ponta. Uma por transacao: a que nenhuma outra
    deste lado ja explica. A linha com categoria de gasto ou de renda (a compra na
    padaria do mesmo valor, o salario) nao e esta ponta (ela sumia do app), a nao ser
    que diga a outra conta: a Pluggy da "Servicos" a saida para a Flash."""
    if row["direction"] == "OUT":
        side, other, value = "t.account_id", "t.transfer_account_id", "t.amount"
    else:
        side, other, value = "t.transfer_account_id", "t.account_id", "COALESCE(t.transfer_amount, t.amount)"
    found = conn.execute(
        f"""
        SELECT t.id, t.date, {other} AS other_id FROM transactions t
        WHERE t.user_id = ? AND t.type = 'TRANSFER' AND {side} = ? AND {other} IS NOT NULL
          AND CAST(ROUND({value} * 100) AS INTEGER) = ? AND t.date BETWEEN ? AND ?
          AND (
              NOT EXISTS (
                  SELECT 1 FROM open_finance_accounts a
                  JOIN open_finance_items i ON i.id = a.of_item_id AND i.user_id = a.user_id
                  WHERE a.user_id = t.user_id AND a.account_id = {other} AND i.archived_at IS NULL
              )
              OR EXISTS (
                  SELECT 1 FROM open_finance_transactions o
                  WHERE o.user_id = t.user_id AND o.target_table = 'transactions' AND o.target_id = t.id
                    AND o.direction <> ? AND o.role <> 'REMOVED'
              )
          )
          AND NOT EXISTS (
              SELECT 1 FROM open_finance_transactions o
              WHERE o.user_id = t.user_id AND o.target_table = 'transactions' AND o.target_id = t.id
                AND o.id <> ? AND o.direction = ? AND o.role <> 'REMOVED'
          )
        """,
        (
            current_user_id, account_id, cents, inbox._shift(row["date"], -inbox.TRANSFER_MATCH_DAYS),
            inbox._shift(row["date"], inbox.TRANSFER_MATCH_DAYS), row["direction"], row["id"], row["direction"],
        ),
    ).fetchall()
    if is_spending_or_income(row):
        found = [entry for entry in found if says_account(conn, current_user_id, row, account_id, entry["other_id"])]
    found = sorted(found, key=lambda entry: (inbox._date_gap(entry["date"], row["date"]), entry["date"], entry["id"]))
    return found[0]["id"] if found else None


def _says_other_side(conn, current_user_id, row, account_id, transfer_id):
    side = "transfer_account_id" if row["direction"] == "OUT" else "account_id"
    other = conn.execute(
        f"SELECT {side} AS id FROM transactions WHERE id = ? AND user_id = ?", (transfer_id, current_user_id),
    ).fetchone()
    return bool(other and other["id"]) and says_account(conn, current_user_id, row, account_id, other["id"])


def says_account(conn, current_user_id, row, account_id, other_id):
    """A linha do banco diz que a outra ponta e a conta `other_id`: o texto cita o
    nome ou o banco dela, ou o dono ja mandou lembrar esta descricao para ela."""
    hint = inbox.remembered_transfer(
        conn, current_user_id, account_id=account_id, direction=row["direction"], description=row["description"],
    )
    if hint and hint["transfer_account_id"] == other_id:
        return True
    texts = (row["description"], row["merchant_name"], row["counterparty"])
    return inbox.names_account(conn, current_user_id, other_id, *texts)


def _place_cross_currency(conn, current_user_id, row, account_id, cents):
    """A conta global (services/global_account.py): a entrada em dolar acha a
    saida em reais que a espera (ou a transferencia ja no app), e a saida em
    reais acha a entrada em dolar. Devolve o status, ou None (segue o resto)."""
    if global_account.is_foreign(conn, current_user_id, account_id):
        if row["direction"] != "IN":
            return None
        target = _app_account(conn, current_user_id, account_id)
        recorded = global_account.recorded_transfer(conn, current_user_id, target, cents, row["date"])
        if recorded:
            if recorded["transfer_amount"] is None:
                # A conta virou global depois: o valor em dolar e o do banco.
                conn.execute(
                    "UPDATE transactions SET transfer_amount = ? WHERE id = ? AND user_id = ?",
                    (money.from_cents(cents), recorded["id"], current_user_id),
                )
            _update_row(
                conn, current_user_id, row["id"], role="MATCHED", item_id=None,
                target_table="transactions", target_id=recorded["id"],
            )
            return "matched"
        waiting = global_account.awaiting_real_side(conn, current_user_id, target, cents, row["date"])
        if not waiting:
            return _absorb_recorded_real_side(conn, current_user_id, row, target, cents)
        item = inbox.item_dict(waiting)
        _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=item["id"])
        changes = {
            "transfer_account_id": target["id"],
            "transfer_amount": money.from_cents(cents),
            "guessed": [guess for guess in item.get("guessed") or [] if guess != "transfer_account"],
            "description": global_account.transfer_description(
                global_account.account_name(conn, current_user_id, item["account_id"]), target["name"],
            ),
        }
        changes["needs"] = inbox.recompute_needs({**item, **changes})
        inbox.save_item(conn, current_user_id, item, changes)
        return "merged"

    destination = global_account.destination_for_row(conn, current_user_id, row, account_id)
    if destination is None:
        return None
    waiting = global_account.awaiting_foreign_side(conn, current_user_id, destination, cents, row["date"])
    if not waiting:
        return _absorb_recorded_dollar_income(conn, current_user_id, row, account_id, destination, cents)
    item = inbox.item_dict(waiting)
    _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=item["id"])
    changes = {
        "entry_type": "TRANSFER",
        "direction": "OUT",
        "account_id": account_id,
        "transfer_account_id": destination["id"],
        "amount": money.from_cents(cents),
        "currency": "BRL",
        "transfer_amount": item["amount"],
        # A data da transferencia e a da saida.
        "occurred_at": row["occurred_at"],
        "category": inbox.TRANSFER_CATEGORY,
        "category_id": None,
        "edited": [field for field in item.get("edited") or [] if field != "amount"],
        "reason": "own_transfer",
        "description": global_account.transfer_description(
            global_account.account_name(conn, current_user_id, account_id), destination["name"],
        ),
    }
    changes["needs"] = inbox.recompute_needs({**item, **changes})
    inbox.save_item(conn, current_user_id, item, changes)
    return "merged"


def _recorded_dollar_incomes(conn, current_user_id, destination):
    """Os creditos em dolar que ja viraram receita sozinhos (gravados pela
    Pluggy) na conta global e ainda estao como nasceram."""
    candidates = []
    for entry in conn.execute(
        """
        SELECT o.*, i.id AS the_item, i.target_id AS the_target, t.amount AS dollars,
               substr(i.occurred_at, 1, 10) AS item_date
        FROM open_finance_transactions o
        JOIN inbox_items i ON i.id = o.item_id AND i.user_id = o.user_id
        JOIN transactions t ON t.id = i.target_id AND t.user_id = i.user_id
        WHERE o.user_id = ? AND o.role = 'SOURCE' AND o.direction = 'IN' AND o.auto_recorded_at IS NOT NULL
          AND i.state = 'APPROVED' AND i.target_table = 'transactions'
          AND t.type = 'INCOME' AND t.account_id = ?
        """,
        (current_user_id, destination["id"]),
    ).fetchall():
        source = row_to_dict(entry)
        source.update(target_table="transactions", target_id=source["the_target"])
        if untouched(conn, current_user_id, source):
            candidates.append({**source, "id": source["the_item"], "date": source["item_date"]})
    return candidates


def _dollar_income_becomes_transfer(conn, current_user_id, best, *, account_id, destination, cents, date_text,
                                    occurred_at, source_id=None, guessed=()):
    """A receita em dolar `best` vira a transferencia de `account_id` (reais)
    para a conta global: a mesma linha, o valor em dolar do banco. Devolve o item."""
    item = inbox.item_dict(inbox.fetch_item(conn, current_user_id, best["the_item"]))
    target_id = best["the_target"]
    description = global_account.transfer_description(
        global_account.account_name(conn, current_user_id, account_id), destination["name"],
    )
    conn.execute(
        """
        UPDATE transactions SET type = 'TRANSFER', account_id = ?, transfer_account_id = ?, amount = ?,
            transfer_amount = ?, date = ?, occurred_at = ?, category = ?, category_id = NULL, description = ?,
            source_id = COALESCE(?, source_id)
        WHERE id = ? AND user_id = ?
        """,
        (account_id, destination["id"], money.from_cents(cents), best["dollars"], date_text, occurred_at,
         inbox.TRANSFER_CATEGORY, description, source_id, target_id, current_user_id),
    )
    inbox.save_item(conn, current_user_id, item, {
        "entry_type": "TRANSFER", "direction": "OUT", "account_id": account_id,
        "transfer_account_id": destination["id"], "amount": money.from_cents(cents), "currency": "BRL",
        "transfer_amount": best["dollars"], "occurred_at": occurred_at,
        "category": inbox.TRANSFER_CATEGORY, "category_id": None, "description": description,
        "guessed": list(guessed), "reason": "own_transfer",
    })
    return inbox.item_dict(inbox.fetch_item(conn, current_user_id, item["id"]))


def _absorb_recorded_dollar_income(conn, current_user_id, row, account_id, destination, cents):
    """O credito em dolar ja virou receita sozinho (puxado antes, sem par em
    TRANSFER_HOLD_DAYS) e ainda esta como nasceu: a mesma linha vira a
    transferencia — nunca receita em dolar mais despesa em reais."""
    candidates = _recorded_dollar_incomes(conn, current_user_id, destination)
    best = global_account._best(
        conn, current_user_id, normalize_currency_of(destination), row["date"], candidates,
        brl_of=lambda candidate: cents, foreign_of=lambda candidate: money.to_cents(candidate["dollars"]),
    )
    if not best:
        return None
    item = _dollar_income_becomes_transfer(
        conn, current_user_id, best, account_id=account_id, destination=destination, cents=cents,
        date_text=row["date"], occurred_at=row["occurred_at"], source_id=row["pluggy_transaction_id"],
    )
    _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=item["id"])
    mark_auto_recorded(conn, current_user_id, item["id"], "transactions", best["the_target"])
    return "merged"


def absorb_dollar_income_for_notice(conn, current_user_id, item):
    """B4 (2026-11-20): o aviso de um Pix para a conta global chega depois que
    o credito em dolar ja virou receita sozinho: a receita vira a transferencia
    (a mesma linha), e o aviso passa a ser a ponta em reais dela. Devolve o
    item da transferencia, ou None (segue o gravar sozinho)."""
    if item.get("state") != inbox.PENDING or item.get("direction") != "OUT" or not item.get("account_id"):
        return None
    if item.get("entry_type") not in ("EXPENSE", "TRANSFER") or global_account.is_foreign(
        conn, current_user_id, item["account_id"],
    ):
        return None
    if inbox.open_finance_sources(conn, current_user_id, item["id"], roles=(inbox.SOURCE,)):
        return None
    detections = [
        row for row in inbox.item_detections(conn, current_user_id, item["id"]) if row["role"] == inbox.SOURCE
    ]
    if not detections or any(row["kind"] not in ("PIX_OUT", "TRANSFER_OUT") for row in detections):
        return None
    destination = global_account.named_account(
        conn, current_user_id, *[text for row in detections for text in (row["counterparty"], row["merchant"])],
    )
    if destination is None:
        return None
    cents = money.to_cents(item["amount"])
    day = inbox.date_of(item["occurred_at"])
    best = global_account._best(
        conn, current_user_id, normalize_currency_of(destination), day,
        _recorded_dollar_incomes(conn, current_user_id, destination),
        brl_of=lambda candidate: cents, foreign_of=lambda candidate: money.to_cents(candidate["dollars"]),
    )
    if not best:
        return None
    guessed = ["account"] if "account" in (item.get("guessed") or []) else []
    transfer = _dollar_income_becomes_transfer(
        conn, current_user_id, best, account_id=item["account_id"], destination=destination, cents=cents,
        date_text=day, occurred_at=item["occurred_at"], guessed=guessed,
    )
    conn.execute(
        "UPDATE notify_detections SET item_id = ?, target_table = 'transactions', target_id = ? "
        "WHERE item_id = ? AND user_id = ?",
        (transfer["id"], best["the_target"], item["id"], current_user_id),
    )
    inbox.save_item(conn, current_user_id, item, {
        "state": inbox.REMOVED, "reason": "own_transfer", "decided_at": utc_timestamp(),
    })
    mark_auto_recorded(conn, current_user_id, transfer["id"], "transactions", best["the_target"])
    refresh_snapshots(conn, current_user_id, transfer["id"], "transactions", best["the_target"])
    return transfer


def _absorb_recorded_real_side(conn, current_user_id, row, target, dollar_cents):
    """O credito em dolar acha o Pix em reais que ja virou despesa sozinho (dono,
    2026-11-01: nada espera) e ainda esta como nasceu, nomeando a conta global:
    a mesma linha vira a transferencia, com o valor em dolar do banco — nunca
    despesa em reais mais receita em dolar."""
    candidates = []
    for entry in conn.execute(
        """
        SELECT o.*, i.id AS the_item, i.target_id AS the_target, t.account_id AS real_account, t.amount AS reais,
               t.date AS item_date
        FROM open_finance_transactions o
        JOIN inbox_items i ON i.id = o.item_id AND i.user_id = o.user_id
        JOIN transactions t ON t.id = i.target_id AND t.user_id = i.user_id
        WHERE o.user_id = ? AND o.role = 'SOURCE' AND o.direction = 'OUT' AND o.auto_recorded_at IS NOT NULL
          AND i.state = 'APPROVED' AND i.target_table = 'transactions'
          AND t.type = 'EXPENSE' AND t.share_mode IS NULL
        """,
        (current_user_id,),
    ).fetchall():
        source = row_to_dict(entry)
        if global_account.is_foreign(conn, current_user_id, source["real_account"]):
            continue
        named = global_account.destination_for_row(conn, current_user_id, source, source["real_account"])
        if not named or named["id"] != target["id"]:
            continue
        source.update(target_table="transactions", target_id=source["the_target"])
        if untouched(conn, current_user_id, source):
            candidates.append({**source, "id": source["the_item"], "date": source["item_date"]})
    seen = {candidate["the_item"] for candidate in candidates}
    candidates += [
        candidate for candidate in _notified_pix_to(conn, current_user_id, target) if candidate["the_item"] not in seen
    ]
    best = global_account._best(
        conn, current_user_id, normalize_currency_of(target), row["date"], candidates,
        brl_of=lambda candidate: money.to_cents(candidate["reais"]), foreign_of=lambda candidate: dollar_cents,
    )
    if not best:
        return None
    item = inbox.item_dict(inbox.fetch_item(conn, current_user_id, best["the_item"]))
    description = global_account.transfer_description(
        global_account.account_name(conn, current_user_id, best["real_account"]), target["name"],
    )
    conn.execute(
        """
        UPDATE transactions SET type = 'TRANSFER', transfer_account_id = ?, transfer_amount = ?, category = ?,
            category_id = NULL, description = ?
        WHERE id = ? AND user_id = ?
        """,
        (target["id"], money.from_cents(dollar_cents), inbox.TRANSFER_CATEGORY, description, best["the_target"],
         current_user_id),
    )
    _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=item["id"])
    inbox.save_item(conn, current_user_id, item, {
        "entry_type": "TRANSFER", "direction": "OUT", "transfer_account_id": target["id"],
        "transfer_amount": money.from_cents(dollar_cents), "category": inbox.TRANSFER_CATEGORY, "category_id": None,
        "description": description, "reason": "own_transfer",
    })
    mark_auto_recorded(conn, current_user_id, item["id"], "transactions", best["the_target"])
    return "merged"


def _notified_pix_to(conn, current_user_id, target):
    """B4 (2026-11-20): o Pix em reais que um AVISO gravou como despesa (o BTG
    avisa na hora; a linha da Pluggy do BTG pode vir depois do credito em
    dolar), nomeando a conta global e ainda como nasceu (o snapshot)."""
    found = []
    for entry in conn.execute(
        """
        SELECT DISTINCT i.id AS the_item, i.target_id AS the_target, t.account_id AS real_account, t.amount AS reais,
               t.date AS item_date
        FROM inbox_items i
        JOIN transactions t ON t.id = i.target_id AND t.user_id = i.user_id
        JOIN notify_detections d ON d.item_id = i.id AND d.user_id = i.user_id AND d.role = 'SOURCE'
        WHERE i.user_id = ? AND i.state = 'APPROVED' AND i.target_table = 'transactions'
          AND i.auto_recorded_at IS NOT NULL AND t.type = 'EXPENSE' AND t.share_mode IS NULL
          AND d.kind IN ('PIX_OUT', 'TRANSFER_OUT')
        """,
        (current_user_id,),
    ).fetchall():
        candidate = row_to_dict(entry)
        if global_account.is_foreign(conn, current_user_id, candidate["real_account"]):
            continue
        texts = [
            text for detection in inbox.item_detections(conn, current_user_id, candidate["the_item"])
            if detection["role"] == inbox.SOURCE
            for text in (detection["counterparty"], detection["merchant"])
        ]
        named = global_account.named_account(conn, current_user_id, *texts)
        if not named or named["id"] != target["id"]:
            continue
        item = inbox.item_dict(inbox.fetch_item(conn, current_user_id, candidate["the_item"]))
        if notification_untouched(conn, current_user_id, item):
            found.append({**candidate, "id": candidate["the_item"], "date": candidate["item_date"]})
    return found


def normalize_currency_of(account):
    return str(account["currency"] or "BRL").upper()


def _app_account(conn, current_user_id, account_id):
    return conn.execute(
        "SELECT id, name, institution, currency FROM accounts WHERE id = ? AND user_id = ?",
        (account_id, current_user_id),
    ).fetchone()


def _is_movement_item(conn, current_user_id, item_row):
    """So uma transferencia junta com transferencia: o item tem uma fonte que
    e Pix/TED (notificacao ou Open Finance), ou ja e uma transferencia."""
    if item_row["entry_type"] == "TRANSFER":
        return True
    for detection in inbox.item_detections(conn, current_user_id, item_row["id"]):
        if detection["role"] == inbox.SOURCE and detection["kind"] in inbox.MOVEMENT_KINDS:
            return True
    return any(
        source["movement"] in ("TRANSFER", "SELF_TRANSFER")
        for source in inbox.open_finance_sources(conn, current_user_id, item_row["id"], roles=(inbox.SOURCE,))
    )


def _join_item(conn, current_user_id, row, item, entry_type, account_id, card_id):
    """A transacao entra no item que a notificacao abriu. Pendente: o
    cartao/conta do mapeamento (certo) entra onde o dono nao escolheu, e o que
    era palpite deixa de ser."""
    if item["state"] == inbox.APPROVED and item.get("auto_recorded_at"):
        return reconcile_recorded(conn, current_user_id, row, item, entry_type, account_id, card_id)
    if item["state"] != inbox.PENDING:
        role = "PAIRED" if item["state"] == inbox.DENIED else "MATCHED"
        _update_row(
            conn, current_user_id, row["id"], role=role, item_id=item["id"],
            target_table=item.get("target_table"), target_id=item.get("target_id"),
        )
        return "denied" if role == "PAIRED" else "matched"
    _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=item["id"])
    edited = set(item.get("edited") or [])
    changes = {}
    if item["entry_type"] == "TRANSFER":
        field, need = ("account_id", "account") if row["direction"] == "OUT" else ("transfer_account_id", "transfer_account")
        if field not in edited:
            changes[field] = account_id
            changes["guessed"] = [guess for guess in item.get("guessed") or [] if guess != need]
    elif not ({"entry_type", "card_id", "account_id"} & edited):
        if entry_type == "CARD":
            changes.update({"entry_type": "CARD", "card_id": card_id, "account_id": None})
            if row["direction"] == "IN":
                changes["recurring_off"] = 1
        else:
            changes.update({"entry_type": entry_type, "account_id": account_id, "card_id": None})
        changes["guessed"] = [guess for guess in item.get("guessed") or [] if guess not in ("card", "account")]
    if changes:
        merged = {**item, **changes}
        changes["needs"] = inbox.recompute_needs(merged)
        inbox.save_item(conn, current_user_id, item, changes)
    return "merged"


# ---------------------------------------------------------------------------
# Conferencia do que a notificacao gravou (045)
# ---------------------------------------------------------------------------

def notification_untouched(conn, current_user_id, item):
    """O lancamento que a notificacao gravou sozinha esta como nasceu: o
    snapshot e a unica prova do que o dono mudou (Fase 4). Revisar ("e meu")
    nao toca; mudar a categoria, o valor, a data ou a conta toca. Por isso a
    revisao pode sair sozinha sem calar o banco."""
    return snapshot_unchanged(conn, current_user_id, item)


def bank_disagrees(item, row, entry_type, account_id, card_id):
    """O banco diz outra data ou outra conta/cartao do que a notificacao gravou."""
    if inbox.date_of(item["occurred_at"]) != row["date"]:
        return True
    if entry_type == "CARD":
        return item["entry_type"] != "CARD" or item.get("card_id") != card_id
    return item["entry_type"] != entry_type or item.get("account_id") != account_id


def _drop_target(conn, current_user_id, item):
    table, target_id = item["target_table"], item["target_id"]
    conn.execute(
        "DELETE FROM recurring_settlements WHERE user_id = ? AND target_table = ? AND target_id = ?",
        (current_user_id, table, target_id),
    )
    if table == "transactions":
        conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (target_id, current_user_id))
    else:
        conn.execute(
            """
            DELETE FROM cc_expenses
            WHERE user_id = ? AND client_id = (SELECT client_id FROM cc_expenses WHERE id = ? AND user_id = ?)
            """,
            (current_user_id, target_id, current_user_id),
        )
    conn.execute(
        "UPDATE notify_detections SET target_table = NULL, target_id = NULL WHERE user_id = ? AND item_id = ?",
        (current_user_id, item["id"]),
    )


def has_paid_installment(conn, current_user_id, table, target_id):
    """A compra no cartao com parcela ja baixada e historia (037): nunca sai, nem
    para ser refeita do jeito do banco."""
    if table != "cc_expenses" or not target_id:
        return False
    return conn.execute(
        """
        SELECT 1 FROM cc_expenses
        WHERE user_id = ? AND status <> 'OPEN'
          AND client_id = (SELECT client_id FROM cc_expenses WHERE id = ? AND user_id = ?)
        LIMIT 1
        """,
        (current_user_id, target_id, current_user_id),
    ).fetchone() is not None


def follow_bank_side(conn, current_user_id, row, item, account_id):
    """Defeito R: a notificacao de uma ponta so gravou a transferencia com o
    outro lado adivinhado (`guessed`); a Pluggy mostra de qual conta o dinheiro
    saiu (ou para qual entrou). O lado adivinhado, que o dono nao mexeu, passa a
    ser o do banco (inbox.move_guessed_side). Devolve True se corrigiu."""
    if not snapshot_unchanged(conn, current_user_id, item):
        return False
    return inbox.move_guessed_side(conn, current_user_id, item, row["direction"], account_id)


def settle_review(conn, current_user_id, item, row, entry_type, account_id=None):
    """A Pluggy confirmou o lancamento que o item gravou (Fase 4):
    sai da revisao sozinho quando nao ha palpite.

    - transferencia: com as duas pontas no app (inbox.settle_transfer_review);
    - despesa, receita, compra no cartao: a categoria desta transacao vem de
      CONFIDENT_CATEGORY_SOURCES (regra do dono, comerciante, CNAE); ainda
      intocado pelo snapshot, a categoria passa a ser essa.

    Ficam a revisar: categoria da arvore da Pluggy ou a padrao, o estorno, a
    conta global (revisa na tela dela) e o editado pelo dono. Os snapshots
    (do item e das transacoes) passam a ser o de agora, na mesma transacao:
    o que o app mudou nunca conta como toque do dono. Devolve True se saiu."""
    table, target_id = item.get("target_table"), item.get("target_id")
    if not table or not target_id or not review.awaiting(conn, current_user_id, table, target_id):
        return False
    if item.get("entry_type") == "TRANSFER" or entry_type == "TRANSFER":
        return inbox.settle_transfer_review(conn, current_user_id, item["id"])
    if table == "transactions":
        target = conn.execute(
            "SELECT type, account_id FROM transactions WHERE id = ? AND user_id = ?", (target_id, current_user_id),
        ).fetchone()
        if not target or target["type"] not in ("EXPENSE", "INCOME"):
            return False
        if global_account.is_foreign(conn, current_user_id, target["account_id"]):
            return False
        kind_type = target["type"]
    else:
        target = conn.execute(
            "SELECT kind FROM cc_expenses WHERE id = ? AND user_id = ?", (target_id, current_user_id),
        ).fetchone()
        if not target or target["kind"] == "REFUND":
            return False
        kind_type = "CARD"
    fresh = conn.execute(
        "SELECT * FROM open_finance_transactions WHERE id = ? AND user_id = ?", (row["id"], current_user_id),
    ).fetchone()
    if not fresh:
        return False
    source = row_to_dict(fresh)
    if item.get("recorded_snapshot"):
        if not snapshot_unchanged(conn, current_user_id, item):
            return False
    elif not untouched(conn, current_user_id, source):
        return False
    name, category_id, origin = category_decision(
        conn, current_user_id, source, kind_type, item.get("amount"), account_id,
    )
    if origin == "pluggy":
        fill_default_category(conn, current_user_id, item, table, target_id, kind_type, account_id, (name, category_id))
        return False
    if origin not in CONFIDENT_CATEGORY_SOURCES:
        return False
    review.clear(conn, current_user_id, table, target_id, (name, category_id))
    refresh_snapshots(conn, current_user_id, item["id"], table, target_id)
    if item.get("recorded_snapshot"):
        item["recorded_snapshot"] = _dump(target_snapshot(conn, current_user_id, table, target_id))
    return True


def born_on_default(conn, current_user_id, item, table, target_id, kind_type, account_id=None):
    """A linha esta na categoria padrao com que nasceu: nenhuma regra do dono
    casou com a descricao do aviso, e a categoria de agora e a padrao do tipo.
    (Quem chama ja sabe que esta intocada pelo snapshot.)"""
    current = review.current_category(conn, current_user_id, table, target_id)
    if current is None:
        return False
    default = inbox.suggest_category(conn, current_user_id, None, kind_type, item.get("amount"), account_id, rules=[])
    if tuple(current) != tuple(default):
        return False
    transaction_type = "INCOME" if kind_type == "INCOME" else "EXPENSE"
    rule = statement_import.first_matching_rule(
        import_rules_for_matching(conn, current_user_id), item.get("description") or "", transaction_type,
        item.get("amount"), account_id if kind_type != "CARD" else None,
    )
    return rule is None


def fill_default_category(conn, current_user_id, item, table, target_id, kind_type, account_id, category):
    """automation-prompt 1.1: a categoria da arvore da Pluggy entra numa linha
    que o aviso gravou na padrao ("Outros") e ninguem mexeu. A linha continua a
    revisar (a arvore e palpite largo); a auto-confirmacao a leva depois. Nunca
    numa compra com parcela paga; desfeita pelo dono, nao volta. Fica no
    registro das decisoes (auto_decisions). Devolve True se trocou."""
    if has_paid_installment(conn, current_user_id, table, target_id):
        return False
    if auto_decisions.was_undone(conn, current_user_id, auto_decisions.PLUGGY_CATEGORY, table, target_id):
        return False
    if not born_on_default(conn, current_user_id, item, table, target_id, kind_type, account_id):
        return False
    before = review.current_category(conn, current_user_id, table, target_id)
    if tuple(before) == tuple(category):
        return False
    review.set_category(conn, current_user_id, table, target_id, category)
    refresh_snapshots(conn, current_user_id, item["id"], table, target_id)
    if item.get("recorded_snapshot"):
        item["recorded_snapshot"] = _dump(target_snapshot(conn, current_user_id, table, target_id))
    auto_decisions.record(
        conn, current_user_id, auto_decisions.PLUGGY_CATEGORY, table, target_id,
        {"before": list(before), "after": list(category), "item_id": item["id"]},
    )
    return True


def reconcile_recorded(conn, current_user_id, row, item, entry_type, account_id, card_id):
    """A transacao da Pluggy e o movimento que uma notificacao ja gravou
    sozinha. Nunca vira um segundo lancamento:

    - intocado e o banco concorda: a transacao passa a ser a fonte do
      lancamento (origem OPEN_FINANCE, o snapshot), e o que o banco mudar
      depois corrige como no gravado pela Pluggy (apply_change/apply_vanish);
    - intocado e o banco diz outra data ou conta/cartao: o lancamento sai e o
      item volta a esperar com o que o banco diz; a passada da Pluggy logo
      depois do pull o grava de novo, a revisar;
    - editado pelo dono (ou uma transferencia): so liga (MATCHED); a
      Conferencia aponta o que nao bater. Tambem a compra com parcela ja paga
      que o banco data ou poe em outro cartao: a fatura paga e historia (037),
      refazer a compra a tiraria de la.

    "Intocado" e o snapshot (Fase 4): o "e meu" sem mudar nada nao conta como
    toque, e a revisao que saiu sozinha (settle_review) tambem nao.
    """
    table, target_id = item["target_table"], item["target_id"]
    if item["entry_type"] == "TRANSFER":
        follow_bank_side(conn, current_user_id, row, item, account_id)
    disagrees = bank_disagrees(item, row, entry_type, account_id, card_id)
    if (
        item["entry_type"] == "TRANSFER" or not notification_untouched(conn, current_user_id, item)
        or (disagrees and has_paid_installment(conn, current_user_id, table, target_id))
    ):
        _update_row(
            conn, current_user_id, row["id"], role="MATCHED", item_id=item["id"],
            target_table=table, target_id=target_id,
        )
        if item["entry_type"] == "TRANSFER":
            inbox.settle_transfer_review(conn, current_user_id, item["id"])
        return "matched"
    if disagrees and _follow_bank_in_place(conn, current_user_id, item, row, entry_type, account_id, card_id):
        item = inbox.item_dict(inbox.fetch_item(conn, current_user_id, item["id"]))
        disagrees = False
    if disagrees:
        _drop_target(conn, current_user_id, item)
        _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=item["id"], target_table=None, target_id=None)
        changes = {
            "state": inbox.PENDING, "target_table": None, "target_id": None, "decided_at": None,
            "auto_recorded_at": None, "recorded_snapshot": None, "occurred_at": row["occurred_at"] or row["date"],
            "client_key": row["dedup_key"],
            "guessed": [guess for guess in item.get("guessed") or [] if guess not in ("card", "account")],
        }
        if entry_type == "CARD":
            changes.update({"entry_type": "CARD", "card_id": card_id, "account_id": None})
        else:
            changes.update({"entry_type": entry_type, "account_id": account_id, "card_id": None})
        if changes["entry_type"] != item["entry_type"]:
            changes["category"], changes["category_id"] = category_for_row(
                conn, current_user_id, row, changes["entry_type"], item["amount"], changes["account_id"],
            )
        changes["needs"] = inbox.recompute_needs({**item, **changes})
        inbox.save_item(conn, current_user_id, item, changes)
        return "merged"
    _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=item["id"], target_table=table, target_id=target_id)
    if table == "transactions":
        conn.execute(
            "UPDATE transactions SET source_type = ?, source_id = ? WHERE id = ? AND user_id = ? AND source_type IS NULL",
            (OPEN_FINANCE_SOURCE_TYPE, row["pluggy_transaction_id"], target_id, current_user_id),
        )
    else:
        conn.execute(
            """
            UPDATE cc_expenses SET client_id = ?
            WHERE user_id = ? AND client_id = (SELECT client_id FROM cc_expenses WHERE id = ? AND user_id = ?)
            """,
            (row["dedup_key"], current_user_id, target_id, current_user_id),
        )
    mark_auto_recorded(conn, current_user_id, item["id"], table, target_id)
    settle_review(conn, current_user_id, item, row, entry_type, account_id)
    return "matched"


def _follow_bank_in_place(conn, current_user_id, item, row, entry_type, account_id, card_id):
    """B10 (dono, 2026-11-20): o lancamento intocado que o banco poe em outro
    dia (a compra das 23h50 que o banco lanca no D+1) ou noutra conta/cartao
    adivinhada muda NO LUGAR: a mesma id, o mesmo estado de revisao. So a troca
    de tipo (conta <-> cartao) refaz o lancamento. Devolve True se mudou."""
    if item["entry_type"] == "TRANSFER" or (entry_type == "CARD") != (item["entry_type"] == "CARD"):
        return False
    table, target_id = item["target_table"], item["target_id"]
    day = row["date"]
    occurred = row["occurred_at"] or day
    if table == "transactions":
        if item["entry_type"] != entry_type:
            return False
        current = conn.execute(
            "SELECT account_id FROM transactions WHERE id = ? AND user_id = ?", (target_id, current_user_id),
        ).fetchone()
        if not current:
            return False
        moved = current["account_id"] != account_id
        conn.execute(
            f"""
            UPDATE transactions SET date = ?, occurred_at = ?, account_id = ?{', card_id = NULL' if moved else ''}
            WHERE id = ? AND user_id = ?
            """,
            (day, occurred, account_id, target_id, current_user_id),
        )
        changes = {"occurred_at": occurred, "account_id": account_id}
        dropped = "account"
    elif table == "cc_expenses":
        first = conn.execute(
            "SELECT client_id, kind FROM cc_expenses WHERE id = ? AND user_id = ?", (target_id, current_user_id),
        ).fetchone()
        card = conn.execute(
            "SELECT * FROM credit_cards WHERE id = ? AND user_id = ?", (card_id, current_user_id),
        ).fetchone()
        if not first or not card or not first["client_id"]:
            return False
        lines = conn.execute(
            "SELECT id, installment_info FROM cc_expenses WHERE user_id = ? AND client_id = ?",
            (current_user_id, first["client_id"]),
        ).fetchall()
        lines = sorted(lines, key=lambda line: int(str(line["installment_info"] or "1/1").split("/")[0] or 1))
        if first["kind"] == "REFUND":
            invoices = [refund_invoice(conn, current_user_id, card, day)] * len(lines)
        else:
            invoices = purchase_invoices(conn, current_user_id, card, day, len(lines))
        for line, invoice in zip(lines, invoices):
            conn.execute(
                """
                UPDATE cc_expenses SET card_id = ?, purchase_date = ?, occurred_at = ?, invoice_month = ?,
                    invoice_year = ?
                WHERE id = ? AND user_id = ?
                """,
                (card_id, day, occurred, invoice["invoice_month"], invoice["invoice_year"], line["id"], current_user_id),
            )
        changes = {"occurred_at": occurred, "card_id": card_id}
        dropped = "card"
    else:
        return False
    changes["guessed"] = [guess for guess in item.get("guessed") or [] if guess != dropped]
    inbox.save_item(conn, current_user_id, item, changes)
    # O app mudou a linha, nao o dono: o snapshot passa a ser o de agora.
    refresh_snapshots(conn, current_user_id, item["id"], table, target_id)
    return True


def new_item_for_row(conn, current_user_id, row, account=None, rules=None):
    """Abre um item so desta transacao (tambem o "nao e a mesma" do split)."""
    row = row_to_dict(row) if not isinstance(row, dict) else row
    if account is None:
        account = fetch_account(conn, current_user_id, row["of_account_id"])
    entry_type = _entry_type(account, row["direction"])
    direction = row["direction"]
    account_id = account["account_id"] if entry_type != "CARD" else None
    card_id = account["card_id"] if entry_type == "CARD" else None
    cents = int(row["amount_cents"])
    amount = money.from_cents(cents)
    candidates = inbox.existing_rows(
        conn, current_user_id, entry_type=entry_type, direction=direction, cents=cents, date_text=row["date"],
        account_id=account_id, card_id=card_id, claimed_by=inbox.CLAIM_PLUGGY,
    )
    if is_spending_or_income(row):
        candidates = [
            entry for entry in candidates
            if entry["kind"] != "transfer" or _says_other_side(conn, current_user_id, row, account_id, entry["id"])
        ]
    installments = int(row["total_installments"] or 1) if entry_type == "CARD" and direction == "OUT" else 1
    values = {
        "reason": "several_candidates" if len(candidates) > 1 else ("possible_duplicate" if candidates else "new"),
        "entry_type": entry_type,
        "direction": direction,
        "amount": amount,
        "currency": row["currency"],
        "installments": installments,
        "occurred_at": row["occurred_at"],
        "description": display_name(
            row["description"], row.get("merchant_name"), row.get("counterparty"), row["movement"], direction,
        ),
        "account_id": account_id,
        "card_id": card_id,
        "transfer_account_id": None,
        "guessed": [],
        "candidates": candidates,
        "client_key": row["dedup_key"],
    }
    if entry_type == "CARD" and direction == "IN":
        # Estorno (033): a categoria "Estorno", e nunca a ocorrencia de uma
        # recorrencia de despesa.
        values["category"] = "Estorno"
        values["category_id"] = category_id_for_name(conn, current_user_id, "Estorno")
        values["recurring_off"] = 1
    elif entry_type != "CARD" and row["movement"] in ("TRANSFER", "SELF_TRANSFER"):
        hint = inbox.remembered_transfer(
            conn, current_user_id, account_id=account_id, direction=direction, description=row["description"],
        )
        to_global = global_account.destination_for_row(conn, current_user_id, row, account_id) is not None
        own = to_global or hint is not None or row["movement"] == "SELF_TRANSFER" or _is_self(conn, current_user_id, row)
        if own:
            # Para a conta global, o destino so entra com a ponta em dolar
            # (_place_cross_currency): ate la a transferencia espera.
            other = hint["transfer_account_id"] if hint and not to_global else None
            origin, destination = (account_id, other) if direction == "OUT" else (other, account_id)
            values.update({
                "entry_type": "TRANSFER",
                "direction": "OUT",
                "account_id": origin,
                "transfer_account_id": destination,
                "reason": "own_transfer" if values["reason"] == "new" else values["reason"],
                "description": inbox._transfer_description(conn, current_user_id, origin, destination, row["description"]),
            })
        elif (row["counterparty"] or row["counterparty_doc"]) and values["reason"] == "new":
            values["reason"] = "external_transfer"
    if (row["currency"] or "BRL") != "BRL" and account_id and (
        global_account.account_currency(conn, current_user_id, account_id) == row["currency"]
    ):
        # A conta global: o valor ja e o da conta, nada a converter.
        values["edited"] = ["amount"]
    if "category" not in values:
        values["category"], values["category_id"] = category_for_row(
            conn, current_user_id, row, values["entry_type"], amount, values["account_id"], rules,
        )
    values["needs"] = inbox.recompute_needs(values)
    item_id = inbox.insert_item(conn, current_user_id, values)
    _update_row(conn, current_user_id, row["id"], role="SOURCE", item_id=item_id, target_table=None, target_id=None)
    return item_id


def _first_active_category(conn, current_user_id, names, transaction_type):
    """(nome, id) do primeiro nome que o dono tem ativo, ou None."""
    for name in names:
        if expected_type(name) != transaction_type:
            continue
        category_id = category_id_for_name(conn, current_user_id, name)
        category = fetch_category(conn, current_user_id, category_id) if category_id else None
        if category and not category["archived_at"]:
            return name, category_id
    return None


CONFIDENT_CATEGORY_SOURCES = ("rule", "merchant", "cnae")


def category_decision(conn, current_user_id, row, entry_type, amount, account_id=None, rules=None):
    """(nome, id, de onde veio): a regra do dono (`rule`), a tabela de
    comerciantes (`merchant`), o CNAE (`cnae`), a categoria da Pluggy (`pluggy`),
    a padrao (`default`). Os tres primeiros dizem o que a compra e
    (CONFIDENT_CATEGORY_SOURCES); os outros sao palpites largos."""
    if entry_type == "TRANSFER":
        return inbox.TRANSFER_CATEGORY, None, "transfer"
    transaction_type = "INCOME" if entry_type == "INCOME" else "EXPENSE"
    if rules is None:
        rules = import_rules_for_matching(conn, current_user_id)
    merchant = row.get("merchant_name")
    named = display_name(row.get("description"))
    for text in dict.fromkeys(filter(None, (row.get("description"), merchant, named))):
        rule = statement_import.first_matching_rule(
            rules, text, transaction_type, amount, account_id if entry_type != "CARD" else None,
        )
        if rule:
            return rule["category"], rule["category_id"], "rule"
    if transaction_type == "EXPENSE":
        found = _first_active_category(
            conn, current_user_id, keyword_categories(merchant, row.get("counterparty"), named), transaction_type,
        )
        if found:
            return (*found, "merchant")
        found = _first_active_category(conn, current_user_id, cnae_categories(row.get("merchant_cnae")), transaction_type)
        if found:
            return (*found, "cnae")
    found = _first_active_category(
        conn, current_user_id, pluggy_category_names(row.get("pluggy_category_id")), transaction_type,
    )
    if found:
        return (*found, "pluggy")
    return (*inbox.suggest_category(conn, current_user_id, None, entry_type, amount, account_id, rules=[]), "default")


def category_for_row(conn, current_user_id, row, entry_type, amount, account_id=None, rules=None):
    """(nome, id) de category_decision()."""
    return category_decision(conn, current_user_id, row, entry_type, amount, account_id, rules)[:2]


# "Automatic investment" da Pluggy (03010000): a aplicacao automatica que o
# banco faz sozinho, como o texto de inbox.is_auto_invest().
AUTO_INVEST_CATEGORY_PREFIX = "0301"
FIXED_INCOME_CATEGORY_PREFIX = "0302"

# No caixa da corretora a Pluggy chama de "Same person transfer" tambem a
# compra e a venda de renda fixa, o IR e o IOF (BTG, 2026-10-28): so a
# transferencia de verdade e aporte/resgate; o resto e da carteira.
BROKER_TRANSFER_TEXT = re.compile(r"\b(transferencia|pix|ted|doc|tef)\b")
SOLD_INVESTMENT_TEXT = re.compile(r"\bvend")


def mark_bank_investments(conn, current_user_id):
    """Aplicacao e resgate num fundo do banco (Pluggy 03020000, RF High, Tesouro
    Reserva): saiu ou voltou do saldo como aporte/resgate, nunca despesa ou receita.
    Nao ha o que revisar. Idempotente: roda depois de gravar o pull."""
    conn.execute(
        f"""
        UPDATE transactions SET source_type = ?, needs_review = 0
        WHERE user_id = ? AND source_type = ? AND type IN ('EXPENSE', 'INCOME')
          AND id IN (
              SELECT o.target_id FROM open_finance_transactions o
              WHERE o.user_id = ? AND o.target_table = 'transactions' AND o.role <> 'REMOVED'
                AND o.pluggy_category_id LIKE '{FIXED_INCOME_CATEGORY_PREFIX}%'
          )
          AND NOT EXISTS (
              SELECT 1 FROM accounts a WHERE a.id = transactions.account_id AND a.type = 'BROKERAGE'
          )
        """,
        (BANK_INVESTMENT_SOURCE_TYPE, current_user_id, OPEN_FINANCE_SOURCE_TYPE, current_user_id),
    )


PORTABILITY_DAYS = 3


def is_portability_out(row):
    return row["direction"] == "OUT" and bool(PORTABILITY_TEXT.search(inbox.normalized(row["description"]).upper()))


LIVE_ROLES = ("SOURCE", "UNMAPPED", "MATCHED", "PAIRED")


def _portability_partner(conn, current_user_id, row):
    """A outra ponta da portabilidade, na mesma conta: direcao oposta, mesmo
    valor, ate PORTABILITY_DAYS dias, a de data mais proxima; do lado do
    debito, so o que diz "PORTABILIDADE" (viva ou ja COVERED); do lado do
    credito, so a viva. Nunca a que outro repasse ja levou (apontada)."""
    day = date.fromisoformat(str(row["date"])[:10])
    # Do lado do debito, so a entrada viva; COVERED ali e a aplicacao automatica.
    roles = LIVE_ROLES if row["direction"] == "OUT" else (*LIVE_ROLES, "COVERED")
    marks = ", ".join("?" for _ in roles)
    candidates = conn.execute(
        f"""
        SELECT * FROM open_finance_transactions
        WHERE user_id = ? AND of_account_id = ? AND id <> ? AND direction <> ? AND amount_cents = ?
          AND date BETWEEN ? AND ? AND role IN ({marks}) AND conflict IS NULL
        ORDER BY date, created_at, id
        """,
        (current_user_id, row["of_account_id"], row["id"], row["direction"], int(row["amount_cents"]),
         (day - timedelta(days=PORTABILITY_DAYS)).isoformat(), (day + timedelta(days=PORTABILITY_DAYS)).isoformat(),
         *roles),
    ).fetchall()
    candidates = [row_to_dict(entry) for entry in candidates]
    if row["direction"] == "IN":
        candidates = [
            entry for entry in candidates
            if is_portability_out(entry) and not (
                entry["role"] == "COVERED" and _portability_out_taken(conn, current_user_id, entry, row["id"])
            )
        ]
    if not candidates:
        return None
    return min(candidates, key=lambda entry: abs((date.fromisoformat(str(entry["date"])[:10]) - day).days))


def _portability_out_taken(conn, current_user_id, out_row, except_id):
    """O repasse "PORTABILIDADE" ja COVERED ja anulou um credito: outra entrada
    COVERED da conta, do mesmo valor, ate PORTABILITY_DAYS dias dele, que nao e
    a aplicacao automatica (a unica outra entrada COVERED de uma conta). Sem
    isso, uma segunda entrada do mesmo valor (o dono devolvendo o dinheiro) era
    engolida pelo mesmo repasse (bug hunt 2026-12-08)."""
    day = date.fromisoformat(str(out_row["date"])[:10])
    rows = conn.execute(
        """
        SELECT * FROM open_finance_transactions
        WHERE user_id = ? AND of_account_id = ? AND id NOT IN (?, ?) AND direction = 'IN' AND amount_cents = ?
          AND date BETWEEN ? AND ? AND role = 'COVERED'
        """,
        (current_user_id, out_row["of_account_id"], out_row["id"], except_id, int(out_row["amount_cents"]),
         (day - timedelta(days=PORTABILITY_DAYS)).isoformat(), (day + timedelta(days=PORTABILITY_DAYS)).isoformat()),
    ).fetchall()
    return any(not is_auto_invest_row(row_to_dict(entry)) for entry in rows)


def _cancelled_by_portability(conn, current_user_id, row):
    """The touched side that `portability_pass_through()` flagged: the opposite
    COVERED side of the same amount is in this account, up to PORTABILITY_DAYS away."""
    day = date.fromisoformat(str(row["date"])[:10])
    rows = conn.execute(
        """
        SELECT * FROM open_finance_transactions
        WHERE user_id = ? AND of_account_id = ? AND direction <> ? AND amount_cents = ?
          AND date BETWEEN ? AND ? AND role = 'COVERED'
        """,
        (current_user_id, row["of_account_id"], row["direction"], int(row["amount_cents"]),
         (day - timedelta(days=PORTABILITY_DAYS)).isoformat(), (day + timedelta(days=PORTABILITY_DAYS)).isoformat()),
    ).fetchall()
    if row["direction"] == "IN":
        return any(is_portability_out(entry) for entry in rows)
    return is_portability_out(row) and any(not is_auto_invest_row(entry) for entry in rows)


def portability_pass_through(conn, current_user_id, row):
    """A portabilidade de salario (dono, 2026-11-30: o Itau recebe a folha e
    repassa no mesmo dia ao BTG). Na conta de origem, o credito do salario e o
    debito "PORTABILIDADE" do mesmo valor se anulam: os dois ficam COVERED, como
    a aplicacao automatica, e a receita e a do banco de destino (que chega por
    la). A ponta que chegou antes e ja tinha sido gravada sai (vanish_rows: a
    intocada sai, a mexida fica apontada e a prova do saldo a tira). True se
    `row` e uma das pontas."""
    if row["direction"] == "OUT" and not is_portability_out(row):
        return False
    partner = _portability_partner(conn, current_user_id, row)
    if partner is None:
        return False
    if partner["role"] in LIVE_ROLES:
        vanish_rows(conn, current_user_id, [partner], {row["pluggy_transaction_id"]})
        left = row_to_dict(_by_id(conn, current_user_id, partner["id"]))
        if left["role"] == "REMOVED":
            _update_row(conn, current_user_id, partner["id"], role="COVERED", item_id=None,
                        target_table=None, target_id=None)
        elif left["target_id"] and left["conflict"] is None:
            # O lancamento que o dono aprovou no Aprovar: fica, apontado como o mexido.
            _flag(conn, current_user_id, left, "vanished")
    _update_row(conn, current_user_id, row["id"], role="COVERED", item_id=None)
    return True


def _gone_again(conn, current_user_id, row):
    """O pull anterior desta conexao tambem ja nao tinha trazido a transacao."""
    item = _of_item(conn, current_user_id, row)
    return bool(item) and bool(item["last_sync_at"]) and str(row["last_seen_at"] or "") < item["last_sync_at"]


def release_portability(conn, current_user_id, row, seen_ids):
    """Um lado da portabilidade sumiu do banco de vez (o repasse cancelado, o
    dinheiro que ficou na conta): o outro lado, que o banco ainda lista, volta a
    ser um movimento. Sem isto o salario ficava COVERED, sem registro nenhum.
    So no segundo pull seguido sem ele: a pendente que liquida com outra id pode
    faltar num pull, e a sucessora toma o lugar dela (hand_over). Se ele voltar,
    os dois se anulam de novo (portability_pass_through)."""
    if _gone_again(conn, current_user_id, row) and free_portability_partner(conn, current_user_id, row, seen_ids):
        _update_row(conn, current_user_id, row["id"], role="REMOVED")


def free_portability_partner(conn, current_user_id, row, seen_ids=None):
    """O lado que se anulava com `row` volta a ser um movimento, se o banco ainda o
    lista (`seen_ids`; sem ele, o pull anterior o trouxe). True se achou."""
    day = date.fromisoformat(str(row["date"])[:10])
    others = [
        row_to_dict(entry) for entry in conn.execute(
            """
            SELECT * FROM open_finance_transactions
            WHERE user_id = ? AND of_account_id = ? AND direction <> ? AND amount_cents = ? AND date BETWEEN ? AND ?
              AND role <> 'REMOVED' AND (role = 'COVERED' OR conflict = 'vanished')
            ORDER BY date, created_at, id
            """,
            (current_user_id, row["of_account_id"], row["direction"], int(row["amount_cents"]),
             (day - timedelta(days=PORTABILITY_DAYS)).isoformat(), (day + timedelta(days=PORTABILITY_DAYS)).isoformat()),
        ).fetchall()
    ]
    others = [
        entry for entry in others
        if _portability_side(entry) and (
            entry["pluggy_transaction_id"] in seen_ids if seen_ids is not None else not _gone_again(conn, current_user_id, entry)
        )
    ]
    if not others:
        return False
    other = min(others, key=lambda entry: inbox._date_gap(entry["date"], row["date"]))
    # Fora da conta antes de repor o outro: senao os dois se anulavam de novo.
    conn.execute(
        "UPDATE open_finance_transactions SET role = 'REMOVED' WHERE id = ? AND user_id = ? AND role = 'COVERED'"
        " AND amount_cents = ?",
        (row["id"], current_user_id, int(row["amount_cents"])),
    )
    if other["role"] != "COVERED":
        # O dono tinha mexido no lancamento: ele ficou, so apontado.
        _update_row(conn, current_user_id, other["id"], conflict=None, conflict_amount_cents=None, conflict_at=None)
        return True
    _update_row(conn, current_user_id, other["id"], role="UNMAPPED")
    other["role"] = "UNMAPPED"
    place(conn, current_user_id, other, fetch_account(conn, current_user_id, other["of_account_id"]))
    return True


def is_auto_invest_row(row):
    return inbox.is_auto_invest(row["description"]) or str(row["pluggy_category_id"] or "").startswith(
        AUTO_INVEST_CATEGORY_PREFIX
    )


def is_broker_transfer(row):
    """Uma linha do caixa da corretora que e transferencia com o dono."""
    return row["movement"] in ("TRANSFER", "SELF_TRANSFER") and bool(
        BROKER_TRANSFER_TEXT.search(inbox.normalized(row["description"]))
    )


def is_brokerage(conn, current_user_id, account_id):
    if not account_id:
        return False
    row = conn.execute(
        "SELECT type FROM accounts WHERE id = ? AND user_id = ?", (account_id, current_user_id),
    ).fetchone()
    return bool(row) and row["type"] == "BROKERAGE"


def invoice_payment_link(conn, current_user_id, row, account):
    """O pagamento de fatura que o app ja tem para esta saida do banco (o
    pay-invoice ou o debito automatico, na conta mapeada, mesmo valor, ate
    INVOICE_PAYMENT_LINK_DAYS dias) e que nenhuma outra transacao explica (a que
    sumiu do banco nao explica mais nada).
    No banco que arredonda (inbox.ROUNDS_UP_ISSUERS), o valor que arredonda
    para o do banco tambem."""
    if row["direction"] != "OUT" or not account["account_id"]:
        return None
    kinds = sorted(INVOICE_PAYMENT_SOURCE_TYPES)
    cents = int(row["amount_cents"])
    lowest = cents - 99 if inbox.open_finance_rounds_up(conn, current_user_id, account["id"]) and cents % 100 == 0 else cents
    found = conn.execute(
        f"""
        SELECT t.id, t.date, CAST(ROUND(t.amount * 100) AS INTEGER) AS cents FROM transactions t
        WHERE t.user_id = ? AND t.account_id = ? AND t.source_type IN ({', '.join('?' for _ in kinds)})
          AND CAST(ROUND(t.amount * 100) AS INTEGER) BETWEEN ? AND ? AND t.date BETWEEN ? AND ?
          AND NOT EXISTS (
              SELECT 1 FROM open_finance_transactions o
              WHERE o.user_id = t.user_id AND o.target_table = 'transactions' AND o.target_id = t.id
                AND o.id <> ? AND o.role <> 'REMOVED' AND COALESCE(o.conflict, '') <> 'vanished'
          )
        """,
        (
            current_user_id, account["account_id"], *kinds, lowest, cents,
            inbox._shift(row["date"], -INVOICE_PAYMENT_LINK_DAYS), inbox._shift(row["date"], INVOICE_PAYMENT_LINK_DAYS),
            row["id"],
        ),
    ).fetchall()
    found = sorted(
        found,
        key=lambda entry: (entry["cents"] != cents, inbox._date_gap(entry["date"], row["date"]), entry["date"], entry["id"]),
    )
    return found[0]["id"] if found else None


def _is_self(conn, current_user_id, row):
    """O outro lado e o proprio dono, aprendido no Aprovar (031): pelo
    documento quando a Pluggy o da; pelo nome so sem documento."""
    if row["counterparty_doc"]:
        return inbox.fetch_hint(conn, current_user_id, inbox.SELF_DOC_PREFIX + row["counterparty_doc"]) is not None
    name = inbox.normalized(row["counterparty"])
    return bool(name) and inbox.fetch_hint(conn, current_user_id, inbox.SELF_NAME_PREFIX + name) is not None


def vanish(conn, current_user_id, row, reason="vanished"):
    """A transacao sumiu da Pluggy (ou mudou de valor) antes da aprovacao: a
    linha sai e, sem outra fonte viva, o item tambem (REMOVED) — o mesmo que o
    Aprovar faz com a compra que o banco negou. Um item ja decidido fica."""
    item_id = row.get("item_id")
    if item_id and not _item_pending(conn, current_user_id, row):
        return False
    _update_row(conn, current_user_id, row["id"], role="REMOVED")
    if not item_id:
        return True
    item_row = inbox.fetch_item(conn, current_user_id, item_id)
    if item_row and item_row["state"] == inbox.PENDING and not inbox._has_detection_source(conn, current_user_id, item_id):
        inbox.save_item(
            conn, current_user_id, inbox.item_dict(item_row),
            {"state": inbox.REMOVED, "reason": reason, "decided_at": utc_timestamp()},
        )
    elif item_row and item_row["state"] == inbox.PENDING:
        # A transferencia que esperava com as duas pontas: a que ficou nao prova
        # que o dinheiro saiu da outra conta.
        inbox.back_to_one_side(conn, current_user_id, inbox.item_dict(item_row), reason="new")
    return True


def _broker_line(row):
    return row["role"] == "MATCHED" and str(row.get("target_id") or "").startswith(broker_statement.ID_PREFIX)


SUCCESSION_ONLY_ROLES = ("COVERED", "INVOICE_PAYMENT")


def missing_rows(conn, current_user_id, account, seen_ids, date_from, date_to):
    """As transacoes vivas desta conta na janela do pull que a Pluggy nao
    devolveu (sem gravar nada): SOURCE e UNMAPPED, MATCHED e PAIRED (que antes
    ficavam vivas para sempre, a raiz do defeito A) e a linha do caixa da
    corretora. So para a sucessao (SUCCESSION_ONLY_ROLES, `vanish_rows()` nunca
    as tira): o pagamento de fatura, que liquida com outra id e virava um segundo
    pagamento, e as duas pontas COVERED de uma portabilidade (a que some de vez
    devolve a outra, release_portability). Fora: o resto do COVERED."""
    rows = conn.execute(
        """
        SELECT * FROM open_finance_transactions
        WHERE user_id = ? AND of_account_id = ? AND date BETWEEN ? AND ?
          AND role IN ('SOURCE', 'UNMAPPED', 'MATCHED', 'PAIRED', 'COVERED', 'INVOICE_PAYMENT')
        ORDER BY date, created_at, id
        """,
        (current_user_id, account["id"], date_from, date_to),
    ).fetchall()
    broker = account["type"] == "BANK" and is_brokerage(conn, current_user_id, account["account_id"])
    return [
        row_to_dict(row) for row in rows
        if row["pluggy_transaction_id"] not in seen_ids
        and (row["role"] != "COVERED" or (account["type"] == "BANK" and not broker and _portability_side(row)))
        # O pagamento que sumiu e o dono desfez: outro que chegue e um novo.
        and not (row["conflict"] == "vanished" and _undone_payment(conn, current_user_id, row))
    ]


def _portability_side(row):
    """A COVERED row of a bank account that a salary portability cancelled: the
    debit says so; the credit is the only covered one that is not auto invest."""
    return is_portability_out(row) if row["direction"] == "OUT" else not is_auto_invest_row(row)


def _may_continue(old, tx):
    """What may continue a row that is only here for the succession: an invoice
    payment, another one; a COVERED portability side, another portability debit or
    the same credit by its text. Any other movement of the same amount is a real
    one, never swallowed. The other roles follow the usual rule."""
    if old["role"] == "INVOICE_PAYMENT":
        return tx["movement"] == "INVOICE_PAYMENT"
    if old["role"] != "COVERED":
        return True
    if old["direction"] == "OUT":
        return is_portability_out(tx)
    return plain_text(old["description"] or "") == plain_text(tx["description"] or "")


def vanish_rows(conn, current_user_id, rows, seen_ids):
    """Some o que ficou de `missing_rows()` sem sucessora. Um pull que voltou
    vazio (`seen_ids` vazio) nao some nada gravado: pode ser a Pluggy, nao o
    banco. Devolve quantas sairam."""
    count = 0
    for row in rows:
        fresh = _by_id(conn, current_user_id, row["id"])
        if fresh is None or fresh["role"] == "REMOVED":
            continue
        row = row_to_dict(fresh)
        if row["role"] == "COVERED" and seen_ids:
            release_portability(conn, current_user_id, row, seen_ids)
        if row["role"] == "INVOICE_PAYMENT" and seen_ids:
            flag_gone_payment(conn, current_user_id, row)
        if row["role"] in SUCCESSION_ONLY_ROLES:
            continue
        if _broker_line(row):
            if seen_ids:
                broker_statement.remove_line(conn, current_user_id, row)
                _update_row(conn, current_user_id, row["id"], role="REMOVED", target_table=None, target_id=None)
                count += 1
            continue
        if row["role"] in ("MATCHED", "PAIRED"):
            # So ligada (o lancamento e de outra fonte): sem sucessora, a ligacao
            # deixa de valer, e a Conferencia mostra.
            if seen_ids and row.get("conflict") != "vanished":
                _flag(conn, current_user_id, row, "vanished")
            continue
        if row["auto_recorded_at"] and not _item_pending(conn, current_user_id, row):
            if seen_ids and apply_vanish(conn, current_user_id, row) == "removed":
                count += 1
            continue
        if vanish(conn, current_user_id, row):
            count += 1
    return count


def retract_unreal(conn, current_user_id, account, future_ids, seen_ids):
    """O que ainda nao e movimento (STATUS_NOT_YET_REAL: o lancamento futuro, o
    credito pendente) e um pull antigo ja trouxe:
    o gravado sozinho e intocado sai, o que espera no Aprovar sai dele, como
    uma transacao que sumiu (vanish_rows). O que ja esta ligado a um lancamento
    do dono (MATCHED, PAIRED) fica: nada foi contado duas vezes. Quando a data
    chegar, a mesma id volta (place() de novo) ou a liquidada a sucede.
    Devolve quantas sairam."""
    if not future_ids:
        return 0
    marks = ", ".join("?" for _ in future_ids)
    rows = conn.execute(
        f"""
        SELECT * FROM open_finance_transactions
        WHERE user_id = ? AND of_account_id = ? AND role IN ('SOURCE', 'UNMAPPED')
          AND pluggy_transaction_id IN ({marks})
        ORDER BY date, created_at, id
        """,
        (current_user_id, account["id"], *sorted(future_ids)),
    ).fetchall()
    return vanish_rows(conn, current_user_id, [row_to_dict(row) for row in rows], seen_ids or set(future_ids))


def vanish_missing(conn, current_user_id, account, seen_ids, date_from, date_to):
    """Depois de um pull de [date_from, date_to], sem sucessao: o que a Pluggy
    nao devolveu mais nessa janela, sumiu (vanish_rows)."""
    return vanish_rows(
        conn, current_user_id, missing_rows(conn, current_user_id, account, seen_ids, date_from, date_to), seen_ids,
    )


# ---------------------------------------------------------------------------
# Sucessao: a pendente que liquida com outra id
# ---------------------------------------------------------------------------

SUCCESSION_DAYS = 3


def _same_amount(old_cents, new_cents, rounds_up):
    old_cents, new_cents = int(old_cents), int(new_cents)
    if old_cents == new_cents:
        return True
    return rounds_up and (inbox.rounded_up(old_cents, new_cents) or inbox.rounded_up(new_cents, old_cents))


def successor_for(conn, current_user_id, account, tx, missing, pulled=None):
    """A transacao sumida deste pull que `tx` (id nova) continua: mesma conta e
    direcao, mesmo valor (ou o arredondado do BB), mesma parcela, ate
    SUCCESSION_DAYS dias. Uma por uma: a escolhida sai de `missing`. Empate: a
    mesma descricao, a data mais perto, a mais antiga."""
    if not missing:
        return None
    rounds_up = inbox.open_finance_rounds_up(conn, current_user_id, account["id"])
    found = [
        row for row in missing
        if row["of_account_id"] == account["id"] and row["direction"] == tx["direction"]
        and not _broker_line(row)
        and _may_continue(row, tx)
        and _same_amount(row["amount_cents"], tx["amount_cents"], rounds_up)
        and (
            (
                (row["installment_number"] or 1) == (tx["installment_number"] or 1)
                and (row["total_installments"] or 1) == (tx["total_installments"] or 1)
            )
            or _split_into_installments(account, row, tx)
        )
        and inbox._date_gap(row["date"], tx["date"]) <= SUCCESSION_DAYS
    ]
    if not found:
        return _near_successor(conn, current_user_id, account, tx, missing, pulled)
    wanted = plain_text(tx["description"] or "")
    best = sorted(found, key=lambda row: (
        plain_text(row["description"] or "") != wanted, inbox._date_gap(row["date"], tx["date"]),
        row["created_at"] or "", row["id"],
    ))[0]
    missing.remove(best)
    return best


def _split_into_installments(account, old, tx):
    """B8 (2026-11-20): a compra pendente que o banco listou 1/1 pelo total e
    liquidou parcelada com outra id (a 1a parcela traz o total, `amount_cents`):
    no cartao, mesma loja, a sumida 1/1 e a nova 1/n."""
    if account["type"] != "CREDIT" or old["direction"] != "OUT":
        return False
    if (old["total_installments"] or 1) != 1 or (tx["total_installments"] or 1) <= 1:
        return False
    if (tx["installment_number"] or 1) != 1:
        return False
    if plain_text(old["description"] or "") == plain_text(tx["description"] or ""):
        return True
    return any(
        inbox.merchant_agrees(name, tx.get("merchant_name"), tx.get("description"))
        for name in (old.get("merchant_name"), old.get("description")) if name
    )


def _purchase_like(row):
    return (
        not row.get("movement") and row["direction"] == "OUT"
        and (row.get("total_installments") or 1) == 1 and (row.get("installment_number") or 1) == 1
    )


def _near_twin(old, tx):
    """A sumida e a nova sao a mesma compra com outro valor (a gorjeta, a
    pre-autorizacao que fechou): compras a vista, mesma loja, na faixa, ate
    SUCCESSION_DAYS dias."""
    if not (_purchase_like(old) and _purchase_like(tx)) or old["direction"] != tx["direction"]:
        return False
    if inbox._date_gap(old["date"], tx["date"]) > SUCCESSION_DAYS:
        return False
    international = bool(old.get("original_currency") or tx.get("original_currency"))
    if not inbox.near_amount(old["amount_cents"], tx["amount_cents"], international):
        return False
    return any(
        inbox.merchant_agrees(name, tx.get("merchant_name"), tx.get("description"))
        for name in (old.get("merchant_name"), old.get("description")) if name
    )


def _near_successor(conn, current_user_id, account, tx, missing, pulled):
    """Sem sucessora exata: a unica sumida que e a mesma compra com outro valor,
    e a nova a unica deste pull para ela (um de cada lado)."""
    found = [
        row for row in missing
        if row["of_account_id"] == account["id"] and row["role"] not in SUCCESSION_ONLY_ROLES and not _broker_line(row)
        and _near_twin(row, tx)
    ]
    if len(found) != 1:
        return None
    old = found[0]
    rivals = [
        other for other in (pulled or [])
        if other["dedup_key"] != tx["dedup_key"] and _near_twin(old, other)
    ]
    if rivals:
        return None
    missing.remove(old)
    return old


def follow_bank_amount(conn, current_user_id, item, bank_cents, snapshot_text=None):
    """O banco lancou a mesma compra com outro valor: o valor do
    banco entra no lancamento, revisado ou com outra categoria, salvo se o dono
    digitou o valor (o de agora nao e o com que ele nasceu). Na compra no cartao,
    so a de uma linha em aberto. Devolve True se o lancamento esta no valor do
    banco; False se o dono manda (so ligar, e a Conferencia aponta)."""
    table, target_id = item.get("target_table"), item.get("target_id")
    if not table or not target_id:
        return False
    recorded = snapshot_amount_cents(snapshot_text or item.get("recorded_snapshot"), table)
    if table == "transactions":
        current = conn.execute(
            "SELECT amount FROM transactions WHERE id = ? AND user_id = ?", (target_id, current_user_id),
        ).fetchone()
        rows = [current] if current else []
    else:
        rows = conn.execute(
            """
            SELECT id, amount, status FROM cc_expenses
            WHERE user_id = ? AND client_id = (SELECT client_id FROM cc_expenses WHERE id = ? AND user_id = ?)
            """,
            (current_user_id, target_id, current_user_id),
        ).fetchall()
        if len(rows) != 1 or rows[0]["status"] != "OPEN":
            return False
    if not rows or recorded is None or money.to_cents(rows[0]["amount"]) != int(recorded):
        return False
    if int(recorded) == int(bank_cents):
        return True
    amount = money.from_cents(bank_cents)
    if table == "transactions":
        conn.execute("UPDATE transactions SET amount = ? WHERE id = ? AND user_id = ?", (amount, target_id, current_user_id))
    else:
        conn.execute("UPDATE cc_expenses SET amount = ? WHERE id = ? AND user_id = ?", (amount, rows[0]["id"], current_user_id))
    inbox.save_item(conn, current_user_id, item, {"amount": amount})
    refresh_snapshots(conn, current_user_id, item["id"], table, target_id)
    item["recorded_snapshot"] = _dump(target_snapshot(conn, current_user_id, table, target_id))
    return True


def entry_cents(conn, current_user_id, row, tx):
    """The amount of `tx` in the currency of its entry. A bank that sends no
    `amountInAccountCurrency` leaves the row in dollars and the entry was recorded
    in reais by the day's PTAX (open_finance_auto.in_reais_now): a later amount
    takes the same road, never the dollar number as reais. None without a stored
    PTAX."""
    currency = str(tx["currency"] or fx.BASE_CURRENCY).upper()
    cents = int(tx["amount_cents"])
    if currency == fx.BASE_CURRENCY:
        return cents
    account = fetch_account(conn, current_user_id, row["of_account_id"])
    if account and global_account.account_currency(conn, current_user_id, account["account_id"]) == currency:
        return cents
    try:
        rate = fx.rate_on(conn, current_user_id, currency, tx["date"], fetch=False)
    except fx.FxUnavailable:
        return None
    return money.to_cents(money.rounded_money(Decimal(cents) / 100 * Decimal(str(rate))))


def follow_after_succession(conn, current_user_id, row, tx):
    """A sucessora tem outro valor (sucessao aproximada): o lancamento segue o
    banco pela regra de follow_bank_amount(); o dono digitou, `conflict`."""
    row = row_to_dict(row)
    if not row.get("item_id"):
        return
    item_row = inbox.fetch_item(conn, current_user_id, row["item_id"])
    if not item_row:
        return
    item = inbox.item_dict(item_row)
    if item["state"] == inbox.PENDING:
        inbox.save_item(conn, current_user_id, item, {"amount": money.from_cents(tx["amount_cents"])})
        return
    cents = entry_cents(conn, current_user_id, row, tx)
    if cents is None or not follow_bank_amount(conn, current_user_id, item, cents, row.get("recorded_snapshot")):
        _flag(conn, current_user_id, row, "changed", tx["amount_cents"])


# ---------------------------------------------------------------------------
# O par aproximado no pull
# ---------------------------------------------------------------------------

def pending_pluggy_items(conn, current_user_id):
    """Os itens pendentes que a Pluggy alimenta (para saber os novos do pull)."""
    return {
        row["id"] for row in conn.execute(
            """
            SELECT DISTINCT i.id FROM inbox_items i
            JOIN open_finance_transactions o ON o.item_id = i.id AND o.user_id = i.user_id AND o.role = 'SOURCE'
            WHERE i.user_id = ? AND i.state = 'PENDING'
            """,
            (current_user_id,),
        ).fetchall()
    }


def near_match_pass(conn, current_user_id, before):
    """Depois do ingest do pull e antes de gravar (record_pending): as compras
    da Pluggy que abriram item novo neste pull, sem par exato, procuram a
    notificacao da mesma compra com outro valor. So o par unico de cada lado.
    `before`: pending_pluggy_items() de antes do pull. Devolve quantos juntou."""
    leftovers = []
    for item_id in sorted(pending_pluggy_items(conn, current_user_id) - before):
        if inbox._has_notification_source(conn, current_user_id, item_id):
            continue
        sources = inbox.open_finance_sources(conn, current_user_id, item_id, roles=(inbox.SOURCE,))
        if len(sources) != 1:
            continue
        leftovers.append(row_to_dict(sources[0]))
    pairs = {row["id"]: inbox.near_notification_items(conn, current_user_id, row) for row in leftovers}
    wanted = {}
    for found in pairs.values():
        for item_row in found:
            wanted[item_row["id"]] = wanted.get(item_row["id"], 0) + 1
    joined = 0
    for row in leftovers:
        found = pairs[row["id"]]
        if len(found) != 1 or wanted[found[0]["id"]] != 1:
            continue
        near_join(conn, current_user_id, row, found[0])
        joined += 1
    return joined


def late_near_pass(conn, current_user_id, today_text):
    """O par aproximado que so ficou unico depois: duas compras na mesma loja,
    de valores perto, avisadas antes de o banco listar qualquer uma (duas
    recargas no exterior). A primeira linha do banco tinha dois avisos possiveis
    e gravou sozinha; quando a segunda acha o aviso dela, sobram um aviso gravado
    sem linha do banco e uma linha do banco gravada sem aviso: a mesma compra em
    duas linhas (no cartao nem o saldo desfaz). Aqui elas se juntam, pela mesma
    regra do par unico de cada lado: o lancamento que a Pluggy gravou sai, so se
    intocado, dela e sem parcela paga, e a transacao entra no item do aviso
    (near_join). Depois de near_match_pass(), antes de gravar. Devolve quantos."""
    first = inbox._shift(today_text, -(inbox.late_posting_days() + inbox.OPEN_FINANCE_LATE_POST_DAYS))
    rows = [row_to_dict(row) for row in conn.execute(
        """
        SELECT o.* FROM open_finance_transactions o
        JOIN inbox_items i ON i.id = o.item_id AND i.user_id = o.user_id
        WHERE o.user_id = ? AND o.role = 'SOURCE' AND o.auto_recorded_at IS NOT NULL AND o.direction = 'OUT'
          AND o.date >= ? AND o.target_id IS NOT NULL AND o.conflict IS NULL AND i.state = 'APPROVED'
          AND NOT EXISTS (SELECT 1 FROM notify_detections d WHERE d.user_id = o.user_id AND d.item_id = o.item_id)
          AND NOT EXISTS (SELECT 1 FROM open_finance_transactions p
                          WHERE p.user_id = o.user_id AND p.item_id = o.item_id AND p.id <> o.id AND p.role <> 'REMOVED')
        ORDER BY o.date, o.id
        """,
        (current_user_id, first),
    ).fetchall()]
    pairs = {}
    for row in rows:
        if not inbox.near_row_ok(conn, current_user_id, row):
            continue
        found = inbox.near_notification_items(conn, current_user_id, row)
        if found:
            pairs[row["id"]] = (row, found)
    wanted = {}
    for _row, found in pairs.values():
        for item_row in found:
            wanted[item_row["id"]] = wanted.get(item_row["id"], 0) + 1
    joined = 0
    for row, found in pairs.values():
        if len(found) != 1 or wanted[found[0]["id"]] != 1:
            continue
        notification_row = found[0]
        if notification_row["state"] not in inbox.RECORDED_STATES or not notification_row["target_id"]:
            continue
        if not (untouched(conn, current_user_id, row) and own_target(conn, current_user_id, row)):
            continue
        if has_paid_installment(conn, current_user_id, row["target_table"], row["target_id"]):
            continue
        _release_recorded_row(conn, current_user_id, row)
        near_join(conn, current_user_id, row_to_dict(_by_id(conn, current_user_id, row["id"])), notification_row)
        joined += 1
    return joined


def _release_recorded_row(conn, current_user_id, row):
    """O lancamento que esta transacao gravou sozinha sai (intocado e dela: quem
    chama conferiu) e o item dela fecha; a transacao fica livre para outro item."""
    conn.execute(
        "DELETE FROM recurring_settlements WHERE user_id = ? AND target_table = ? AND target_id = ?",
        (current_user_id, row["target_table"], row["target_id"]),
    )
    if row["target_table"] == "transactions":
        conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (row["target_id"], current_user_id))
    else:
        conn.execute("DELETE FROM cc_expenses WHERE user_id = ? AND client_id = ?", (current_user_id, row["dedup_key"]))
    item_row = inbox.fetch_item(conn, current_user_id, row["item_id"])
    if item_row:
        inbox.save_item(
            conn, current_user_id, inbox.item_dict(item_row),
            {"state": inbox.REMOVED, "reason": "near_match", "target_table": None, "target_id": None,
             "decided_at": utc_timestamp()},
        )
    _update_row(
        conn, current_user_id, row["id"], role="UNMAPPED", item_id=None, target_table=None, target_id=None,
        auto_recorded_at=None, recorded_snapshot=None,
    )


def near_join(conn, current_user_id, row, notification_row):
    """A transacao da Pluggy e a compra que a notificacao trouxe com outro
    valor: o item da Pluggy sai (REMOVED, near_match), a transacao entra no da
    notificacao e o valor do banco fica, salvo o que o dono digitou."""
    entry_type, account_id, card_id = inbox.row_target(conn, current_user_id, row)
    own_item = row.get("item_id")
    if own_item:
        own = inbox.fetch_item(conn, current_user_id, own_item)
        if own and own["state"] == inbox.PENDING:
            inbox.save_item(conn, current_user_id, inbox.item_dict(own), {
                "state": inbox.REMOVED, "reason": "near_match", "decided_at": utc_timestamp(),
            })
    item = inbox.item_dict(notification_row)
    bank_cents = int(row["amount_cents"])
    if item["state"] == inbox.PENDING:
        inbox.save_item(conn, current_user_id, item, {"amount": money.from_cents(bank_cents)})
        return _join_item(conn, current_user_id, row, item, entry_type, account_id, card_id)
    if item["state"] == inbox.DENIED:
        return _join_item(conn, current_user_id, row, item, entry_type, account_id, card_id)
    if not follow_bank_amount(conn, current_user_id, item, bank_cents):
        _update_row(
            conn, current_user_id, row["id"], role="MATCHED", item_id=item["id"],
            target_table=item.get("target_table"), target_id=item.get("target_id"),
        )
        _flag(conn, current_user_id, row, "changed", bank_cents)
        return "matched"
    if (
        item.get("auto_recorded_at") and item.get("target_table") == "transactions"
        and inbox.date_of(item["occurred_at"]) != row["date"]
        and not bank_disagrees({**item, "occurred_at": row["date"]}, row, entry_type, account_id, card_id)
        and notification_untouched(conn, current_user_id, item)
    ):
        # A compra internacional que o banco lista dias depois: a linha fica a
        # mesma (comprovante, revisao), so a data passa a ser a do banco.
        occurred = row["occurred_at"] or row["date"]
        conn.execute(
            "UPDATE transactions SET date = ?, occurred_at = ? WHERE id = ? AND user_id = ?",
            (row["date"], occurred, item["target_id"], current_user_id),
        )
        inbox.save_item(conn, current_user_id, item, {"occurred_at": occurred})
        refresh_snapshots(conn, current_user_id, item["id"], "transactions", item["target_id"])
        item["recorded_snapshot"] = _dump(target_snapshot(conn, current_user_id, "transactions", item["target_id"]))
    return _join_item(conn, current_user_id, row, item, entry_type, account_id, card_id)


def hand_over(conn, current_user_id, old, tx, account, seen_at=None):
    """A id nova assume o lugar da sumida, no lugar: papel, item, lancamento e
    snapshot. Nada e apagado; a velha fica REMOVED com `superseded_by`. O
    lancamento que era desta transacao (origem OPEN_FINANCE/BANK_INVESTMENT/BANK_RESERVE, o
    client_id da compra) passa a ser da nova; um digitado ou gravado pela
    notificacao fica como esta. Devolve "succeeded"."""
    seen_at = seen_at or utc_timestamp()
    table, target_id = old.get("target_table"), old.get("target_id")
    # Antes de mudar a origem: a data so anda no lancamento intocado e desta transacao.
    movable = (
        table == "transactions" and old["date"] != tx["date"]
        and untouched(conn, current_user_id, old) and own_target(conn, current_user_id, old)
    )
    row_id = new_id()
    values = {
        "id": row_id, "user_id": current_user_id, "of_account_id": account["id"], "role": old["role"],
        "item_id": old.get("item_id"), "target_table": table, "target_id": target_id,
        "auto_recorded_at": old.get("auto_recorded_at"), "recorded_snapshot": old.get("recorded_snapshot"),
        "last_seen_at": seen_at,
    }
    values.update({field: tx[field] for field in ROW_FIELDS})
    conn.execute(
        f"INSERT INTO open_finance_transactions ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )
    _update_row(
        conn, current_user_id, old["id"], role="REMOVED", superseded_by=row_id, item_id=None, target_table=None,
        target_id=None, conflict=None, conflict_amount_cents=None,
    )
    if table == "transactions" and target_id:
        conn.execute(
            f"""
            UPDATE transactions SET source_id = ?
            WHERE id = ? AND user_id = ? AND source_type IN ({', '.join('?' for _ in PLUGGY_OWNED_SOURCE_TYPES)})
              AND source_id = ?
            """,
            (tx["pluggy_transaction_id"], target_id, current_user_id, *PLUGGY_OWNED_SOURCE_TYPES,
             old["pluggy_transaction_id"]),
        )
        if old["role"] == "INVOICE_PAYMENT":
            # O pagamento de fatura leva a id no fim do source_id, e o dia do banco.
            conn.execute(
                "UPDATE transactions SET source_id = replace(source_id, ?, ?), date = ? WHERE id = ? AND user_id = ?",
                (old["pluggy_transaction_id"], tx["pluggy_transaction_id"], tx["date"], target_id, current_user_id),
            )
        conn.execute(
            "UPDATE transactions SET client_id = ? WHERE id = ? AND user_id = ? AND client_id = ?",
            (tx["dedup_key"], target_id, current_user_id, old["dedup_key"]),
        )
    # A compra no cartao e o client_id (035): todas as parcelas; comprovante e
    # divisao vao junto (pendurados no id da parcela e no client_id).
    conn.execute(
        "UPDATE cc_expenses SET client_id = ? WHERE user_id = ? AND client_id = ?",
        (tx["dedup_key"], current_user_id, old["dedup_key"]),
    )
    conn.execute(
        "UPDATE inbox_items SET client_key = ? WHERE user_id = ? AND client_key = ?",
        (tx["dedup_key"], current_user_id, old["dedup_key"]),
    )
    if movable:
        conn.execute(
            "UPDATE transactions SET date = ?, occurred_at = ? WHERE id = ? AND user_id = ?",
            (tx["date"], tx["occurred_at"] or tx["date"], target_id, current_user_id),
        )
        if old.get("item_id"):
            conn.execute(
                "UPDATE inbox_items SET occurred_at = ? WHERE id = ? AND user_id = ?",
                (tx["occurred_at"] or tx["date"], old["item_id"], current_user_id),
            )
        refresh_snapshots(conn, current_user_id, old.get("item_id"), table, target_id)
    return "succeeded"


# ---------------------------------------------------------------------------
# O que foi gravado sozinho (044): como nasceu, e a guarda de mudanca
# ---------------------------------------------------------------------------

# O snapshot (como o lancamento nasceu) mora em services/recorded_snapshot.py,
# reexportado aqui: TRANSACTION_SNAPSHOT_COLUMNS, CARD_SNAPSHOT_COLUMNS,
# target_snapshot, _dump, mark_auto_recorded, untouched.


def own_target(conn, current_user_id, row):
    """O lancamento foi gravado por esta transacao (nunca um digitado pelo dono
    que ela so ligou): a origem dele e ela."""
    if row.get("target_table") == "transactions":
        target = conn.execute(
            "SELECT source_type, source_id FROM transactions WHERE id = ? AND user_id = ?",
            (row["target_id"], current_user_id),
        ).fetchone()
        return bool(target) and target["source_id"] == row["pluggy_transaction_id"] and (
            target["source_type"] in PLUGGY_OWNED_SOURCE_TYPES
        )
    if row.get("target_table") == "cc_expenses":
        target = conn.execute(
            "SELECT client_id FROM cc_expenses WHERE id = ? AND user_id = ?", (row["target_id"], current_user_id),
        ).fetchone()
        return bool(target) and target["client_id"] == row["dedup_key"]
    return False


def _flag(conn, current_user_id, row, conflict, cents=None, direction=None):
    # A primeira vez que aponta: o prazo da resolucao sozinha conta dai (058).
    since = row.get("conflict_at") if row.get("conflict") == conflict else None
    _update_row(
        conn, current_user_id, row["id"], conflict=conflict, conflict_amount_cents=cents,
        conflict_at=since or utc_timestamp(), conflict_direction=direction,
    )
    return "conflict"


def apply_change(conn, current_user_id, row, tx):
    """O banco mudou o valor de uma transacao ja decidida. Gravada sozinha,
    intocada, na mesma direcao e de uma linha so (um lancamento, ou uma compra
    1/1 em aberto): o lancamento acompanha. Senao nada muda e a Conferencia
    aponta (`conflict = 'changed'`)."""
    cents = entry_cents(conn, current_user_id, row, tx)
    if tx["direction"] != row["direction"] or cents is None:
        return _flag(conn, current_user_id, row, "changed", tx["amount_cents"], tx["direction"])
    if not untouched(conn, current_user_id, row) or not own_target(conn, current_user_id, row):
        # A compra que uma notificacao gravou e o banco lancou com outro valor
        # (a gorjeta, sob a mesma id): revisada ou com outra categoria, o valor
        # do banco ainda vale, como na sucessao e no par aproximado
        # (follow_bank_amount); so o valor que o dono digitou fica. O que a
        # propria Pluggy gravou segue a guarda de sempre (044): editado, fica.
        item_row = inbox.fetch_item(conn, current_user_id, row["item_id"]) if row.get("item_id") else None
        if not item_row or not item_row["recorded_snapshot"] or not follow_bank_amount(
            conn, current_user_id, inbox.item_dict(item_row), cents,
        ):
            return _flag(conn, current_user_id, row, "changed", tx["amount_cents"], tx["direction"])
        _update_row(
            conn, current_user_id, row["id"], conflict=None, conflict_amount_cents=None,
            **{field: tx[field] for field in ROW_FIELDS if field != "dedup_key"},
        )
        return "corrected"
    amount = money.from_cents(cents)
    if row["target_table"] == "transactions":
        conn.execute(
            "UPDATE transactions SET amount = ? WHERE id = ? AND user_id = ?",
            (amount, row["target_id"], current_user_id),
        )
    else:
        rows = conn.execute(
            "SELECT id, status FROM cc_expenses WHERE user_id = ? AND client_id = ?",
            (current_user_id, row["dedup_key"]),
        ).fetchall()
        if len(rows) != 1 or rows[0]["status"] != "OPEN":
            return _flag(conn, current_user_id, row, "changed", tx["amount_cents"], tx["direction"])
        conn.execute(
            "UPDATE cc_expenses SET amount = ? WHERE id = ? AND user_id = ?", (amount, rows[0]["id"], current_user_id),
        )
    if row.get("item_id"):
        item_row = inbox.fetch_item(conn, current_user_id, row["item_id"])
        if item_row:
            inbox.save_item(conn, current_user_id, inbox.item_dict(item_row), {"amount": amount})
    _update_row(
        conn, current_user_id, row["id"], conflict=None, conflict_amount_cents=None,
        recorded_snapshot=_dump(target_snapshot(conn, current_user_id, row["target_table"], row["target_id"])),
        **{field: tx[field] for field in ROW_FIELDS if field != "dedup_key"},
    )
    # O app mudou o lancamento (nao o dono): o snapshot do item (notificacao)
    # e o das outras fontes tambem, ou o proximo ajuste do banco pararia.
    refresh_snapshots(conn, current_user_id, row.get("item_id"), row["target_table"], row["target_id"])
    return "corrected"


def apply_payment_change(conn, current_user_id, row, tx):
    """O banco mudou o valor de um pagamento de fatura ja gravado: nunca um
    segundo pagamento. O que esta transacao gravou acompanha; o pagamento feito no
    app (so ligado) fica como esta, apontado na Conferencia."""
    target = conn.execute(
        "SELECT source_type, source_id FROM transactions WHERE id = ? AND user_id = ?",
        (row["target_id"], current_user_id),
    ).fetchone()
    mine = (
        target and tx["direction"] == row["direction"] and target["source_type"] in INVOICE_PAYMENT_SOURCE_TYPES
        and str(target["source_id"] or "").endswith(str(row["pluggy_transaction_id"]))
    )
    if not mine:
        return _flag(conn, current_user_id, row, "changed", tx["amount_cents"], tx["direction"])
    conn.execute(
        "UPDATE transactions SET amount = ? WHERE id = ? AND user_id = ?",
        (money.from_cents(tx["amount_cents"]), row["target_id"], current_user_id),
    )
    _update_row(
        conn, current_user_id, row["id"], conflict=None, conflict_amount_cents=None,
        **{field: tx[field] for field in ROW_FIELDS if field != "dedup_key"},
    )
    return "corrected"


def apply_vanish(conn, current_user_id, row):
    """A transacao gravada sozinha sumiu do banco. Intocada e de quem ela
    gravou — nunca um digitado, nunca uma transferencia, nunca uma compra com
    parcela ja paga: o lancamento sai. Senao fica (`conflict = 'vanished'`)."""
    if row.get("conflict") == "vanished":
        return "conflict"
    removable = untouched(conn, current_user_id, row) and own_target(conn, current_user_id, row)
    if removable and row["target_table"] == "transactions":
        kind = conn.execute(
            "SELECT type FROM transactions WHERE id = ? AND user_id = ?", (row["target_id"], current_user_id),
        ).fetchone()
        removable = bool(kind) and kind["type"] != "TRANSFER"
    if removable and row["target_table"] == "cc_expenses":
        removable = not conn.execute(
            "SELECT 1 FROM cc_expenses WHERE user_id = ? AND client_id = ? AND status <> 'OPEN'",
            (current_user_id, row["dedup_key"]),
        ).fetchone()
    if not removable:
        return _flag(conn, current_user_id, row, "vanished")
    # A ocorrencia de recorrencia que a aprovacao deu volta a ficar em aberto.
    conn.execute(
        "DELETE FROM recurring_settlements WHERE user_id = ? AND target_table = ? AND target_id = ?",
        (current_user_id, row["target_table"], row["target_id"]),
    )
    if row["target_table"] == "transactions":
        conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (row["target_id"], current_user_id))
    else:
        conn.execute("DELETE FROM cc_expenses WHERE user_id = ? AND client_id = ?", (current_user_id, row["dedup_key"]))
    _update_row(conn, current_user_id, row["id"], role="REMOVED", target_table=None, target_id=None)
    if row.get("item_id"):
        item_row = inbox.fetch_item(conn, current_user_id, row["item_id"])
        if item_row:
            inbox.save_item(
                conn, current_user_id, inbox.item_dict(item_row),
                {"state": inbox.REMOVED, "reason": "vanished", "target_table": None, "target_id": None,
                 "decided_at": utc_timestamp()},
            )
    return "removed"


def _months_back(date_text, months):
    year, month, day = (int(part) for part in date_text[:10].split("-"))
    index = year * 12 + (month - 1) - months
    year, month = index // 12, index % 12 + 1
    return f"{year:04d}-{month:02d}-{min(day, calendar.monthrange(year, month)[1]):02d}"


def _installment_cents(row):
    count = int(row["total_installments"])
    return int(row["amount_cents"]) // count if (row["installment_number"] or 1) == 1 else int(row["amount_cents"])


def adopt_orphan_installments(conn, current_user_id, account, rules=None):
    """No historico, as parcelas de uma compra feita antes do que a Pluggy
    guarda: a parcela 1 nunca chega e parcela 2..n e COVERED, entao a compra
    sumiria (com as parcelas que ainda vao vencer). A menor parcela vista vira o
    item da compra inteira, parcela x n, na data da compra; o valor gravado na
    linha da Pluggy nao muda (o proximo pull compara com ele). Devolve quantas."""
    if account["type"] != "CREDIT":
        return 0
    rows = [row_to_dict(row) for row in conn.execute(
        """
        SELECT * FROM open_finance_transactions
        WHERE user_id = ? AND of_account_id = ? AND direction = 'OUT' AND total_installments > 1
          AND role <> 'REMOVED'
        ORDER BY date, posted_on, id
        """,
        (current_user_id, account["id"]),
    ).fetchall()]
    purchases = {}
    for row in rows:
        count = int(row["total_installments"])
        group = purchases.setdefault((plain_text(display_name(row["description"])), count), [])
        cents = _installment_cents(row)
        series = next((entry for entry in group if abs(entry["cents"] - cents) <= count), None)
        if series is None:
            series = {"cents": cents, "rows": []}
            group.append(series)
        series["rows"].append(row)
    adopted = 0
    for group in purchases.values():
        for series in group:
            members = series["rows"]
            if any((row["installment_number"] or 1) == 1 or row["role"] != "COVERED" for row in members):
                continue
            lowest = min(row["installment_number"] for row in members)
            for row in members:
                if row["installment_number"] != lowest:
                    continue
                date_text = row["date"]
                if row.get("posted_on") in (None, date_text):
                    # O conector nao mandou a data da compra: a parcela k caiu
                    # k-1 meses depois da primeira.
                    date_text = _months_back(date_text, lowest - 1)
                draft = {**row, "date": date_text, "occurred_at": date_text, "installment_number": 1,
                         "amount_cents": int(row["amount_cents"]) * int(row["total_installments"])}
                new_item_for_row(conn, current_user_id, draft, account, rules)
                adopted += 1
    return adopted


def place_unmapped(conn, current_user_id, account, rules=None):
    """Mapeada a conta, o que ja foi puxado sem mapeamento entra no Aprovar."""
    rows = conn.execute(
        "SELECT * FROM open_finance_transactions WHERE user_id = ? AND of_account_id = ? AND role = 'UNMAPPED'"
        " ORDER BY date, created_at, id",
        (current_user_id, account["id"]),
    ).fetchall()
    placed = []
    for row in rows:
        fresh = _by_id(conn, current_user_id, row["id"])
        # A que ja entrou como a outra ponta (o repasse da portabilidade) fica como
        # esta: pela leitura de antes, ela virava uma despesa sozinha.
        if fresh and fresh["role"] == "UNMAPPED":
            placed.append(place(conn, current_user_id, row_to_dict(fresh), account, rules))
    return placed
