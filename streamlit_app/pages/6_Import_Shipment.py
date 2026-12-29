"""
Import Shipment — upload a Buyee invoice PDF, let Claude parse it,
review & edit each line, then bulk-import into the system.
"""
import base64
import json
import pandas as pd
import streamlit as st
import api
import invoice_import as inv
from constants import VALID_STATUSES, STATUS_LABELS, BRANDS
from logger import log

# ---------------------------------------------------------------------------
# Anthropic client (lazy init so the page loads even without the key set)
# ---------------------------------------------------------------------------
def _anthropic_client():
    try:
        import anthropic
        return anthropic.Anthropic(api_key=st.secrets["ANTHROPIC_API_KEY"])
    except KeyError:
        st.error("ANTHROPIC_API_KEY not found in secrets.toml. Add it and restart.")
        st.stop()


# ---------------------------------------------------------------------------
# Claude collection guesser
# ---------------------------------------------------------------------------
def _guess_collection(reference: str) -> str:
    if not reference:
        return ""
    ref = reference.upper()
    prefix_map = {
        "7B": "Brightz",
        "7T": "Spirit",
        "7N": "Spirit",
        "7S": "5",
        "7A": "Spirit",
        "SBGW": "Grand Seiko",
        "SBGA": "Grand Seiko",
        "SARB": "Presage",
        "SARX": "Presage",
        "SSRP": "Presage",
        "SBDC": "Prospex",
        "SNE":  "Prospex",
        "SRP":  "Turtle",
        "SLA":  "Prospex",
        "SSC":  "Prospex",
        "SCVS": "Brightz",
        "SDGM": "Prospex",
        "NQ":   "Citizen Exceed",
        "AT":   "Citizen Attesa",
        "BZ":   "Citizen Eco-Drive",
        "CB":   "Citizen Satellite Wave",
    }
    for prefix, collection in prefix_map.items():
        if ref.startswith(prefix):
            return collection
    return ""


def _guess_brand(reference: str) -> str:
    if not reference:
        return ""
    ref = reference.upper()
    seiko_prefixes = ("7B", "7T", "7N", "7S", "7A", "SBGW", "SBGA", "SARB", "SARX",
                      "SSRP", "SBDC", "SNE", "SRP", "SLA", "SSC", "SCVS", "SDGM")
    citizen_prefixes = ("NQ", "AT", "BZ", "CB", "AR")
    casio_prefixes = ("GW", "GA", "GBA", "DW", "EFR", "EFS")
    for p in seiko_prefixes:
        if ref.startswith(p):
            return "Seiko"
    for p in citizen_prefixes:
        if ref.startswith(p):
            return "Citizen"
    for p in casio_prefixes:
        if ref.startswith(p):
            return "Casio"
    return ""


# ---------------------------------------------------------------------------
# Claude parse prompt
# ---------------------------------------------------------------------------
PARSE_PROMPT = """
You are parsing a Buyee (Japanese proxy auction service) invoice PDF written in Japanese.
Extract every purchased line-item. Return ONLY valid JSON — no markdown, no explanation.

For each item, determine whether it is a **watch** (complete timepiece) or a **part**
(accessory, bracelet, strap, crown, crystal, movement, tool, etc.).

Return a JSON object with this exact structure:
{
  "invoice_id": "<invoice number from the PDF, or null>",
  "items": [
    {
      "line_num": 1,
      "item_type": "watch",          // "watch" or "part"
      "description_en": "...",       // English translation of the item description
      "description_ja": "...",       // Original Japanese text (copy verbatim)
      "reference": "...",            // Model/caliber reference extracted from text, e.g. "7B22-0AY0"
      "brand": "...",                // Brand if detectable (Seiko / Citizen / Casio / Orient / etc.), else ""
      "collection": "...",           // Collection name if guessable, else ""
      "auction_price_jpy": 0,        // Item hammer price in JPY (integer)
      "buyee_plan_jpy": 0,           // Buyee plan/membership fee for this item in JPY
      "buyee_service_jpy": 0,        // Buyee service fee for this item in JPY
      "domestic_shipping_jpy": 0,    // Domestic (Japan) shipping cost for this item in JPY
      "purchase_platform": "",       // Where it was bought (Yahoo Auctions, Mercari, Rakuma...), if shown
      "purchase_date": "",           // Purchase or auction-win date as YYYY-MM-DD, if shown
      "notes": ""                    // Any extra notes (coupon applied, condition mentions, etc.)
    }
  ],
  "intl_shipping_jpy": 0,            // International shipping total (page 2 summary)
  "customs_duty_jpy": 0,             // Customs/import duty total (not the clearance fee)
  "customs_clearance_jpy": 0,        // Carrier's customs clearance/handling fee (DHL: usually 1200)
  "buyee_service_total_jpy": 0,      // Buyee service fee charged once for the whole package
  "other_fees_jpy": 0,               // Any other fees not captured above
  "grand_total_jpy": 0               // Grand total as shown on the invoice
}

Rules:
- Extract JPY amounts as integers (strip ¥ and commas).
- If a coupon/discount was applied to an item, note it in "notes" and use the post-discount price.
- If page 2 shows a consolidated fee breakdown, match fees back to each item using item order.
- Count each fee once. A Buyee fee listed against an item goes on that item; one charged for
  the whole package goes in buyee_service_total_jpy, and the items keep 0 for it.
- If a value is missing or unclear, use 0 (numbers) or "" (strings) — never null for numbers.
- Do NOT invent data. If you cannot read something, leave it blank.
"""


