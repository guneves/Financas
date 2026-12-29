"""Proventos: ler e validar o que a tela manda, repetir (cupons) e gravar.

Saiu de routes/proceeds.py (2026-11-13): nada aqui usa o Flask. A rota continua importando
todos estes nomes.
"""

from datetime import datetime

from dates import clamped_date, parse_iso_date
from db import encode_metadata, new_id, parse_metadata_value
from money import rounded_money
from services.investments import MAX_MOVEMENT_NUMBER, ensure_asset_owner, investment_metadata_dict
from services.proceeds import (
    ALLOWED_PROCEEDS_TYPES,
    FIXED_INCOME_EVENT_TYPES,
    INTEREST_TYPE,
    default_tax_for_proceed,
    fetch_investment_proceed_by_id,
    interest_tax_rate,
    investment_position_at_date,
    serialize_investment_proceed,
)
from validators import (
    MAX_YEAR,
    MIN_YEAR,
    ValidationError,
    optional_date,
    optional_string,
    parse_optional_number,
    require_choice,
    require_date,
    require_string,
    safe_float,
)

# "Repetir" de um provento novo: um pagamento a cada N meses, `count` ao todo
# (o primeiro incluido) — os cupons de um titulo ate o vencimento.
REPEAT_EVERY_MONTHS = {1, 2, 3, 6, 12}


REPEAT_MAX_COUNT = 120


# Que tipo de provento cada classe recebe. Cupom de juros e so de renda fixa
# (o Tesouro Direto e renda fixa no banco); dividendo e JCP nao existem nela;
# JCP e de sociedade anonima (Lei 9.249/1995, art. 9o), nunca de FII. A tela
# filtra mais fino, pela categoria (lib/proceedsRules.js): JCP so de acoes, o
# cupom so de titulo que paga juros.
PROCEEDS_TYPE_CLASS_MESSAGES = {
    ("INTEREST", "STOCKS"): "Juros (cupom) sao de renda fixa ou Tesouro Direto.",
    ("INTEREST", "REIT"): "Juros (cupom) sao de renda fixa ou Tesouro Direto.",
    ("INTEREST", "OTHER"): "Juros (cupom) sao de renda fixa ou Tesouro Direto.",
    ("DIVIDEND", "FIXED_INCOME"): "Renda fixa nao paga dividendos: use juros (cupom) ou amortizacao.",
    ("JCP", "FIXED_INCOME"): "Renda fixa nao paga JCP: use juros (cupom) ou amortizacao.",
    ("JCP", "REIT"): "FII nao paga JCP: use dividendos (rendimentos) ou amortizacao.",
}


def ensure_proceeds_type_fits_asset(conn, current_user_id, asset_id, proceeds_type):
    asset = conn.execute(
        "SELECT asset_class FROM assets WHERE id = ? AND user_id = ?",
        (asset_id, current_user_id),
    ).fetchone()
    message = PROCEEDS_TYPE_CLASS_MESSAGES.get((proceeds_type, asset["asset_class"] if asset else None))
    if message:
        raise ValidationError(message)


