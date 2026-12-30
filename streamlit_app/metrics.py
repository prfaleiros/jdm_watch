"""One definition of every business number: stock, sales, days to sell, personal pieces.

The App tab and Financials both count and add up through this module, so they can't disagree.
No Streamlit in here; money is summed in whole cents so the parts always equal the total.
"""
from collections import Counter
from datetime import date

from constants import STATUS_LABELS, STATUS_ORDER

SOLD_STATUSES = ("sold", "shipped")
STALE_LISTED_DAYS = 30
UNSPECIFIED = "(Unspecified)"

DEFINITIONS = f"""
- **Business / personal:** a piece is personal while its "Personal piece" box is ticked. Money
  figures cover business pieces only.
- **Active:** every piece whose status isn't Sold or Shipped.
- **Sold:** status Sold or Shipped.
- **Capital / cost:** purchase, import costs and pre-sale parts (cost basis).
- **Revenue and profit:** the sale price and net profit saved on each sold record.
- **Days to sell:** first listed date to sale date, averaged. Sales without both dates, or sold
  before the listed date, are left out of the average only.
- **Days in status:** since the last logged move into the current status.
- **Slow listing:** listed for more than {STALE_LISTED_DAYS} days.
"""


# ── Single records ────────────────────────────────────────────────────────────

def _number(value):
    """value as a float, None when blank or not a number (Quick Patch can store any text)."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n == n else None


def _cents(value) -> int:
    return round((_number(value) or 0) * 100)


def _day(value):
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def is_personal(watch: dict) -> bool:
    value = watch.get("is_personal")
    return value.strip().lower() == "true" if isinstance(value, str) else value in (True, 1)


def is_sold(watch: dict) -> bool:
    return watch.get("current_status") in SOLD_STATUSES


def cost_basis(watch: dict) -> float:
    """All-in cost, falling back to landed for records from before the cost-basis split."""
    basis = _number(watch.get("total_cost_basis_usd"))
    return basis if basis is not None else _number(watch.get("total_landed_cost_usd")) or 0.0


def days_to_sell(watch: dict):
    listed, sold = _day(watch.get("listed_date")), _day(watch.get("sale_date"))
    if not listed or not sold or sold < listed:
        return None
    return (sold - listed).days


def status_since(watch: dict, transitions: list):
    """Date the watch last moved into its current status, None if no logged move says so.

    Notes logged without a status change (from == to) don't restart the clock.
    """
    status = watch.get("current_status")
    for t in sorted(transitions or [], key=lambda t: t.get("timestamp") or "", reverse=True):
        if t.get("to_status") != status:
            return None  # the status was changed without logging it
        if t.get("from_status") != status:
            return _day(t.get("event_date")) or _day(t.get("timestamp"))
    return None


# ── Sets and labels ───────────────────────────────────────────────────────────

def business(watches: list) -> list:
    return [w for w in watches if not is_personal(w)]


def personal(watches: list) -> list:
    return [w for w in watches if is_personal(w)]


def active(watches: list) -> list:
    return [w for w in watches if not is_sold(w)]


def sold(watches: list) -> list:
    return [w for w in watches if is_sold(w)]


def capital(watches: list) -> float:
    return sum(_cents(cost_basis(w)) for w in watches) / 100


def count_label(watches: list) -> str:
    """'23 watches (14 business, 9 personal)': a count that says whether personal is in it."""
    n, p = len(watches), len(personal(watches))
    noun = "watch" if n == 1 else "watches"
    if not p:
        detail = "business only"
    elif p == n:
        detail = "personal only"
    else:
        detail = f"{n - p} business, {p} personal"
    return f"{n} {noun} ({detail})"


# ── Stock ─────────────────────────────────────────────────────────────────────

def status_table(watches: list) -> list:
    """One row per status present, in lifecycle order. The rows partition `watches`."""
    rows = []
    present = {w.get("current_status") or "" for w in watches}
    for status in sorted(present, key=lambda s: (STATUS_ORDER.get(s, 99), s)):
        group = [w for w in watches if (w.get("current_status") or "") == status]
        rows.append({
            "status": STATUS_LABELS.get(status, status or UNSPECIFIED),
            "business": len(business(group)),
            "personal": len(personal(group)),
            "total": len(group),
            "capital": capital(business(group)),
        })
    return rows


def aging(watches: list, transitions: dict, today: date) -> list:
    """Active pieces, bench first, then longest in their status. transitions: watch_id → list."""
    rows = []
    for w in active(watches):
        since = status_since(w, transitions.get(w.get("watch_id")))
        if since is None and w.get("current_status") == "listed":
            since = _day(w.get("listed_date"))
        days = max((today - since).days, 0) if since else None
        rows.append({
            "watch": w,
            "days": days,
            "slow": w.get("current_status") == "listed" and (days or 0) > STALE_LISTED_DAYS,
        })
    return sorted(rows, key=lambda r: (r["watch"].get("current_status") != "on_bench",
                                       -(r["days"] if r["days"] is not None else -1)))


# ── Sales ─────────────────────────────────────────────────────────────────────

def sales_summary(sales: list) -> dict:
    revenue = sum(_cents(w.get("sale_price_usd")) for w in sales)
    profit = sum(_cents(w.get("net_profit_usd")) for w in sales)
    days = [d for d in map(days_to_sell, sales) if d is not None]
    return {
        "sold": len(sales),
        "revenue": revenue / 100,
        "profit": profit / 100,
        "avg_profit": round(profit / 100 / len(sales), 2) if sales else 0.0,
        "margin": profit / revenue * 100 if revenue else 0.0,
        "avg_days": sum(days) / len(days) if days else None,
        "timed": len(days),
    }


def sales_by(sales: list, key) -> list:
    """sales_summary per group, most profitable first. `key` maps a watch to its group name.

    Blank names become (Unspecified) and spellings differing only in case or spacing are one
    group, so no sale drops out or is split in two.
    """
    groups, spellings = {}, {}
    for w in sales:
        name = " ".join(str(key(w) or "").split()) or UNSPECIFIED
        groups.setdefault(name.casefold(), []).append(w)
        spellings.setdefault(name.casefold(), Counter())[name] += 1
    rows = [{"group": spellings[k].most_common(1)[0][0], **sales_summary(g)}
            for k, g in groups.items()]
    return sorted(rows, key=lambda r: (-r["profit"], r["group"]))


def reconciles(rows: list, total: dict) -> bool:
    """Do the groups add up to the headline totals, to the cent?"""
    return (sum(r["sold"] for r in rows) == total["sold"]
            and all(sum(_cents(r[k]) for r in rows) == _cents(total[k])
                    for k in ("revenue", "profit")))


def record_issues(watches: list) -> list:
    """(watch, problem) for records whose dates or prices would skew the sales numbers."""
    issues = []
    for w in watches:
        price = _number(w.get("sale_price_usd"))
        if not is_sold(w):
            if price:
                issues.append((w, "has a sale price but isn't marked sold, so it isn't counted as a sale"))
            continue
        listed, sale = _day(w.get("listed_date")), _day(w.get("sale_date"))
        if not price:
            issues.append((w, "sold without a sale price"))
        elif _number(w.get("net_profit_usd")) is None:
            issues.append((w, "sold without a saved profit"))
        if not sale:
            issues.append((w, "sold without a sale date"))
        elif not listed:
            issues.append((w, "no listed date, so not in days to sell"))
        elif sale < listed:
            issues.append((w, f"sold {sale} but listed {listed}, so not in days to sell"))
    return issues