def _run_import(items: list, lines: list, buyee_jpy: list, meta: dict):
    """Write each reviewed line. `lines` and `buyee_jpy` are the allocations, same order as items."""
    invoice_id = meta.get("invoice_id", "")
    results = []

    progress = st.progress(0, text="Starting import…")
    to_process = [row for row in zip(items, lines, buyee_jpy) if row[0]["action"] != "skip"]
    total = len(to_process)

    for step, (item, line, buyee_share) in enumerate(to_process):
        label = item["description_en"] or item["reference"] or f"Item {step+1}"
        progress.progress(step / total, text=f"Processing: {label}")

        try:
            if item["action"] == "import":
                watch_id = api.create_watch(inv.new_watch_payload(item, line, buyee_share))["watch_id"]
                results.append({"ok": True, "label": label, "watch_id": watch_id, "action": "created"})

            elif item["action"] == "merge":
                watch_id = item.get("merge_into")
                if not watch_id:
                    results.append({"ok": False, "label": label, "error": "No target watch selected for merge"})
                    continue
                current = api.get_watch(watch_id)
                api.update_watch(watch_id, inv.merge_patch(item, line, current, invoice_id, buyee_share))
                results.append({"ok": True, "label": label, "watch_id": watch_id, "action": "merged"})

            elif item["action"] == "part":
                watch_id = item.get("part_assign_to")
                if not watch_id:
                    results.append({"ok": False, "label": label, "error": "No watch assigned"})
                    continue
                # Read the watch now, not from the review list: two parts can go to one watch.
                amount, patch = inv.part_changes(line, api.get_watch(watch_id))
                api.add_cost(
                    watch_id,
                    amount_usd=amount,
                    category="part",
                    notes=f"{label} (from invoice {invoice_id})" if invoice_id else label,
                )
                if patch:
                    try:
                        api.update_watch(watch_id, patch)
                    except Exception as e:
                        shares = ", ".join(f"{k} = {v:.2f}" for k, v in patch.items())
                        raise RuntimeError(
                            f"The part cost was added to {watch_id}, but its shipping and customs shares "
                            f"were not. Set these on the Watch page instead of importing again: {shares}"
                        ) from e
                results.append({"ok": True, "label": label, "watch_id": watch_id, "action": "cost_added"})

        except Exception as e:
            log.error("import item failed: %s — %s", label, e, exc_info=True)
            results.append({"ok": False, "label": label, "error": str(e)})

    progress.progress(1.0, text="Done!")
    ok_count  = sum(1 for r in results if r["ok"])
    err_count = sum(1 for r in results if not r["ok"])
    log.info("import complete  ok=%d  errors=%d  invoice=%s", ok_count, err_count, invoice_id)
    st.cache_data.clear()
    st.session_state["import_results"] = results
    st.session_state["import_done"] = True
    st.rerun()


@st.cache_data(ttl=60, show_spinner=False)
def _existing_watches() -> list:
    """Full records: the duplicate check and merge preview need serial, prices and notes."""
    return api.export_watches()