def normalize_proceed_payload(conn, current_user_id, payload, existing=None):
    existing = existing or {}
    merged = {
        "asset_id": existing.get("asset_id"),
        "proceeds_type": existing.get("proceeds_type"),
        "declared_date": existing.get("declared_date"),
        "record_date": existing.get("record_date"),
        "ex_date": existing.get("ex_date"),
        "payment_date": existing.get("payment_date"),
        "amount_per_unit": existing.get("amount_per_unit"),
        "eligible_quantity": existing.get("eligible_quantity"),
        "gross_amount": existing.get("gross_amount"),
        "tax_amount": existing.get("tax_amount"),
        "source": existing.get("source") or "manual",
        "notes": existing.get("notes") or "",
        "metadata": parse_metadata_value(existing.get("metadata")),
    }
    for key in merged:
        if key in payload:
            merged[key] = payload.get(key)

    asset_id = require_string(merged, "asset_id", "Ativo")
    ensure_asset_owner(conn, current_user_id, asset_id)
    proceeds_type = require_choice(merged, "proceeds_type", "Tipo de provento", ALLOWED_PROCEEDS_TYPES)
    # Um provento antigo que so muda de valor ou data nao e recusado aqui.
    if existing.get("id") is None or (asset_id, proceeds_type) != (existing.get("asset_id"), existing.get("proceeds_type")):
        ensure_proceeds_type_fits_asset(conn, current_user_id, asset_id, proceeds_type)
    declared_date = optional_date(merged, "declared_date", "Data de declaracao")
    payment_date = require_date(merged, "payment_date", "Data de pagamento")
    if proceeds_type in FIXED_INCOME_EVENT_TYPES and merged.get("record_date") in (None, ""):
        merged["record_date"] = payment_date
    record_date = require_date(merged, "record_date", "Data com")
    ex_date = optional_date(merged, "ex_date", "Data ex")

    amount_per_unit = parse_optional_number(
        merged,
        "amount_per_unit",
        "Valor por cota",
        minimum=0,
        maximum=MAX_MOVEMENT_NUMBER,
    )
    eligible_quantity = parse_optional_number(
        merged,
        "eligible_quantity",
        "Quantidade elegivel",
        minimum=0,
        maximum=MAX_MOVEMENT_NUMBER,
    )
    gross_amount = parse_optional_number(
        merged,
        "gross_amount",
        "Valor bruto",
        minimum=0,
        maximum=MAX_MOVEMENT_NUMBER,
    )

    metadata = merged.get("metadata")
    if metadata not in (None, "") and not isinstance(metadata, (dict, str)):
        raise ValidationError("Metadata deve ser um objeto valido.")
    metadata = investment_metadata_dict(metadata)

    position = investment_position_at_date(conn, current_user_id, asset_id, record_date)
    if eligible_quantity is None:
        eligible_quantity = position["quantity"]

    if gross_amount is None:
        if amount_per_unit is None:
            raise ValidationError("Informe valor por cota ou valor bruto.")
        if eligible_quantity <= 0:
            # Sem posicao na data com: titulo comprado depois dela ou ja resgatado.
            record_label = datetime.strptime(record_date, "%Y-%m-%d").strftime("%d/%m/%Y")
            raise ValidationError(
                f"Nenhuma posicao neste ativo na data com ({record_label}). "
                "Confira a data com, informe o valor bruto ou a quantidade elegivel."
            )
        gross_amount = amount_per_unit * eligible_quantity

    if amount_per_unit is None and eligible_quantity > 0:
        amount_per_unit = gross_amount / eligible_quantity

    tax_was_provided = "tax_amount" in payload and payload.get("tax_amount") not in (None, "")
    tax_amount = parse_optional_number(
        merged,
        "tax_amount",
        "Imposto",
        minimum=0,
        maximum=MAX_MOVEMENT_NUMBER,
    )
    # O IR do cupom muda com a data de pagamento (tabela regressiva).
    tax_inputs = ("proceeds_type", "amount_per_unit", "eligible_quantity", "gross_amount")
    if proceeds_type == INTEREST_TYPE:
        tax_inputs += ("payment_date", "asset_id")
    # O do JCP, com a data com (15% ate 2025, 17,5% depois) e o tipo no metadata.
    if proceeds_type == "JCP":
        tax_inputs += ("record_date", "metadata")
    should_recalculate_tax = (
        not tax_was_provided
        and (
            existing.get("id") is None
            or any(key in payload for key in tax_inputs)
        )
    )
    if tax_amount is None or should_recalculate_tax:
        if proceeds_type == INTEREST_TYPE:
            tax_amount = gross_amount * interest_tax_rate(conn, current_user_id, asset_id, payment_date)
        else:
            tax_amount = default_tax_for_proceed(
                proceeds_type,
                gross_amount,
                record_date,
                metadata.get("kind"),
            )

    # Um numero minusculo na quantidade levava o valor por cota ao infinito.
    if max(gross_amount, safe_float(amount_per_unit)) > MAX_MOVEMENT_NUMBER:
        raise ValidationError("O valor do provento e grande demais; confira a quantidade e o valor por cota.")
    gross_amount = rounded_money(gross_amount)
    tax_amount = rounded_money(tax_amount)
    if tax_amount - gross_amount > 0.000001:
        raise ValidationError("Imposto nao pode ser maior que o valor bruto.")

    return {
        "asset_id": asset_id,
        "proceeds_type": proceeds_type,
        "declared_date": declared_date,
        "record_date": record_date,
        "ex_date": ex_date,
        "payment_date": payment_date,
        "amount_per_unit": round(safe_float(amount_per_unit), 8) if amount_per_unit is not None else None,
        "eligible_quantity": round(safe_float(eligible_quantity), 6),
        "gross_amount": gross_amount,
        "tax_amount": tax_amount,
        "net_amount": rounded_money(gross_amount - tax_amount),
        "source": optional_string(merged, "source", 100) or "manual",
        "notes": optional_string(merged, "notes", 1000),
        "metadata": metadata,
    }


