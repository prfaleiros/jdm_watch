from datetime import date, datetime

import pandas as pd
import streamlit as st

import inventory
import metrics
from constants import COLLECTION_TIERS, STATUS_LABELS


def _tier(collection) -> str:
    return COLLECTION_TIERS.get(str(collection or "").strip().lower(), "Unclassified")


def _name(w) -> str:
    return " ".join(str(w.get(k) or "") for k in ("brand", "collection", "reference")).strip() or w["watch_id"]


st.set_page_config(page_title="Financials", layout="wide", page_icon="⌚")
st.title("Financials")
st.caption("Business pieces only, unless a number says otherwise. Uses the same counts as the App tab.")

try:
    records = inventory.load_watches()
except Exception as e:
    st.error(f"Failed to load data: {e}")
    st.stop()

if not records:
    st.info("No watches yet.")
    st.stop()

with st.expander("How these numbers are defined"):
    st.markdown(metrics.DEFINITIONS)

biz = metrics.business(records)
stock, sold = metrics.active(biz), metrics.sold(biz)
own = metrics.personal(records)
own_stock, own_sold = metrics.active(own), metrics.sold(own)

# ── Section 1: Capital Deployed ────────────────────────────────────────────────
st.header("Capital Deployed")

tied_up = metrics.capital(stock)
c1, c2, c3 = st.columns(3)
c1.metric("Active pieces (business)", len(stock))
c2.metric("Capital tied up", f"${tied_up:,.2f}")
c3.metric("Avg cost / piece", f"${tied_up / len(stock):,.2f}" if stock else "$0.00")
if own_stock:
    st.caption(f"Not included: {len(own_stock)} active personal piece(s), "
               f"\\${metrics.capital(own_stock):,.2f} at cost.")

if stock:
    history = inventory.load_transitions(
        tuple(sorted((w["watch_id"], str(w.get("updated_at") or "")) for w in stock))
    )
    aged = metrics.aging(stock, history, date.today())

    oldest = {}
    for r in aged:
        label = STATUS_LABELS.get(r["watch"]["current_status"], r["watch"]["current_status"])
        if r["days"] is not None:
            oldest[label] = max(r["days"], oldest.get(label, 0))
    by_status = metrics.status_table(stock)
    st.subheader("Capital by status")
    st.dataframe(
        pd.DataFrame([
            {"Status": r["status"], "Pieces": r["total"], "Capital ($)": r["capital"],
             "Longest wait (days)": oldest.get(r["status"])} for r in by_status
        ] + [{"Status": "Total", "Pieces": len(stock), "Capital ($)": tied_up,
              "Longest wait (days)": max(oldest.values(), default=None)}]),
        column_config={"Capital ($)": st.column_config.NumberColumn(format="%.2f")},
        width="stretch", hide_index=True,
    )

    st.subheader("Aging")
    slow = [r for r in aged if r["slow"]]
    if slow:
        st.warning(f"{len(slow)} listed for more than {metrics.STALE_LISTED_DAYS} days: "
                   + ", ".join(_name(r["watch"]) for r in slow))
    st.caption(
        "Bench pieces first, then the longest in their current status (Days). ⚠️ marks a listing over "
        f"{metrics.STALE_LISTED_DAYS} days old. Offers aren't recorded in the app, so check eBay "
        "for those."
    )
    st.dataframe(
        pd.DataFrame([{
            "Watch": _name(r["watch"]),
            "Days": r["days"],
            "Status": ("⚠️ " if r["slow"] else "")
            + STATUS_LABELS.get(r["watch"]["current_status"], r["watch"]["current_status"]),
            "Cost ($)": metrics.cost_basis(r["watch"]),
        } for r in aged]),
        column_config={"Cost ($)": st.column_config.NumberColumn(format="%.2f")},
        width="stretch", hide_index=True,
    )
    failed = sum(1 for t in history.values() if t is None)
    unknown = sum(1 for r in aged if r["days"] is None)
    if failed:
        st.warning(f"Couldn't read the history of {failed} piece(s), so some days may be missing.")
    elif unknown:
        st.caption(f"{unknown} piece(s) have no logged move into their current status, so no day count.")

st.divider()

# ── Section 2: Realized P&L ────────────────────────────────────────────────────
st.header("Realized P&L")

total = metrics.sales_summary(sold)

if not sold:
    st.info("No closed sales yet.")
else:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Sold (business)", total["sold"])
    c2.metric("Revenue", f"${total['revenue']:,.2f}")
    c3.metric("Profit", f"${total['profit']:,.2f}")
    c4.metric("Margin", f"{total['margin']:.1f}%")
    c1.metric("Avg profit / piece", f"${total['avg_profit']:,.2f}")
    c2.metric("Avg days to sell", "—" if total["avg_days"] is None else f"{total['avg_days']:.1f}")
    st.caption(
        f"Days to sell covers {total['timed']} of {total['sold']} sales."
        + (f" Not included: {len(own_sold)} sold personal piece(s)." if own_sold else "")
    )

    monthly = metrics.sales_by(sold, lambda w: str(w.get("sale_date") or "")[:7] or "No date")
    st.bar_chart(
        pd.DataFrame([{"Month": r["group"], "Revenue": r["revenue"], "Profit": r["profit"]} for r in monthly])
        .sort_values("Month").set_index("Month")
    )

    with st.expander("All closed sales"):
        st.dataframe(
            pd.DataFrame([{
                "reference": w.get("reference"), "brand": w.get("brand"), "collection": w.get("collection"),
                "sale_date": w.get("sale_date"), "sale_platform": w.get("sale_platform"),
                "Sale ($)": w.get("sale_price_usd"), "Profit ($)": w.get("net_profit_usd"),
                "Days to sell": metrics.days_to_sell(w),
            } for w in sorted(sold, key=lambda w: str(w.get("sale_date") or ""), reverse=True)]),
            width="stretch", hide_index=True,
        )

    issues = metrics.record_issues(biz)
    if issues:
        with st.expander(f"Records to check ({len(issues)})"):
            st.caption("Fix these in the Watch page's Admin tab.")
            st.dataframe(
                pd.DataFrame([{"Watch": _name(w), "ID": w["watch_id"], "Problem": text} for w, text in issues]),
                width="stretch", hide_index=True,
            )