def _usd(amount) -> str:
    return f"\\${amount:,.2f}"   # escaped: st.markdown reads bare $...$ as math


def _show_target_changes(watch: dict, patch: dict, extra_cost: float = 0):
    """Before/after for a watch this line would change, so no number moves unseen."""
    if watch.get("sale_price_usd"):
        st.warning("This watch is already sold. Importing this will change its recorded profit.")
    rows = [
        (field, watch.get(field), value) for field, value in patch.items()
        if field != "notes" and (watch.get(field) or 0) != (value or 0)
    ]
    if extra_cost:
        rows.append(("new part cost (USD)", None, extra_cost))
    if rows:
        st.dataframe(
            pd.DataFrame([(f, "—" if a is None else str(a), str(b)) for f, a, b in rows],
                         columns=["Field", "Now", "After import"]),
            hide_index=True, width="stretch",
        )


@st.cache_data(show_spinner=False)
def _parse_invoice(pdf_bytes: bytes) -> dict:
    client = _anthropic_client()
    import anthropic
    pdf_b64 = base64.standard_b64encode(pdf_bytes).decode("utf-8")
    msg = client.messages.create(
        model="claude-opus-4-5",
        max_tokens=4096,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "document",
                    "source": {
                        "type": "base64",
                        "media_type": "application/pdf",
                        "data": pdf_b64,
                    },
                },
                {"type": "text", "text": PARSE_PROMPT},
            ],
        }],
    )
    raw = msg.content[0].text.strip()
    # Strip markdown code fences if present
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    parsed = json.loads(raw.strip())
    log.info("_parse_invoice OK  invoice=%s  items=%d",
             parsed.get("invoice_id"), len(parsed.get("items", [])))
    return parsed


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------
st.set_page_config(page_title="Import Shipment", layout="wide", page_icon="📦")
st.title("📦 Import Shipment from PDF Invoice")

# ── Session state keys ──────────────────────────────────────────────────────
if "import_parsed" not in st.session_state:
    st.session_state["import_parsed"] = None     # raw dict from Claude
if "import_items" not in st.session_state:
    st.session_state["import_items"] = []        # list of per-item dicts (editable)
if "import_meta" not in st.session_state:
    st.session_state["import_meta"] = {}         # invoice_id, intl, customs, etc.
if "import_done" not in st.session_state:
    st.session_state["import_done"] = False

# ── Step indicator ──────────────────────────────────────────────────────────
phase = "upload"
if st.session_state["import_parsed"] is not None:
    phase = "review"
if st.session_state["import_done"]:
    phase = "done"

st.markdown(
    f"**Step 1 — Upload** {'✅' if phase in ('review','done') else '👈'}  ·  "
    f"**Step 2 — Review** {'✅' if phase == 'done' else ('👈' if phase == 'review' else '⬜')}  ·  "
    f"**Step 3 — Import** {'✅' if phase == 'done' else '⬜'}"
)
st.divider()

