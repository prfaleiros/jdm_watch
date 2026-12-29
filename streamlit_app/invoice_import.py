"""Money math and record building for the Import Shipment page (no Streamlit in here).

Shared package costs (Buyee service, customs clearance, international shipping, duty) are split
across the invoice lines in proportion to item price, never evenly by count. Everything is
worked out in whole cents, and any rounding remainder goes to the most expensive line, so the
lines always add up to the invoice total exactly.
"""
import re
from fractions import Fraction

# Shared costs, in display order. Keys are used for allocations; see SHARE_FIELDS for where
# each one lands on the watch record.
SHARED = {
    "buyee": "Buyee service",
    "clearance": "Clearance",
    "intl": "Intl shipping",
    "duty": "Duty",
}

# Dedicated watch fields for shares. The Buyee share isn't here: it joins the line's own Buyee
# fees in buyee_fees_usd (new/merged watches) or in the part's cost record.
SHARE_FIELDS = {
    "clearance": "customs_clearance_usd",
    "intl": "intl_shipping_usd",
    "duty": "customs_duty_usd",
}


def _frac(value) -> Fraction:
    return Fraction(str(value or 0))


def to_cents(value) -> int:
    """Dollars (or a Fraction of them) to whole cents, half up."""
    scaled = (value if isinstance(value, Fraction) else _frac(value)) * 100
    return (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)


def split(total: int, weights: list) -> list:
    """Split whole units (cents or yen) by weight; the remainder goes to the largest weight.
    With no usable weights (all prices 0) the split is even."""
    if not weights:
        return []
    weights = [_frac(w) for w in weights]
    if sum(weights) <= 0:
        weights = [Fraction(1)] * len(weights)
    whole = sum(weights)
    parts = [to_cents(total * w / whole / 100) for w in weights]
    parts[weights.index(max(weights))] += total - sum(parts)
    return parts


def plan_costs(lines: list, shared_jpy: dict, fx: float, package_usd: float = 0) -> dict:
    """Turn invoice yen into USD per line.

    lines:       [{"price_jpy", "fees_jpy", "charged_usd"}]. charged_usd is the actual card
                 charge for that item, 0 when unknown.
    shared_jpy:  {"buyee", "clearance", "intl", "duty"} for the whole package.
    package_usd: actual charge covering everything without its own item charge, 0 when unknown.
                 When given it sets the exchange rate; otherwise `fx` is used as an estimate.

    Returns {"lines": [{"auction", "fees", "buyee", "clearance", "intl", "duty", "source",
    "rate"}], "shared": totals per shared cost, "total", "rate", "source"}; amounts in USD.
    source/rate on a line describe its auction price.
    """
    charged = [to_cents(l.get("charged_usd")) for l in lines]
    pool_jpy = (
        sum(_frac(l["price_jpy"]) for l, c in zip(lines, charged) if c <= 0)
        + sum(_frac(l["fees_jpy"]) for l in lines)
        + sum(_frac(shared_jpy.get(k)) for k in SHARED)
    )
    actual = to_cents(package_usd) > 0 and pool_jpy > 0
    rate = pool_jpy / _frac(package_usd) if actual else _frac(fx)
    source = "actual" if actual else "estimate"

    def cents(jpy):
        return to_cents(_frac(jpy) / rate)

    prices = [l["price_jpy"] for l in lines]
    cells = [
        {"auction": c if c > 0 else cents(l["price_jpy"]), "fees": cents(l["fees_jpy"])}
        for l, c in zip(lines, charged)
    ]
    for key in SHARED:
        for cell, part in zip(cells, split(cents(shared_jpy.get(key)), prices)):
            cell[key] = part

    # Each amount was rounded on its own, so the sum can sit a few cents off the package total.
    # Settle that on the top line's fees or shares, so its item price stays a clean conversion.
    pool = to_cents(package_usd) if actual else cents(pool_jpy)
    pooled = [(i, k) for i, cell in enumerate(cells) for k in cell
              if cell[k] and not (k == "auction" and charged[i] > 0)]
    drift = pool - sum(cells[i][k] for i, k in pooled)
    if pooled and drift:
        i, k = max(pooled, key=lambda ik: (_frac(prices[ik[0]]), ik[1] != "auction", cells[ik[0]][ik[1]]))
        cells[i][k] += drift

    out = []
    for l, c, cell in zip(lines, charged, cells):
        line = {k: v / 100 for k, v in cell.items()}
        line["source"] = "actual" if c > 0 else source
        line["rate"] = (round(float(_frac(l["price_jpy"]) * 100 / c), 2) if c > 0
                        else round(float(rate), 2))
        out.append(line)
    return {
        "lines": out,
        "shared": {k: sum(cell[k] for cell in cells) / 100 for k in SHARED},
        "total": sum(sum(cell.values()) for cell in cells) / 100,
        "rate": round(float(rate), 2),
        "source": source,
    }


def share_gaps(shares: list, totals: dict) -> dict:
    """{cost: USD still missing (+) or over (-)} after hand edits; empty when all match."""
    gaps = {k: to_cents(totals[k]) - sum(to_cents(s[k]) for s in shares) for k in SHARED}
    return {k: v / 100 for k, v in gaps.items() if v}


def line_total(line: dict) -> float:
    return sum(to_cents(line[k]) for k in ("auction", "fees", *SHARED)) / 100