st.divider()

# ── Section 3: Style Performance ───────────────────────────────────────────────
st.header("Style Performance")

if not sold:
    st.info("No closed sales yet to rank.")
else:
    group_choice = st.selectbox(
        "Group by", ["Tier", "Sale Platform", "Movement Type", "Case Material", "Collection", "Reference"],
    )
    group_key = {
        "Tier": lambda w: _tier(w.get("collection")),
        "Sale Platform": lambda w: w.get("sale_platform"),
        "Collection": lambda w: w.get("collection"),
        "Case Material": lambda w: w.get("case_material"),
        "Movement Type": lambda w: w.get("movement_type"),
        "Reference": lambda w: w.get("reference"),
    }[group_choice]
    perf = metrics.sales_by(sold, group_key)
    st.dataframe(
        pd.DataFrame([{
            group_choice: r["group"], "Sold": r["sold"], "Revenue ($)": r["revenue"],
            "Total Profit ($)": r["profit"], "Avg Profit ($)": r["avg_profit"],
            "Avg Days to Sell": None if r["avg_days"] is None else round(r["avg_days"], 1),
        } for r in perf]),
        column_config={c: st.column_config.NumberColumn(format="%.2f")
                       for c in ("Revenue ($)", "Total Profit ($)", "Avg Profit ($)")},
        width="stretch", hide_index=True,
    )
    if metrics.reconciles(perf, total):
        st.caption(
            f"✓ These {len(perf)} rows add up to the totals above: {total['sold']} sold, "
            f"\\${total['revenue']:,.2f} revenue, \\${total['profit']:,.2f} profit."
        )
    else:
        st.error("These rows don't add up to the totals above. Please report this; it's a bug.")

st.divider()

# ── Section 4: Ask Your Data ───────────────────────────────────────────────────
st.header("Ask Your Data")
st.caption("Free-form questions answered from your actual inventory + sales data — not a canned report.")

EXAMPLE_PROMPTS = [
    "Which collection is most profitable per piece, not just in total?",
    "How has my average margin trended month over month?",
    "Which pieces have been sitting the longest and what's tied up in them?",
]
if "financials_question" not in st.session_state:
    st.session_state.financials_question = ""

ex_cols = st.columns(len(EXAMPLE_PROMPTS))
for col, ex in zip(ex_cols, EXAMPLE_PROMPTS):
    if col.button(ex, width="stretch"):
        st.session_state.financials_question = ex

question = st.text_area("Your question", key="financials_question", height=80)

if st.button("Analyze", type="primary", disabled=not question.strip()):
    with st.spinner("Analyzing…"):
        ai_cols = [
            "watch_id", "brand", "collection", "reference", "jdm_model", "case_material", "movement_type",
            "current_status", "created_at", "listed_date", "total_landed_cost_usd", "total_presale_costs_usd",
            "cost_basis", "total_additional_costs_usd", "total_labor_hours",
            "sale_price_usd", "sale_platform", "sale_date", "days_to_sell", "shipping_cost_usd",
            "shipping_label_source", "platform_fees_usd", "net_profit_usd",
        ]
        data_csv = pd.DataFrame(
            [{**w, "cost_basis": metrics.cost_basis(w), "days_to_sell": metrics.days_to_sell(w)} for w in biz]
        ).reindex(columns=ai_cols).to_csv(index=False)
        totals_csv = pd.DataFrame(
            [{"group": "ALL SALES", **total}] + metrics.sales_by(sold, lambda w: w.get("collection"))
        ).to_csv(index=False)

        import anthropic
        client = anthropic.Anthropic(api_key=st.secrets["ANTHROPIC_API_KEY"])

        prompt = f"""You are a data analyst for a JDM watch reselling side business. Below is the full \
inventory + sales dataset as CSV (one row per watch; sale_* fields are blank if the watch hasn't sold yet).

Today's date: {datetime.now().strftime('%Y-%m-%d')}

How the app defines its numbers (use the same definitions):
{metrics.DEFINITIONS}
The app's own sales totals, overall and by collection. Your figures must match these:
{totals_csv}
Active pieces: {len(stock)}. Capital tied up: ${metrics.capital(stock):.2f}.

CSV:
{data_csv}

Answer the question using only the data above. Show your work with real numbers (counts, sums, averages) \
pulled from the data — don't hand-wave. Keep it concise and skimmable; use a short markdown table if it \
helps. If the data can't answer the question, say so plainly rather than guessing.

Question: {question}"""

        resp = client.messages.create(
            model="claude-opus-4-5",
            max_tokens=1500,
            messages=[{"role": "user", "content": prompt}],
        )
        answer = resp.content[0].text

    st.markdown(answer.replace("$", "\\$"))  # a bare $ starts a math span