# ===========================================================================
# STEP 1 — UPLOAD
# ===========================================================================
if phase == "upload":
    uploaded = st.file_uploader("Upload Buyee invoice PDF", type=["pdf"])
    fx = st.number_input("USD/JPY exchange rate (e.g. 155.0)", min_value=50.0, max_value=300.0, value=150.0, step=0.5)

    if uploaded and st.button("Parse with Claude ✨", type="primary"):
        with st.spinner("Sending to Claude… this takes ~10 seconds"):
            try:
                result = _parse_invoice(uploaded.read())
            except Exception as e:
                st.error(f"Claude parse failed: {e}")
                st.stop()

        # Store invoice-level fields
        meta = {
            "invoice_id":     result.get("invoice_id") or "",
            "buyee_service_jpy": int(result.get("buyee_service_total_jpy") or 0),
            "clearance_jpy":     int(result.get("customs_clearance_jpy") or 0),
            "intl_shipping_jpy": int(result.get("intl_shipping_jpy") or 0),
            "customs_duty_jpy":  int(result.get("customs_duty_jpy") or 0),
            "other_fees_jpy":    int(result.get("other_fees_jpy") or 0),
            "grand_total_jpy":   int(result.get("grand_total_jpy") or 0),
            "fx_rate":           fx,
            "package_usd":       0.0,
        }
        st.session_state["import_meta"] = meta

        # Enrich each item with guessed values and editable defaults
        items = []
        raw_items = result.get("items", [])
        for raw in raw_items:
            ref = raw.get("reference") or ""
            brand = raw.get("brand") or _guess_brand(ref)
            collection = raw.get("collection") or _guess_collection(ref)
            is_watch = raw.get("item_type") == "watch"
            item = {
                # Classification
                "item_type":          raw.get("item_type", "watch"),
                "action":             "import" if is_watch else "part",
                # Identity
                "description_en":     raw.get("description_en", ""),
                "description_ja":     raw.get("description_ja", ""),
                "reference":          ref,
                "brand":              brand,
                "collection":         collection,
                "serial":             "",
                "notes":              raw.get("notes") or "",
                "record_notes":       inv.record_notes(raw, meta["invoice_id"]),
                # Costs JPY
                "auction_price_jpy":       int(raw.get("auction_price_jpy") or 0),
                "buyee_platform_jpy":      int(raw.get("buyee_plan_jpy") or 0),
                "buyee_inspection_jpy":    int(raw.get("buyee_service_jpy") or 0),
                "domestic_shipping_jpy":   int(raw.get("domestic_shipping_jpy") or 0),
                # Actual card charge for the item, 0 = unknown
                "charged_usd":             0.0,
                # Watch-specific
                "initial_status":     "received",
                "is_personal":        False,
                # Part-specific / merge
                "part_assign_to":     "",   # watch_id to attach as additional cost
                "merge_into":         "",   # watch_id to merge costs into
            }
            items.append(item)

        st.session_state["import_items"] = items
        st.session_state["import_parsed"] = result
        st.rerun()