def _sum(*amounts) -> float:
    return sum(to_cents(a) for a in amounts) / 100


# ── What gets sent to the API ─────────────────────────────────────────────────

def _cost_fields(item: dict, line: dict, buyee_share_jpy: int) -> dict:
    fields = {
        "auction_price_jpy": item["auction_price_jpy"],
        "auction_price_usd": line["auction"],
        "buyee_platform_jpy": item["buyee_platform_jpy"] + buyee_share_jpy,
        "buyee_inspection_jpy": item["buyee_inspection_jpy"],
        "domestic_shipping_jpy": item["domestic_shipping_jpy"],
        "buyee_fees_usd": _sum(line["fees"], line["buyee"]),
        "fx_rate_effective": line["rate"],
        "fx_rate_source": line["source"],
        # 0 means "not recorded", and also clears a charge from an earlier import.
        "auction_charged_usd": line["auction"] if line["source"] == "actual" else 0,
    }
    fields.update({field: line[key] for key, field in SHARE_FIELDS.items()})
    return fields


def new_watch_payload(item: dict, line: dict, buyee_share_jpy: int = 0) -> dict:
    return {
        "brand": item["brand"],
        "collection": item["collection"],
        "reference": item["reference"] or "UNKNOWN",
        "serial": item.get("serial", ""),
        "is_personal": item["is_personal"],
        "current_status": item["initial_status"],
        "notes": item["record_notes"],
        **_cost_fields(item, line, buyee_share_jpy),
    }


def merge_patch(item: dict, line: dict, current: dict, invoice_id: str = "",
                buyee_share_jpy: int = 0) -> dict:
    """Cost fields to write onto an existing watch.

    When the record already has a USD price for the same yen amount, an estimate from this
    invoice doesn't replace it: that figure is normally the real card charge. Notes are added
    to, never overwritten.
    """
    patch = _cost_fields(item, line, buyee_share_jpy)
    has_usd = any(_number(current.get(f)) > 0 for f in ("auction_charged_usd", "auction_price_usd"))
    same_price = _number(current.get("auction_price_jpy")) == _frac(item["auction_price_jpy"])
    if line["source"] == "estimate" and has_usd and same_price:
        for field in ("auction_price_usd", "auction_charged_usd", "fx_rate_effective", "fx_rate_source"):
            del patch[field]
    if invoice_id:
        note = f"Costs updated from invoice {invoice_id}"
        existing = current.get("notes") or ""
        if note not in existing:
            patch["notes"] = f"{existing}\n{note}".strip()
    return patch


def part_changes(line: dict, current: dict) -> tuple:
    """(cost record amount, watch patch) for a part bought for an existing watch.

    The part and its Buyee fees become a cost record. Its shares of clearance, shipping and
    duty are added on top of what the watch's own fee fields already hold.
    """
    patch = {
        field: _sum(_number(current.get(field)), line[key])
        for key, field in SHARE_FIELDS.items() if to_cents(line[key])
    }
    return _sum(line["auction"], line["fees"], line["buyee"]), patch


def record_notes(item: dict, invoice_id: str) -> str:
    """Prefilled notes for a watch created from an invoice line."""
    parts = []
    if invoice_id:
        parts.append(f"Imported from invoice {invoice_id}.")
    bought = " ".join(filter(None, [
        f"on {item['purchase_platform']}" if item.get("purchase_platform") else "",
        item.get("purchase_date") or "",
    ]))
    if bought:
        parts.append(f"Bought {bought}.")
    if item.get("notes"):
        parts.append(item["notes"])
    return " ".join(parts)


# ── Duplicate warning ─────────────────────────────────────────────────────────

def _norm(text) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


def find_duplicates(watches: list, reference: str, serial: str = "", price_jpy=0,
                    price_usd=0) -> list:
    """Existing watches with the same reference and the same serial or purchase price.
    Two real pieces can match, so callers warn and never block."""
    ref = _norm(reference)
    if not ref or ref == "UNKNOWN":
        return []
    ser, jpy, usd = _norm(serial), _frac(price_jpy), to_cents(price_usd)
    out = []
    for w in watches:
        if _norm(w.get("reference")) != ref:
            continue
        same_serial = ser and _norm(w.get("serial")) == ser
        same_jpy = jpy > 0 and _number(w.get("auction_price_jpy")) == jpy
        same_usd = usd > 0 and usd in (to_cents(_number(w.get("auction_price_usd"))),
                                       to_cents(_number(w.get("auction_charged_usd"))))
        if same_serial or same_jpy or same_usd:
            out.append(w)
    return out


def _number(value) -> Fraction:
    """Records can hold stray text (Admin patch); treat it as 0 instead of failing."""
    try:
        return _frac(value)
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def imported_before(watches: list, invoice_id: str) -> list:
    """Watches whose notes mention this invoice, i.e. it was probably imported already."""
    if not invoice_id:
        return []
    pattern = re.compile(rf"invoice {re.escape(invoice_id)}(?![\w-])", re.IGNORECASE)
    return [w for w in watches if pattern.search(str(w.get("notes") or ""))]


def describe(watch: dict) -> str:
    name = " ".join(filter(None, [watch.get("brand"), watch.get("collection"), watch.get("reference")]))
    return f"{name} ({watch.get('watch_id')})"