def shifted_date(value, months):
    """A data `months` meses depois, no mesmo dia (ou no ultimo do mes curto)."""
    parsed = parse_iso_date(value) if value not in (None, "") else None
    # Fora da faixa de anos a data volta como veio e a validacao a recusa:
    # 9999-12-31 + 1 mes estourava o datetime (500).
    if not parsed or not months or not MIN_YEAR <= parsed.year <= MAX_YEAR:
        return value
    index = parsed.year * 12 + parsed.month - 1 + months
    return clamped_date(index // 12, index % 12 + 1, parsed.day).isoformat()


def parse_repeat(payload):
    """`repeat: {every_months, count}` de um POST, ou None (um pagamento so)."""
    repeat = payload.get("repeat")
    if repeat in (None, "", False):
        return None
    if not isinstance(repeat, dict):
        raise ValidationError("Repeticao invalida.")
    try:
        every_months = int(repeat.get("every_months"))
        count = int(repeat.get("count"))
    except (TypeError, ValueError, OverflowError):  # Infinity e JSON para o Python e nao cabe num int
        raise ValidationError("Informe a frequencia e o numero de pagamentos.")
    if every_months not in REPEAT_EVERY_MONTHS:
        raise ValidationError("Frequencia invalida: a cada 1, 2, 3, 6 ou 12 meses.")
    if count < 1 or count > REPEAT_MAX_COUNT:
        raise ValidationError(f"Numero de pagamentos deve ficar entre 1 e {REPEAT_MAX_COUNT}.")
    return every_months, count


def repeated_payloads(payload, repeat):
    """Um payload por pagamento; as datas andam juntas, o resto e igual."""
    if not repeat:
        return [payload]
    every_months, count = repeat
    payloads = []
    for index in range(count):
        item = dict(payload)
        for key in ("declared_date", "record_date", "ex_date", "payment_date"):
            if key in item:
                item[key] = shifted_date(item[key], every_months * index)
        payloads.append(item)
    return payloads


def insert_proceed(conn, current_user_id, proceed, client_id=None, client_part=None):
    proceed_id = new_id()
    conn.execute(
        """
        INSERT INTO investment_proceeds
        (
            id, user_id, asset_id, proceeds_type, declared_date,
            record_date, ex_date, payment_date, amount_per_unit,
            eligible_quantity, gross_amount, tax_amount, net_amount,
            source, notes, metadata, client_id, client_part
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            proceed_id,
            current_user_id,
            proceed["asset_id"],
            proceed["proceeds_type"],
            proceed["declared_date"],
            proceed["record_date"],
            proceed["ex_date"],
            proceed["payment_date"],
            proceed["amount_per_unit"],
            proceed["eligible_quantity"],
            proceed["gross_amount"],
            proceed["tax_amount"],
            proceed["net_amount"],
            proceed["source"],
            proceed["notes"],
            encode_metadata(proceed["metadata"]),
            client_id,
            client_part if client_id else None,
        ),
    )
    return proceed_id


def proceeds_by_client_id(conn, current_user_id, client_id):
    """Os proventos que um envio com este client_id ja criou (042), na ordem do envio."""
    if not client_id:
        return []
    rows = conn.execute(
        """
        SELECT id FROM investment_proceeds
        WHERE user_id = ? AND client_id = ?
        ORDER BY client_part
        """,
        (current_user_id, client_id),
    ).fetchall()
    return [
        serialize_investment_proceed(
            fetch_investment_proceed_by_id(conn, current_user_id, row["id"]), conn, current_user_id,
        )
        for row in rows
    ]


def parse_investment_proceeds_filters(args):
    filters = {}
    if args.get("asset_id"):
        filters["asset_id"] = str(args.get("asset_id")).strip()
    if args.get("proceeds_type"):
        filters["proceeds_type"] = require_choice(
            {"proceeds_type": args.get("proceeds_type")},
            "proceeds_type",
            "Tipo de provento",
            ALLOWED_PROCEEDS_TYPES,
        )
    if args.get("date_from"):
        filters["date_from"] = require_date({"date_from": args.get("date_from")}, "date_from", "Data inicial")
    if args.get("date_to"):
        filters["date_to"] = require_date({"date_to": args.get("date_to")}, "date_to", "Data final")
    if args.get("status"):
        status = str(args.get("status")).strip().upper()
        if status not in {"PAID", "SCHEDULED", "ALL"}:
            raise ValidationError("Status invalido.")
        if status != "ALL":
            filters["status"] = status
    filters["ascending"] = args.get("ascending") == "true"
    return filters