# ===========================================================================
# STEP 2 — REVIEW
# ===========================================================================
elif phase == "review":
    meta = st.session_state["import_meta"]
    items = st.session_state["import_items"]

    invoice_id = meta.get("invoice_id", "")
    existing_watches, load_error = [], None
    try:
        existing_watches = _existing_watches()
    except Exception as e:
        load_error = e
    watches_by_id = {w["watch_id"]: w for w in existing_watches}
    watch_labels = {
        f"[{w['watch_id']}] {w.get('brand') or ''} {w.get('collection') or ''} {w.get('reference') or ''}": w["watch_id"]
        for w in existing_watches
    }

    st.subheader("Invoice summary")
    mc1, mc2 = st.columns(2)
    mc1.metric("Invoice", invoice_id or "—")
    mc2.metric("Grand Total", f"¥{meta['grand_total_jpy']:,}")
    if load_error:
        st.warning(f"Couldn't load existing watches, so duplicates can't be checked: {load_error}")
    before = inv.imported_before(existing_watches, invoice_id)
    if before:
        st.warning(
            f"Invoice {invoice_id} looks already imported. It is mentioned on: "
            + ", ".join(inv.describe(w) for w in before)
        )

    st.markdown("**Costs shared by the whole package (JPY)**")
    st.caption("Split across the lines by item price. Correct anything the PDF reader got wrong.")
    shared_inputs = [
        ("buyee_service_jpy", "Buyee service", "Only a fee charged once for the package. Per-item fees stay on their line."),
        ("clearance_jpy", "Customs clearance", "DHL normally charges ¥1,200 per package."),
        ("intl_shipping_jpy", "Intl shipping", None),
        ("customs_duty_jpy", "Duty", None),
        ("other_fees_jpy", "Other fees", "Anything else on the invoice. Counted with the Buyee fees."),
    ]
    for col, (key, label, help_text) in zip(st.columns(5), shared_inputs):
        meta[key] = col.number_input(label, value=meta[key], min_value=0, step=100, key=f"meta_{key}", help=help_text)
    shared_jpy = {
        "buyee": meta["buyee_service_jpy"] + meta["other_fees_jpy"],
        "clearance": meta["clearance_jpy"],
        "intl": meta["intl_shipping_jpy"],
        "duty": meta["customs_duty_jpy"],
    }

    fcol1, fcol2 = st.columns(2)
    meta["package_usd"] = fcol1.number_input(
        "Actual USD charged (0 = unknown)", value=meta["package_usd"], min_value=0.0, step=0.01,
        format="%.2f", key="package_usd",
        help="From the card statement. It covers everything on this invoice except items that have "
             "their own USD charge below. The real exchange rate is worked out from it.",
    )
    meta["fx_rate"] = fcol2.number_input(
        "Estimated rate (¥ per $1)", value=meta["fx_rate"], min_value=50.0, max_value=300.0,
        step=0.5, key="review_fx", help="Only used where no actual USD charge is entered.",
    )

    st.divider()
    st.subheader("Line items")
    slots = []   # per line: where its USD total and before/after go once costs are allocated

    for idx, item in enumerate(items):
        icon = "⌚" if item["item_type"] == "watch" else "🔩"
        label = f"{icon} **{idx+1}. {item['description_en'] or item['description_ja'] or 'Item'}**"
        if item["reference"]:
            label += f"  `{item['reference']}`"
        with st.expander(label, expanded=True):
            col_a, col_b = st.columns([2, 1])

            with col_a:
                # Action selector
                action_options = ["create new watch", "merge into existing watch", "add as cost to watch", "skip"]

                # Map stored action → display label
                _stored_to_label = {
                    "import": "create new watch",
                    "merge":  "merge into existing watch",
                    "part":   "add as cost to watch",
                    "skip":   "skip",
                }
                _label_to_stored = {v: k for k, v in _stored_to_label.items()}

                current_label = _stored_to_label.get(item["action"], action_options[0])
                if current_label not in action_options:
                    current_label = action_options[0]

                chosen_action = st.radio(
                    "Action",
                    action_options,
                    index=action_options.index(current_label),
                    key=f"action_{idx}",
                    horizontal=True,
                )
                item["action"] = _label_to_stored.get(chosen_action, "skip")

                if item["action"] == "import":
                    c1, c2, c3 = st.columns(3)
                    item["brand"] = c1.selectbox(
                        "Brand", BRANDS,
                        index=BRANDS.index(item["brand"]) if item["brand"] in BRANDS else 0,
                        key=f"brand_{idx}",
                    )
                    item["collection"] = c2.text_input("Collection", value=item["collection"], key=f"coll_{idx}")
                    item["reference"] = c3.text_input("Reference", value=item["reference"], key=f"ref_{idx}")

                    sc1, sc2 = st.columns(2)
                    status_opts = [s for s in VALID_STATUSES if s not in ("sold", "shipped")]
                    item["initial_status"] = sc1.selectbox(
                        "Initial status",
                        status_opts,
                        index=status_opts.index(item["initial_status"]) if item["initial_status"] in status_opts else status_opts.index("received"),
                        format_func=lambda s: STATUS_LABELS.get(s, s),
                        key=f"status_{idx}",
                    )
                    item["serial"] = sc2.text_input("Serial", value=item["serial"], key=f"serial_{idx}")
                    item["is_personal"] = st.checkbox("Personal", value=item["is_personal"], key=f"personal_{idx}")
                    item["record_notes"] = st.text_area("Notes", value=item["record_notes"], key=f"notes_{idx}", height=80)

                elif item["action"] == "merge":
                    if watch_labels:
                        chosen_label = st.selectbox(
                            "Merge costs into watch",
                            ["— select —"] + list(watch_labels.keys()),
                            key=f"mergewatch_{idx}",
                            help="Replaces the cost fields on the existing watch with this invoice's. No new watch is created.",
                        )
                        item["merge_into"] = watch_labels.get(chosen_label, "")
                    else:
                        st.warning("No existing watches found.")

                elif item["action"] == "part":
                    if watch_labels:
                        chosen_label = st.selectbox(
                            "Assign cost to watch",
                            ["— select —"] + list(watch_labels.keys()),
                            key=f"partwatch_{idx}",
                            help="The part and its Buyee fees become a cost record. Its shares of "
                                 "clearance, shipping and duty are added to the watch's own fee fields.",
                        )
                        item["part_assign_to"] = watch_labels.get(chosen_label, "")
                    else:
                        st.warning("No watches found to assign this cost to.")

                detail_slot = st.container()

                if item["notes"]:
                    st.caption(f"📎 {item['notes']}")
                if item["description_ja"]:
                    st.caption(f"🇯🇵 {item['description_ja']}")

            with col_b:
                st.markdown("**Costs (JPY)**")
                item["auction_price_jpy"]     = st.number_input("Auction price", value=item["auction_price_jpy"], min_value=0, step=100, key=f"auction_{idx}")
                item["buyee_platform_jpy"]     = st.number_input("Plan fee", value=item["buyee_platform_jpy"], min_value=0, step=100, key=f"plan_{idx}")
                item["buyee_inspection_jpy"]   = st.number_input("Service fee", value=item["buyee_inspection_jpy"], min_value=0, step=100, key=f"svc_{idx}")
                item["domestic_shipping_jpy"]  = st.number_input("Dom. shipping", value=item["domestic_shipping_jpy"], min_value=0, step=100, key=f"domship_{idx}")
                item["charged_usd"] = st.number_input(
                    "Item USD charged (0 = unknown)", value=item["charged_usd"], min_value=0.0, step=0.01,
                    format="%.2f", key=f"charged_{idx}",
                    help="Actual card charge for this item alone, if it was charged separately.",
                )
                total_slot = st.container()
            slots.append((detail_slot, total_slot))

    # ── Allocation ─────────────────────────────────────────────────────────
    plan = inv.plan_costs(
        [{
            "price_jpy": i["auction_price_jpy"],
            "fees_jpy": i["buyee_platform_jpy"] + i["buyee_inspection_jpy"] + i["domestic_shipping_jpy"],
            "charged_usd": i["charged_usd"],
        } for i in items],
        shared_jpy, meta["fx_rate"], meta["package_usd"],
    )
    lines = plan["lines"]
    buyee_jpy = inv.split(shared_jpy["buyee"], [i["auction_price_jpy"] for i in items])

    st.divider()
    st.subheader("Shared cost allocation (USD)")
    if plan["source"] == "actual":
        st.caption(f"Actual rate: ¥{plan['rate']:,.2f} per \\$1, from the USD charge you entered.")
    else:
        st.caption(f"Estimated rate: ¥{plan['rate']:,.2f} per \\$1. These records will be marked as estimates.")
    odd = {l["rate"] for l in lines if l["source"] == "actual" and l["rate"]
           and abs(l["rate"] / meta["fx_rate"] - 1) > 0.2}
    if odd:
        st.warning(
            "A USD charge gives an unusual rate (" + ", ".join(f"¥{r:,.2f}" for r in sorted(odd))
            + f" per \\$1, against the estimate of ¥{meta['fx_rate']:,.2f}). Check the amounts."
        )

    base = pd.DataFrame([
        {"Line": f"{n}. {i['description_en'] or i['reference'] or 'Item'}", **{k: l[k] for k in inv.SHARED}}
        for n, (i, l) in enumerate(zip(items, lines), 1)
    ], columns=["Line", *inv.SHARED])
    st.caption("Edit any share if needed. Changing a cost, price or rate above recalculates this table.")
    # The key follows the calculated numbers, so hand edits never survive onto a new calculation.
    edit_key = f"alloc_{hash(tuple(l[k] for l in lines for k in inv.SHARED))}_{st.session_state.get('alloc_reset', 0)}"
    edited = st.data_editor(
        base, key=edit_key, hide_index=True, width="stretch", disabled=["Line"], num_rows="fixed",
        column_config={k: st.column_config.NumberColumn(label, min_value=0.0, step=0.01, format="%.2f")
                       for k, label in inv.SHARED.items()},
    )
    for line, row in zip(lines, edited.to_dict("records")):
        for k in inv.SHARED:
            line[k] = 0.0 if pd.isna(row[k]) else round(float(row[k]), 2)

    gaps = inv.share_gaps(lines, plan["shared"])
    if gaps:
        st.error("The edited shares no longer add up to the invoice: " + ", ".join(
            f"{inv.SHARED[k]} is {_usd(abs(v))} {'short' if v > 0 else 'over'}" for k, v in gaps.items()))
        if st.button("Reset allocation"):
            st.session_state["alloc_reset"] = st.session_state.get("alloc_reset", 0) + 1
            st.rerun()
    else:
        skipped = sum(inv.line_total(l) for i, l in zip(items, lines) if i["action"] == "skip")
        st.markdown(f"**All lines add up to {_usd(plan['total'])}**"
                    + (f", of which {_usd(skipped)} is on skipped lines and won't be recorded." if skipped else "."))

    lines_jpy = sum(shared_jpy.values()) + sum(
        i["auction_price_jpy"] + i["buyee_platform_jpy"] + i["buyee_inspection_jpy"] + i["domestic_shipping_jpy"]
        for i in items)
    if meta["grand_total_jpy"] and lines_jpy != meta["grand_total_jpy"]:
        st.warning(
            f"The costs above total ¥{lines_jpy:,}, but the invoice says ¥{meta['grand_total_jpy']:,} "
            f"(difference ¥{meta['grand_total_jpy'] - lines_jpy:,}). Check for a missing or double-counted fee."
        )

    # Fill in each line's total, duplicate warning and before/after, now that costs are known
    for item, line, share, (detail_slot, total_slot) in zip(items, lines, buyee_jpy, slots):
        total_slot.metric("Line total (USD)", f"${inv.line_total(line):,.2f}",
                          help="Item, its Buyee fees and its share of the package costs.")
        total_slot.caption(f"{'Actual' if line['source'] == 'actual' else 'Estimated'} rate: ¥{line['rate']:,.2f}")
        with detail_slot:
            if item["action"] == "import":
                dupes = inv.find_duplicates(existing_watches, item["reference"], item["serial"],
                                            item["auction_price_jpy"],
                                            line["auction"] if line["source"] == "actual" else 0)
                if dupes:
                    st.warning("Possible duplicate of " + ", ".join(inv.describe(w) for w in dupes)
                               + ". You can still create it if this is a different piece.")
            elif item["action"] == "merge" and item["merge_into"] in watches_by_id:
                target = watches_by_id[item["merge_into"]]
                _show_target_changes(target, inv.merge_patch(item, line, target, invoice_id, share))
            elif item["action"] == "part" and item["part_assign_to"] in watches_by_id:
                target = watches_by_id[item["part_assign_to"]]
                amount, patch = inv.part_changes(line, target)
                _show_target_changes(target, patch, amount)

    # Save updated items back (widgets wrote into item dicts directly via mutable refs)
    st.session_state["import_items"] = items

    st.divider()

    # Summary of what will happen
    to_import = [i for i in items if i["action"] == "import"]
    to_merge  = [i for i in items if i["action"] == "merge"]
    to_part   = [i for i in items if i["action"] == "part"]
    to_skip   = [i for i in items if i["action"] == "skip"]
    st.markdown(
        f"**Ready:** {len(to_import)} new watch(es)  ·  "
        f"{len(to_merge)} merge(s)  ·  "
        f"{len(to_part)} part cost(s)  ·  "
        f"{len(to_skip)} skipped"
    )

    # Stop here rather than half-way: a line that fails mid-import can't be retried on its own
    unassigned = [str(n) for n, i in enumerate(items, 1)
                  if (i["action"] == "merge" and not i["merge_into"])
                  or (i["action"] == "part" and not i["part_assign_to"])]
    if unassigned:
        st.info(f"Pick a watch for line {', '.join(unassigned)}, or set it to skip, to import.")

    col_back, col_go = st.columns([1, 3])
    with col_back:
        if st.button("← Start over"):
            st.session_state["import_parsed"] = None
            st.session_state["import_items"] = []
            st.session_state["import_meta"] = {}
            st.rerun()
    with col_go:
        nothing_to_do = (len(to_import) == 0 and len(to_merge) == 0 and len(to_part) == 0)
        if st.button("Import now 🚀", type="primary", disabled=nothing_to_do or bool(gaps) or bool(unassigned)):
            log.info("import started  new=%d merge=%d parts=%d  invoice=%s",
                     len(to_import), len(to_merge), len(to_part),
                     meta.get("invoice_id"))
            _run_import(items, lines, buyee_jpy, meta)

# ===========================================================================
# STEP 3 — DONE
# ===========================================================================
elif phase == "done":
    st.success("Import complete! ✅")
    results = st.session_state.get("import_results", [])
    _action_tag = {"created": "new watch", "merged": "merged", "cost_added": "cost added"}
    for r in results:
        if r["ok"]:
            tag = _action_tag.get(r.get("action", ""), r.get("action", ""))
            st.markdown(f"✅ {r['label']} → `{r.get('watch_id','')}` _{tag}_")
        else:
            st.markdown(f"❌ {r['label']} — {r['error']}")

    if st.button("Import another invoice"):
        for key in ["import_parsed", "import_items", "import_meta", "import_done", "import_results"]:
            st.session_state.pop(key, None)
        st.rerun()
