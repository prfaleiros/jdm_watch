import streamlit as st
import pandas as pd
from decimal import Decimal, ROUND_HALF_UP
from datetime import date as date_type
import api
from constants import (
    VALID_STATUSES, STATUS_LABELS, ACTIVE_STATUSES,
    PHOTO_SLOTS, CASE_MATERIALS, CRYSTAL_TYPES, BRACELET_MATERIALS,
    COST_CATEGORIES, BRANDS, CALIBER_HINTS,
    SHIPPING_LABEL_SOURCES, SHIPPING_LABEL_SOURCE_LABELS,
)
import fees
import listing
import metrics
import record_fields
from logger import log
from watch_picker import watch_picker, reset_picker
import photo_manager as pm


# ── Pitch generation (Streamlit-side Claude call) ──────────────────────────────

def _generate_pitch(watch: dict) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=st.secrets["ANTHROPIC_API_KEY"])

    ref        = watch.get("reference", "")
    brand      = watch.get("brand", "")
    collection = watch.get("collection", "")
    material   = watch.get("case_material", "")
    solar      = watch.get("solar", False)
    radio      = watch.get("radio_sync", False)
    color      = watch.get("color", "")
    diameter   = watch.get("diameter_mm", "")
    condition  = watch.get("condition_notes", "")

    # Look up the best matching caliber hint
    hint = ""
    for prefix, text in CALIBER_HINTS.items():
        if ref.upper().startswith(prefix.upper()):
            hint = f"\nCaliber note: {text}"
            break

    features = []
    if solar:    features.append("Solar powered (light-harvesting, no battery)")
    if radio:    features.append("Radio-controlled (self-setting, atomic accuracy)")
    if material == "Titanium": features.append("Titanium case (lightweight, hypoallergenic)")
    elif material:             features.append(f"{material} case")

    prompt = (
        f"Write a 3–4 sentence 'why buy this watch' pitch for a JDM watch listing.\n\n"
        f"Watch: {brand} {collection} {ref}\n"
        + (f"Dial: {color}\n" if color else "")
        + (f"Size: {diameter}mm\n" if diameter else "")
        + (f"Notable features: {', '.join(features)}\n" if features else "")
        + hint + "\n"
        + (f"Condition: {condition}\n" if condition else "")
        + "\n"
        "Tone: educational and genuinely enthusiastic — help the buyer understand "
        "why this piece is interesting, not just what it is. Lead with the most "
        "unique or impressive aspect.\n"
        "Rules:\n"
        "• Do NOT mention features the watch doesn't have.\n"
        "• Do NOT make geographic coverage claims for radio signals.\n"
        "• No bullet points — flowing prose only.\n"
        "• 3–4 sentences max."
    )

    msg = client.messages.create(
        model="claude-haiku-4-5",
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )
    return msg.content[0].text.strip()


# ── Photo-first spec identification (Streamlit-side Claude call) ───────────────

LOOKUP_PROMPT_PHOTO = """You are a watch identification expert specializing in Japanese domestic market (JDM) watches.

You are given one or more photos of a watch, plus any existing attributes already recorded for it (treat these as context hints, not ground truth).

Your task: study the photos to identify the exact model, read visible text from the caseback or dial, and return all specifications you can determine.

Return ONLY valid JSON — no markdown, no explanation — with this exact structure:
{
  "notes": "any caveats, identification uncertainty, or notable observations",
  "identified_reference": "7B24-0BH0",
  "identified_brand": "Seiko",
  "discrepancies": [],
  "specs": {
    "reference":         {"value": "7B24-0BH0",           "confidence": "certain",  "source": "caseback"},
    "collection":        {"value": "Brightz",              "confidence": "certain",  "source": "caliber_knowledge"},
    "jdm_model":         {"value": "SACM171",              "confidence": "likely",   "source": "caliber_knowledge"},
    "movement_type":     {"value": "Solar Radio Quartz",   "confidence": "certain",  "source": "caliber_knowledge"},
    "solar":             {"value": true,                   "confidence": "certain",  "source": "dial"},
    "radio_sync":        {"value": true,                   "confidence": "certain",  "source": "caliber_knowledge"},
    "diameter_mm":       {"value": 38.5,                   "confidence": "likely",   "source": "caliber_knowledge"},
    "thickness_mm":      {"value": 10.5,                   "confidence": "likely",   "source": "caliber_knowledge"},
    "lug_width_mm":      {"value": 20.0,                   "confidence": "likely",   "source": "caliber_knowledge"},
    "case_material":     {"value": "Stainless Steel",      "confidence": "certain",  "source": "caseback"},
    "crystal_type":      {"value": "Hardlex",              "confidence": "certain",  "source": "caliber_knowledge"},
    "color":             {"value": "Blue",                 "confidence": "certain",  "source": "dial"},
    "bracelet_material": {"value": "Stainless Steel",      "confidence": "certain",  "source": "caseback"},
    "water_resistance":  {"value": "100m",                 "confidence": "certain",  "source": "caseback"},
    "jewel_count":       {"value": 0,                      "confidence": "certain",  "source": "caliber_knowledge"},
    "power_reserve":     {"value": "Indefinite (Solar)",   "confidence": "certain",  "source": "caliber_knowledge"}
  }
}

Source values:
- "caseback": text/markings read directly from the caseback photo
- "dial": read from the dial photo
- "box_papers": read from box or papers photo
- "caliber_knowledge": derived from your training data for this caliber/reference
- "context_attribute": taken from the existing watch record provided as context

Confidence levels:
- "certain": read directly from a photo, or definitively documented for this specific reference
- "likely": well-documented but may vary by production run or regional variant
- "uncertain": educated guess — always flag

Critical rules:
- NEVER include lug_to_lug_mm — always measured manually, never guessed
- If the reference is not readable from any photo, set "identified_reference" to null and
  mark the reference spec as "uncertain"
- If photos contradict the existing record, add a plain-English entry to "discrepancies"
- Never fabricate specs for a reference you don't actually recognise — mark unknown fields
  as "uncertain" with source "caliber_knowledge"
- jewel_count: 0 for quartz; omit entirely if you cannot determine it
- solar / radio_sync: always boolean true/false, never strings
- diameter_mm, thickness_mm, lug_width_mm: numbers, not strings
- power_reserve: plain text ("40h", "Indefinite (Solar)", "6 months (Kinetic)", etc.)
"""


def _identify_from_photos(watch: dict, photos: list) -> dict:
    """Photo-first watch identification.

    photos: list of (bytes, mime_type) tuples — first photo should ideally be caseback.
    watch:  existing watch record used as context/cross-check, not as truth.
    """
    import anthropic, base64, json as _json
    client = anthropic.Anthropic(api_key=st.secrets["ANTHROPIC_API_KEY"])

    # Build content: all photo blocks first, then context text + prompt
    content = []
    for photo_bytes, photo_mime in photos:
        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": photo_mime,
                "data": base64.standard_b64encode(photo_bytes).decode(),
            },
        })

    # Build context from existing watch attributes (non-empty only)
    ctx_fields = [
        "brand", "collection", "reference", "jdm_model", "case_material",
        "color", "solar", "radio_sync", "diameter_mm", "crystal_type",
        "bracelet_material", "water_resistance", "movement_type",
    ]
    ctx_lines = ["Existing watch record (context / cross-check only — photos are primary truth):"]
    for f in ctx_fields:
        val = watch.get(f)
        if val is not None and val != "" and val is not False:
            ctx_lines.append(f"  {f}: {val}")

    content.append({
        "type": "text",
        "text": "\n".join(ctx_lines) + "\n\n" + LOOKUP_PROMPT_PHOTO,
    })

    msg = client.messages.create(
        model="claude-opus-4-5",
        max_tokens=1500,
        messages=[{"role": "user", "content": content}],
    )
    raw = msg.content[0].text.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    result = _json.loads(raw.strip())
    log.info(
        "photo lookup OK  watch=%s  identified_ref=%s  fields=%d",
        watch.get("watch_id", "?"),
        result.get("identified_reference"),
        len(result.get("specs", {})),
    )
    return result

st.set_page_config(page_title="Watch Detail", layout="wide", page_icon="⌚")


# ── Watch selector ────────────────────────────────────────────────────────────
# No dropdown: with dozens of watches, pick from the shared clickable list. The selection
# lives in session state (also set by the Inventory list and New Watch), so this page
# reopens on the last watch; "← All watches" returns to the list.

watch_id = st.session_state.get("selected_watch_id")

if not watch_id:
    st.title("Watches")

    @st.cache_data(ttl=30)
    def load_list():
        return api.list_watches()

    try:
        all_watches = load_list()
    except Exception as e:
        st.error(f"Could not load watch list: {e}")
        st.stop()

    picked = watch_picker(all_watches, key="watchpage", empty_msg="No watches in inventory.")
    if picked:
        st.session_state["selected_watch_id"] = picked[0]
        st.rerun()
    st.stop()

if st.button("← All watches"):
    st.session_state.pop("selected_watch_id", None)
    reset_picker("watchpage")
    st.rerun()


# ── Load full watch record ────────────────────────────────────────────────────

try:
    watch = api.get_watch(watch_id)
except Exception as e:
    st.error(f"Could not load watch {watch_id}: {e}")
    st.stop()

try:
    cfg = fees.load_cfg()
except Exception as e:
    st.error(f"Could not load pricing config: {e}")
    st.stop()

transitions = watch.get("transitions", [])
costs = watch.get("additional_costs", [])

# Header
personal_badge = " 🔒 Personal" if metrics.is_personal(watch) else ""
status_label = STATUS_LABELS.get(watch["current_status"], watch["current_status"])
header_cost_basis = watch.get("total_cost_basis_usd") or watch.get("total_landed_cost_usd") or 0

hdr_img, hdr_text = st.columns([1, 6])
if watch.get("thumbnail_url"):
    hdr_img.image(watch["thumbnail_url"], width=90)
with hdr_text:
    st.markdown(
        f"## {watch.get('brand','')} {watch.get('collection','')} {watch.get('jdm_model','')}"
        f"&nbsp;&nbsp;<span style='font-size:0.85em;color:gray'>{watch.get('reference','')}{personal_badge}</span>",
        unsafe_allow_html=True,
    )
    listed_str = f"  ·  Listed: **{watch['listed_date']}**" if watch.get("listed_date") else ""
    st.caption(
        f"Status: **{status_label}**  ·  ID: `{watch_id}`  ·  "
        f"Cost: **${header_cost_basis:,.2f}**{listed_str}"
    )

st.divider()


# ── Tabs ──────────────────────────────────────────────────────────────────────

tab_overview, tab_edit, tab_transitions, tab_costs, tab_photos, tab_listing, tab_admin = st.tabs(
    ["Overview", "Edit", "Transitions", "Costs", "Photos", "Listing", "Admin"]
)


# ── Overview ──────────────────────────────────────────────────────────────────

with tab_overview:
    col_specs, col_costs = st.columns(2)

    with col_specs:
        st.subheader("Specifications")
        specs = {
            "Brand":          watch.get("brand"),
            "Collection":     watch.get("collection"),
            "Reference":      watch.get("reference"),
            "JDM Model":      watch.get("jdm_model"),
            "Serial":         watch.get("serial"),
            "Case Material":  watch.get("case_material"),
            "Diameter":       f"{watch['diameter_mm']} mm" if watch.get("diameter_mm") else None,
            "Lug to Lug":     f"{watch['lug_to_lug_mm']} mm" if watch.get("lug_to_lug_mm") else None,
            "Thickness":      f"{watch['thickness_mm']} mm" if watch.get("thickness_mm") else None,
            "Lug Width":      f"{watch['lug_width_mm']} mm" if watch.get("lug_width_mm") else None,
            "Dial Color":     watch.get("color"),
            "Movement":       watch.get("movement_type"),
            "Crystal":        watch.get("crystal_type"),
            "Bracelet":       watch.get("bracelet_material"),
            "Water Resist.":  watch.get("water_resistance"),
            "Power Reserve":  watch.get("power_reserve"),
            "Jewels":         f"{watch['jewel_count']}J" if watch.get("jewel_count") else None,
            "Solar":          "Yes" if watch.get("solar") else None,
            "Radio Sync":     "Yes" if watch.get("radio_sync") else None,
            "Caliber":        watch.get("caliber"),
            "Case Code":      watch.get("case_code"),
            "Case Shape":     watch.get("case_shape"),
            "Bracelet Type":  watch.get("bracelet_type"),
            "Fits Wrist":     f"up to {watch['wrist_size_cm']} cm" if watch.get("wrist_size_cm") else None,
            "Spare Links":    str(watch["spare_links"]) if watch.get("spare_links") is not None else None,
            "Produced":       record_fields.production(watch),
            "Box and Papers": record_fields.BOX_PAPERS_LABELS.get(watch["box_papers"]) if watch.get("box_papers") else None,
            "List Price":     f"\\${watch['list_price_usd']:,.2f}" if watch.get("list_price_usd") else None,
        }
        for label, value in specs.items():
            if value:
                st.markdown(f"**{label}:** {value}")

    with col_costs:
        st.subheader("Cost Breakdown")
        # Same rule as costs.auction_usd(): an actual card charge replaces the entered price.
        auction_usd = watch.get("auction_charged_usd") or watch.get("auction_price_usd") or 0
        auction_jpy = watch.get("auction_price_jpy") or 0
        customs = watch.get("customs_duty_usd") or 0
        clearance = watch.get("customs_clearance_usd") or 0
        fx_estimated = watch.get("fx_rate_source") == "estimate"
        intl_ship = watch.get("intl_shipping_usd") or 0
        presale = watch.get("total_presale_costs_usd") or 0
        additional = watch.get("total_additional_costs_usd") or 0
        labor_hrs = watch.get("total_labor_hours") or 0

        # Prefer the real card-charge amount over an estimate derived from the auction's own
        # rate — Buyee fees are often charged separately, at a different FX rate, and that
        # rate genuinely drifts over time (this business has seen ~150 to ~155 JPY/USD).
        buyee_fees_actual = watch.get("buyee_fees_usd")
        if buyee_fees_actual is not None:
            buyee_usd = float(buyee_fees_actual)
            buyee_is_estimate = fx_estimated
        else:
            jpy_rate = auction_usd / auction_jpy if auction_jpy else 0
            buyee_jpy = (
                (watch.get("buyee_platform_jpy") or 0)
                + (watch.get("buyee_inspection_jpy") or 0)
                + (watch.get("domestic_shipping_jpy") or 0)
            )
            buyee_usd = buyee_jpy * jpy_rate if jpy_rate else 0
            buyee_is_estimate = True

        buyee_label = f"~${buyee_usd:,.2f} (estimated)" if buyee_is_estimate else f"${buyee_usd:,.2f}"

        rows = [
            ("Auction (JPY)", f"¥{auction_jpy:,.0f}" if auction_jpy else "—"),
            ("Auction (USD)", (f"~${auction_usd:,.2f} (estimated)" if fx_estimated else f"${auction_usd:,.2f}")
                              if auction_usd else "—"),
            *([("Exchange Rate", f"¥{float(watch['fx_rate_effective']):,.2f} per $1 "
                                 f"({'default rate' if fx_estimated else 'actual charge'})")]
              if watch.get("fx_rate_effective") else []),
            ("Buyee Fees", buyee_label if buyee_usd else "—"),
            ("Customs Duty", f"${customs:,.2f}" if customs else "—"),
            ("Customs Clearance", f"${clearance:,.2f}" if clearance else "—"),
            ("Intl Shipping (alloc.)", f"${intl_ship:,.2f}" if intl_ship else "—"),
            ("Pre-sale Costs (parts/repair)", f"${presale:,.2f}" if presale else "—"),
            ("Additional Costs (all, incl. pre-sale)", f"${additional:,.2f}" if additional else "—"),
            ("Labor", f"{labor_hrs:.2g} hrs"),
        ]
        cost_df = pd.DataFrame(rows, columns=["Item", "Amount"])
        st.dataframe(cost_df, hide_index=True, width='stretch')

        cost_basis = watch.get("total_cost_basis_usd") or watch.get("total_landed_cost_usd") or 0
        cbm1, cbm2 = st.columns(2)
        cbm1.metric("Landed (acquisition only)", f"${watch.get('total_landed_cost_usd') or 0:,.2f}")
        cbm2.metric("Cost Basis (landed + pre-sale)", f"${cost_basis:,.2f}")

        if watch.get("sale_price_usd"):
            st.divider()
            net = watch.get("net_profit_usd")
            sc1, sc2 = st.columns(2)
            sc1.metric("Sale Price", f"${watch['sale_price_usd']:,.2f}")
            if net is not None:
                sc2.metric("Net Profit", f"${net:,.2f}", delta=f"${net - cost_basis:,.2f} vs cost basis")

    if watch.get("notes"):
        st.divider()
        st.subheader("Notes")
        st.markdown(watch["notes"])


# ── Edit ──────────────────────────────────────────────────────────────────────

with tab_edit:
    # ── Photo-first spec identification ───────────────────────────────────────
    with st.expander("🔍 Identify from photos", expanded=False):
        st.caption(
            "Upload caseback and/or dial photos — Claude reads the reference, identifies the model, "
            "and proposes specs from the photos. Existing attributes are used as context and cross-checked. "
            "**lug-to-lug is always excluded** — measure it yourself. "
            "Photos are saved to S3 and selectable as the inventory thumbnail."
        )
        lu_photos = st.file_uploader(
            "Photos — caseback first, then dial (JPEG recommended)",
            type=["jpg", "jpeg", "png"],
            accept_multiple_files=True,
            key="lookup_photos",
        )

        if lu_photos and st.button("Identify from photos ✨", key="lookup_btn"):
            if "ANTHROPIC_API_KEY" not in st.secrets:
                st.error("ANTHROPIC_API_KEY not set in secrets.toml.")
            else:
                # Step 1: upload photos to S3 so they persist on the watch record
                uploaded_keys = []
                with st.spinner(f"Uploading {len(lu_photos)} photo(s) to S3…"):
                    for i, f in enumerate(lu_photos):
                        ext      = f.name.rsplit(".", 1)[-1].lower() if "." in f.name else "jpg"
                        filename = f"lookup_{i + 1:02d}.{ext}"
                        try:
                            ctype = f.type or "image/jpeg"
                            upload_url = api.get_upload_url(watch_id, filename, ctype)
                            api.upload_photo(upload_url, f.getvalue(), ctype)
                            s3_key = f"photos/{watch_id}/{filename}"
                            uploaded_keys.append(s3_key)
                            log.info("lookup photo uploaded: %s", s3_key)
                        except Exception as e:
                            st.warning(f"Could not upload {f.name} to S3: {e}")

                # Step 2: pass photos to Claude for identification
                with st.spinner(f"Identifying watch from {len(lu_photos)} photo(s)…"):
                    try:
                        photos_data = [(f.getvalue(), f.type or "image/jpeg") for f in lu_photos]
                        result = _identify_from_photos(watch, photos_data)
                        st.session_state["lookup_result"]   = result
                        st.session_state["lookup_watch_id"] = watch_id
                        st.session_state["lookup_s3_keys"]  = uploaded_keys
                        st.cache_data.clear()   # so Photos tab picks up the new files
                    except Exception as e:
                        st.error(f"Identification failed: {e}")
                        log.error("photo lookup failed for %s: %s", watch_id, e)

        # ── Review UI ────────────────────────────────────────────────────────
        result = st.session_state.get("lookup_result")
        if result and st.session_state.get("lookup_watch_id") == watch_id:

            # Identified identity banner
            id_ref   = result.get("identified_reference")
            id_brand = result.get("identified_brand")
            if id_ref or id_brand:
                st.success(f"📸 Identified: **{id_brand or '?'}** · ref **{id_ref or 'not readable'}**")

            if result.get("notes"):
                st.info(f"ℹ️ {result['notes']}")

            # Discrepancy warnings
            for d in result.get("discrepancies", []):
                st.warning(f"⚠️ {d}")

            specs_found = result.get("specs", {})
            if not specs_found:
                st.warning("No specs returned.")
            else:
                _CONF_ICON   = {"certain": "✅", "likely": "🟡", "uncertain": "⚠️"}
                _SOURCE_ICON = {
                    "caseback":          "🔩",
                    "dial":              "🕐",
                    "box_papers":        "📋",
                    "caliber_knowledge": "📚",
                    "context_attribute": "📝",
                }
                _FIELD_LABELS = {
                    "reference": "Reference", "collection": "Collection",
                    "jdm_model": "JDM Model", "movement_type": "Movement Type",
                    "solar": "Solar", "radio_sync": "Radio Sync",
                    "diameter_mm": "Diameter (mm)", "thickness_mm": "Thickness (mm)",
                    "lug_width_mm": "Lug Width (mm)", "case_material": "Case Material",
                    "crystal_type": "Crystal", "color": "Dial Color",
                    "bracelet_material": "Bracelet Material",
                    "water_resistance": "Water Resistance",
                    "jewel_count": "Jewels", "power_reserve": "Power Reserve",
                }

                st.markdown("**Proposed values** — check the ones you want to apply:")
                selected = {}
                for field, item in specs_found.items():
                    conf        = item.get("confidence", "uncertain")
                    value       = item.get("value")
                    src         = item.get("source", "")
                    conf_icon   = _CONF_ICON.get(conf, "⚠️")
                    src_icon    = _SOURCE_ICON.get(src, "")
                    label       = _FIELD_LABELS.get(field, field)
                    display_val = "Yes" if value is True else ("No" if value is False else str(value))
                    checked     = conf != "uncertain"
                    if st.checkbox(
                        f"{conf_icon}{src_icon} {label}: {display_val}  ({conf})",
                        value=checked, key=f"lu_{field}",
                    ):
                        selected[field] = value

                # Thumbnail selection (only when photos were uploaded this session)
                uploaded_keys = st.session_state.get("lookup_s3_keys", [])
                thumb_sel = None
                if uploaded_keys:
                    st.markdown("---")
                    st.markdown("**Set thumbnail** for inventory view:")
                    thumb_options = ["— keep current —"] + [k.split("/")[-1] for k in uploaded_keys]
                    thumb_sel = st.radio(
                        "Thumbnail", thumb_options, horizontal=True, key="lookup_thumb",
                    )

                if selected and st.button("Apply selected ✓", type="primary", key="apply_lookup"):
                    payload = {f: v for f, v in selected.items() if v is not None}
                    if thumb_sel and thumb_sel != "— keep current —":
                        idx = [k.split("/")[-1] for k in uploaded_keys].index(thumb_sel)
                        payload["thumbnail_key"] = uploaded_keys[idx]
                    try:
                        api.update_watch(watch_id, payload)
                        st.cache_data.clear()
                        st.session_state.pop("lookup_result", None)
                        st.session_state.pop("lookup_s3_keys", None)
                        st.success(f"Applied {len(selected)} field(s).")
                        log.info("photo lookup applied %d fields to %s", len(payload), watch_id)
                        st.rerun()
                    except Exception as e:
                        st.error(f"Apply failed: {e}")

    def _select(col, label, choices, field):
        opts = record_fields.options(choices, watch.get(field))
        return col.selectbox(label, opts, index=opts.index(watch.get(field) or ""))

    st.divider()
    with st.form("edit_watch"):
        st.subheader("Identity")
        ec1, ec2, ec3 = st.columns(3)
        brand      = _select(ec1, "Brand", BRANDS, "brand")
        collection = ec2.text_input("Collection", value=watch.get("collection",""))
        reference  = ec3.text_input("Reference", value=watch.get("reference",""))

        ec4, ec5 = st.columns(2)
        jdm_model = ec4.text_input("JDM Model", value=watch.get("jdm_model",""))
        serial    = ec5.text_input("Serial", value=watch.get("serial",""))

        st.subheader("Specifications")
        sc1, sc2, sc3, sc4 = st.columns(4)
        diameter    = sc1.number_input("Diameter (mm)",    value=float(watch.get("diameter_mm") or 0),    step=0.1, format="%.1f")
        lug_to_lug  = sc2.number_input("Lug to Lug (mm)", value=float(watch.get("lug_to_lug_mm") or 0),  step=0.1, format="%.1f")
        thickness   = sc3.number_input("Thickness (mm)",   value=float(watch.get("thickness_mm") or 0),   step=0.1, format="%.1f")
        lug_width   = sc4.number_input("Lug Width (mm)",   value=float(watch.get("lug_width_mm") or 0),   step=0.5, format="%.1f")

        sc5, sc6, sc7, sc8 = st.columns(4)
        case_mat     = _select(sc5, "Case Material", CASE_MATERIALS, "case_material")
        color        = sc6.text_input("Dial Color", value=watch.get("color",""))
        solar        = sc7.checkbox("Solar", value=bool(watch.get("solar")))
        radio_sync   = sc8.checkbox("Radio Sync", value=bool(watch.get("radio_sync")))

        sc9, sc10, sc11 = st.columns(3)
        crystal_type  = _select(sc9, "Crystal", CRYSTAL_TYPES, "crystal_type")
        bracelet_mat  = _select(sc10, "Bracelet Material", BRACELET_MATERIALS, "bracelet_material")
        water_res     = sc11.text_input("Water Resistance", value=watch.get("water_resistance",""), placeholder="100m, 200m, 10 bar…")

        sc12, sc13, sc14 = st.columns(3)
        movement_type = sc12.text_input("Movement Type", value=watch.get("movement_type",""), placeholder="Solar Quartz, Automatic…")
        jewel_count   = sc13.number_input("Jewels", value=int(watch.get("jewel_count") or 0), min_value=0, step=1,
                                          help="0 for quartz. Leave 0 if not applicable.")
        power_reserve = sc14.text_input("Power Reserve", value=watch.get("power_reserve",""), placeholder="40h, 6 months, Indefinite…")

        details = record_fields.inputs(watch, f"edit_{watch_id}")

        st.subheader("Purchase Costs")
        pc1, pc2, pc3 = st.columns(3)
        auction_jpy  = pc1.number_input("Auction JPY", value=float(watch.get("auction_price_jpy") or 0), step=100.0)
        auction_usd  = pc2.number_input("Auction USD", value=float(watch.get("auction_price_usd") or 0), step=0.01, format="%.2f")
        customs_usd  = pc3.number_input("Customs USD", value=float(watch.get("customs_duty_usd") or 0), step=0.01, format="%.2f")

        pc4, pc5, pc6 = st.columns(3)
        b_platform   = pc4.number_input("Buyee Platform JPY", value=float(watch.get("buyee_platform_jpy") or 0), step=100.0)
        b_inspection = pc5.number_input("Buyee Service JPY",  value=float(watch.get("buyee_inspection_jpy") or 0), step=100.0)
        b_domestic   = pc6.number_input("Domestic Ship JPY",  value=float(watch.get("domestic_shipping_jpy") or 0), step=100.0)

        buyee_fees_usd = st.number_input(
            "Buyee Fees USD (actual card charge)",
            value=float(watch.get("buyee_fees_usd") or 0), min_value=0.0, step=0.01, format="%.2f",
            help="From the real Buyee invoice/card statement. Leave 0 to fall back to "
                 "estimating via the auction's own JPY/USD rate — Buyee fees are often "
                 "charged separately, at a different rate, so this can drift.",
        )

        ac1, ac2 = st.columns(2)
        auction_charged = ac1.number_input(
            "Auction USD actually charged", value=float(watch.get("auction_charged_usd") or 0),
            min_value=0.0, step=0.01, format="%.2f",
            help="Card charge for the item. When above 0, landed cost uses it instead of Auction USD.",
        )
        clearance_usd = ac2.number_input(
            "Customs Clearance USD", value=float(watch.get("customs_clearance_usd") or 0),
            min_value=0.0, step=0.01, format="%.2f",
            help="Carrier's clearance fee. Leave 0 on older records, where it is already inside Buyee Fees.",
        )

        pc7, pc8 = st.columns(2)
        intl_ship    = pc7.number_input("Intl Shipping USD (alloc.)", value=float(watch.get("intl_shipping_usd") or 0), step=0.01, format="%.2f")
        shipment_id  = pc8.text_input("Shipment ID", value=watch.get("shipment_id",""))

        st.subheader("Bench")
        labor_hrs    = st.number_input("Total Labor Hours", value=float(watch.get("total_labor_hours") or 0), step=0.25, format="%.2f")
        notes        = st.text_area("Notes / Journal", value=watch.get("notes",""), height=100)

        st.subheader("Flags")
        is_personal  = st.checkbox("Personal piece", value=metrics.is_personal(watch),
                                   help="Changing this adds a dated note to the Transitions history.")
        st.caption("To change the status, log it in the Transitions tab.")

        submitted = st.form_submit_button("Save Changes", type="primary")

        if submitted:
            updates = {
                "brand": brand, "collection": collection, "reference": reference,
                "jdm_model": jdm_model, "serial": serial,
                "diameter_mm": diameter or None, "lug_to_lug_mm": lug_to_lug or None,
                "thickness_mm": thickness or None, "lug_width_mm": lug_width or None,
                "case_material": case_mat, "color": color,
                "solar": solar, "radio_sync": radio_sync,
                "crystal_type": crystal_type, "bracelet_material": bracelet_mat,
                "water_resistance": water_res, "movement_type": movement_type,
                "jewel_count": jewel_count or None, "power_reserve": power_reserve,
                "auction_price_jpy": auction_jpy or None, "auction_price_usd": auction_usd or None,
                "customs_duty_usd": customs_usd or None,
                "auction_charged_usd": auction_charged, "customs_clearance_usd": clearance_usd,
                "buyee_platform_jpy": b_platform, "buyee_inspection_jpy": b_inspection,
                "domestic_shipping_jpy": b_domestic, "buyee_fees_usd": buyee_fees_usd or None,
                "intl_shipping_usd": intl_ship or None, "shipment_id": shipment_id or None,
                "total_labor_hours": labor_hrs, "notes": notes,
                "is_personal": is_personal,
                **details,
            }
            # Keep the rate shown on the record in step with a charge entered or cleared by hand
            if auction_charged != float(watch.get("auction_charged_usd") or 0):
                updates["fx_rate_source"] = "actual" if auction_charged else "estimate"
                paid = auction_charged or auction_usd
                if auction_jpy and paid:
                    updates["fx_rate_effective"] = round(auction_jpy / paid, 2)
            # Only what was edited: resending every field could rewrite old cost figures.
            updates = record_fields.changes(updates, watch)
            if not updates:
                st.info("Nothing changed.")
            saved = False
            try:
                if updates:
                    api.update_watch(watch_id, updates)
                st.cache_data.clear()
                saved = bool(updates)
            except Exception as e:
                st.error(f"Save failed: {e}")
            if saved:
                try:
                    if is_personal != metrics.is_personal(watch):
                        # Same status, so it's a dated journal note and not a stage change
                        api.add_transition(
                            watch_id, watch["current_status"], 0,
                            "Moved to personal" if is_personal else "Moved to business",
                            str(date_type.today()),
                        )
                    st.success("Saved.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Saved, but the personal/business change wasn't added to the history: {e}")

    # ── Danger zone ───────────────────────────────────────────────────────────
    st.divider()
    with st.expander("🗑️ Danger Zone", expanded=False):
        st.warning(
            "**Permanently deletes** this watch record and all its transitions and costs. "
            "S3 photos are left in place. This cannot be undone."
        )
        expected_ref = watch.get("reference", watch_id)
        confirm_del = st.text_input(
            f"Type **{expected_ref}** to enable deletion",
            key="delete_confirm",
            placeholder=expected_ref,
        )
        if st.button(
            "Delete this watch permanently",
            type="primary",
            disabled=(confirm_del != expected_ref),
            key="delete_watch_btn",
        ):
            try:
                api.delete_watch(watch_id)
                st.cache_data.clear()
                st.session_state.pop("selected_watch_id", None)
                st.success("Watch deleted.")
                log.info("watch deleted: %s", watch_id)
                st.switch_page("app.py")
            except Exception as e:
                st.error(f"Delete failed: {e}")


# ── Transitions ───────────────────────────────────────────────────────────────

with tab_transitions:
    closed_id, closed = st.session_state.get("sale_closed", (None, None))
    if closed_id == watch_id:
        del st.session_state["sale_closed"]
        st.success(
            f"Sale closed at \\${closed['sale_price_usd']:,.2f}. Fees \\${closed['platform_fees_usd']:,.2f}, "
            f"shipping \\${closed['shipping_cost_usd']:,.2f}, net profit **\\${closed['net_profit_usd']:,.2f}**. "
            "Correct any estimate under Edit Sale Record below."
        )

    if transitions:
        st.subheader("History")
        for t in sorted(transitions, key=lambda x: x.get("timestamp",""), reverse=True):
            # Prefer user-supplied event_date; fall back to insertion timestamp
            display_date = t.get("event_date") or t.get("timestamp","")[:10]
            frm = STATUS_LABELS.get(t.get("from_status",""), t.get("from_status",""))
            to  = STATUS_LABELS.get(t.get("to_status",""),   t.get("to_status",""))
            hrs = t.get("hours_spent", 0)
            hrs_str = f"  ·  {hrs}h" if hrs else ""
            move = f"**{to}** (note)" if frm == to else f"{frm} → **{to}**"
            st.markdown(f"**{display_date}** &nbsp; {move}{hrs_str}")
            if t.get("notes"):
                st.caption(t["notes"].replace("$", "\\$"))
            st.divider()
    else:
        st.info("No transitions logged yet.")

    # ── Close Sale ─────────────────────────────────────────────────────────────
    if watch["current_status"] not in ("sold", "shipped"):
        st.subheader("Close Sale")
        st.caption(
            "Records the sale and its costs in one step. Fees and ads start from each platform's "
            "usual rates; enter the actual amounts once you have the payout statement."
        )
        # Not a form: the defaults follow the platform, and the profit updates as you type.
        cs1, cs2, cs3 = st.columns(3)
        close_sale_price = cs1.number_input(
            "Sale Price (USD) *", value=None, min_value=0.01, step=1.0, format="%.2f",
            key=f"close_price_{watch_id}",
        )
        close_ids = fees.sale_platform_ids(cfg)
        close_platform = cs2.selectbox(
            "Platform", close_ids,
            index=close_ids.index("ebay") if "ebay" in close_ids else 0,
            format_func=lambda p: fees.platform_label(cfg, p),
            key=f"close_platform_{watch_id}",
        )
        close_sale_date = cs3.date_input("Sale Date", value=date_type.today(), key=f"close_date_{watch_id}")

        rates = fees.sale_defaults(cfg, close_platform, watch)
        ck = f"{watch_id}_{close_platform}"  # each platform keeps its own rates
        cf1, cf2, cf3 = st.columns(3)
        close_fee_pct = cf1.number_input(
            "Platform fee %", 0.0, 100.0, rates["fee_pct"], step=0.1, format="%.2f", key=f"close_fee_{ck}",
            help=f"Charged on the price plus the buyer's sales tax. The ${rates['flat']:.2f} "
                 "per-order fee is added on top.",
        )
        close_tax_pct = cf2.number_input(
            "Buyer's sales tax %", 0.0, 15.0, rates["tax_pct"], step=0.25, format="%.2f",
            key=f"close_tax_{ck}", help="0 on platforms that don't charge fees on tax.",
        )
        close_fees_actual = cf3.number_input(
            "Actual platform fee ($)", value=None, min_value=0.0, step=0.5, format="%.2f",
            key=f"close_fee_actual_{ck}", placeholder="Estimated if blank",
            help="From the payout statement. Replaces the estimate.",
        )
        ca1, ca2, ca3 = st.columns(3)
        close_ad_pct = ca1.number_input(
            "Ad rate %", 0.0, 100.0, rates["ad_pct"], step=0.5, format="%.1f", key=f"close_ad_{ck}",
            help="Promoted Listings rate. Set it to 0 if the sale didn't come from an ad.",
        )
        close_ad_actual = ca2.number_input(
            "Actual ad charge ($)", value=None, min_value=0.0, step=0.5, format="%.2f",
            key=f"close_ad_actual_{ck}", placeholder="Estimated if blank",
        )
        close_hours = ca3.number_input(
            "Hours (listing + packing)", 0.0, step=0.25, format="%.2f", key=f"close_hours_{watch_id}",
        )
        cp1, cp2 = st.columns(2)
        close_shipping = cp1.number_input(
            "Shipping Paid (USD)", 0.0, value=float(cfg.get("shipping_to_buyer") or 6), step=0.5,
            format="%.2f", key=f"close_ship_{watch_id}", help="Label plus insurance, as actually paid.",
        )
        close_label_source = cp2.selectbox(
            "Shipping Label Source", SHIPPING_LABEL_SOURCES,
            format_func=lambda s: SHIPPING_LABEL_SOURCE_LABELS.get(s, s), key=f"close_label_{watch_id}",
        )
        ce1, ce2 = st.columns(2)
        close_extra = ce1.number_input(
            "Gift or surprise cost (USD)", 0.0, step=1.0, format="%.2f", key=f"close_extra_{watch_id}",
        )
        close_extra_notes = ce2.text_input(
            "What was it for?", placeholder="Gift strap, partial refund…", key=f"close_extra_notes_{watch_id}",
        )
        close_notes = st.text_area(
            "Notes", height=68, placeholder="Buyer location, any issues…", key=f"close_notes_{watch_id}",
        )

        fee_est, ad_est = fees.sale_estimate(
            close_sale_price or 0, close_fee_pct, rates["flat"], close_tax_pct, close_ad_pct)
        fee_used = fee_est if close_fees_actual is None else close_fees_actual
        ad_used = ad_est if close_ad_actual is None else close_ad_actual
        if close_sale_price:
            net = fees.sale_profit(watch, cfg, close_sale_price, fee_used, ad_used,
                                   close_shipping, close_extra, close_hours)
            cm1, cm2, cm3 = st.columns(3)
            cm1.metric("Platform fee" + (" (estimated)" if close_fees_actual is None else ""), f"${fee_used:,.2f}")
            cm2.metric("Ads" + (" (estimated)" if close_ad_actual is None else ""), f"${ad_used:,.2f}")
            cm3.metric("Net profit", f"${net:,.2f}")

        if st.button("Close Sale 💰", type="primary", disabled=not close_sale_price, key="close_sale_btn"):
            notes = [close_notes.strip()]
            if close_fees_actual is None and fee_used:
                notes.append(f"Platform fee ${fee_used:,.2f} is an estimate.")
            if close_ad_actual is None and ad_used:
                notes.append(f"Ad charge ${ad_used:,.2f} is an estimate.")
            payload = {
                "sale_price_usd":        close_sale_price,
                "sale_platform":         close_platform,
                "sale_date":             str(close_sale_date),
                "event_date":            str(close_sale_date),
                "platform_fees_usd":     fee_used,
                "ad_rate_pct":           close_ad_pct,
                "ad_spend_usd":          ad_used,
                "ad_notes":              f"Ads at {close_ad_pct:g}%" if close_ad_actual is None else "Ad spend",
                "shipping_cost_usd":     close_shipping,
                "shipping_label_source": close_label_source,
                "extra_cost_usd":        close_extra,
                "extra_cost_notes":      close_extra_notes.strip(),
                "hours_spent":           close_hours,
                "notes":                 " ".join(n for n in notes if n),
            }
            try:
                result = api.close_sale(watch_id, payload)
                st.cache_data.clear()
                st.session_state["sale_closed"] = (watch_id, result)
                st.rerun()
            except Exception as e:
                st.error(f"Failed: {e}")

        st.divider()

    st.subheader("Log Transition / Journal Entry")
    with st.form("add_transition"):
        current_idx = VALID_STATUSES.index(watch["current_status"]) if watch["current_status"] in VALID_STATUSES else 0
        tf1, tf2 = st.columns([2, 1])
        to_status = tf1.selectbox(
            "Status",
            VALID_STATUSES,
            index=current_idx,
            format_func=lambda s: STATUS_LABELS.get(s, s),
            help="Pick the same status to add a journal entry without changing stage.",
        )
        event_date = tf2.date_input(
            "Event date",
            value=date_type.today(),
            help="Change this to backdate the entry — e.g. work you did yesterday.",
        )
        hours_spent = st.number_input("Hours spent", min_value=0.0, step=0.25, format="%.2f")
        notes_t = st.text_area("Notes / Journal", height=100)
        if st.form_submit_button("Log", type="primary"):
            try:
                api.add_transition(watch_id, to_status, hours_spent, notes_t, str(event_date))
                st.cache_data.clear()
                st.success("Logged.")
                st.rerun()
            except Exception as e:
                st.error(f"Failed: {e}")

    # ── Edit Sale Record (corrections only, shown after Close Sale) ────────────
    if watch["current_status"] in ("sold", "shipped"):
        st.divider()
    with st.expander("Edit Sale Record", expanded=False):
        st.caption("Fill in once the watch sells. Saves price, platform, and calculates net profit.")

        # Parse existing sale_date if present
        existing_sale_date = date_type.today()
        if watch.get("sale_date"):
            try:
                from datetime import datetime
                existing_sale_date = datetime.strptime(watch["sale_date"][:10], "%Y-%m-%d").date()
            except Exception:
                pass

        with st.form("record_sale"):
            rs1, rs2 = st.columns(2)
            sale_price = rs1.number_input(
                "Sale Price (USD)",
                value=float(watch.get("sale_price_usd") or 0),
                min_value=0.0, step=1.0, format="%.2f",
            )
            edit_ids = fees.sale_platform_ids(cfg, watch.get("sale_platform"))
            plat_idx = edit_ids.index(watch["sale_platform"]) if watch.get("sale_platform") in edit_ids else (
                edit_ids.index("ebay") if "ebay" in edit_ids else 0)
            sale_platform = rs2.selectbox(
                "Platform", edit_ids, index=plat_idx,
                format_func=lambda p: fees.platform_label(cfg, p),
            )

            rs3, rs4 = st.columns(2)
            sale_date_val = rs3.date_input("Sale Date", value=existing_sale_date)
            shipping_out = rs4.number_input(
                "Shipping Paid to Carrier (USD)",
                value=float(watch.get("shipping_cost_usd") or 6.0),
                min_value=0.0, step=0.50, format="%.2f",
                help="What you actually paid to ship to the buyer.",
            )
            label_idx = (
                SHIPPING_LABEL_SOURCES.index(watch["shipping_label_source"])
                if watch.get("shipping_label_source") in SHIPPING_LABEL_SOURCES else 0
            )
            label_source = rs4.selectbox(
                "Shipping Label Source",
                SHIPPING_LABEL_SOURCES,
                index=label_idx,
                format_func=lambda s: SHIPPING_LABEL_SOURCE_LABELS.get(s, s),
            )
            platform_fees = st.number_input(
                "Platform Fees (USD)",
                value=float(watch.get("platform_fees_usd") or 0),
                min_value=0.0, step=0.50, format="%.2f",
                help="Total platform fees charged on the sale (from the payout statement).",
            )

            if watch.get("net_profit_usd") is not None:
                st.metric("Recorded Net Profit", f"${watch['net_profit_usd']:,.2f}")

            if st.form_submit_button("Save Sale Data", type="primary"):
                sale_updates = {
                    "sale_price_usd": sale_price or None,
                    "sale_platform": sale_platform,
                    "sale_date": str(sale_date_val),
                    "shipping_cost_usd": shipping_out,
                    "shipping_label_source": label_source,
                    "platform_fees_usd": platform_fees or None,
                }
                sale_updates = {k: v for k, v in sale_updates.items() if v is not None}
                try:
                    api.update_watch(watch_id, sale_updates)
                    st.cache_data.clear()
                    st.success("Sale recorded.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Failed: {e}")


# ── Costs ─────────────────────────────────────────────────────────────────────

with tab_costs:
    if costs:
        total_add = sum(c.get("amount_usd", 0) for c in costs)
        st.subheader(f"Additional Costs  ·  Total: **${total_add:,.2f}**")

        costs_df = pd.DataFrame(costs)[["date", "category", "amount_usd", "notes"]].copy()
        costs_df["date"] = costs_df["date"].str[:10]
        st.dataframe(
            costs_df.rename(columns={
                "date": "Date", "category": "Category",
                "amount_usd": "Amount ($)", "notes": "Notes",
            }),
            column_config={"Amount ($)": st.column_config.NumberColumn("Amount ($)", format="%.2f")},
            hide_index=True, width='stretch',
        )

        # ── Edit / Delete a cost ──────────────────────────────────────────────
        st.subheader("Edit / Delete a Cost")
        sorted_costs = sorted(costs, key=lambda c: c.get("date", ""), reverse=True)
        cost_opts = {
            f"{c['date'][:10]}  ·  {c['category']}  ·  ${c.get('amount_usd', 0):.2f}"
            + (f"  —  {c['notes'][:40]}" if c.get("notes") else ""): c
            for c in sorted_costs
        }
        ec_label = st.selectbox("Select cost", list(cost_opts.keys()), key="cost_sel")
        ec = cost_opts[ec_label]

        with st.form("edit_cost_form"):
            ecc1, ecc2 = st.columns(2)
            edit_amt = ecc1.number_input(
                "Amount (USD)", value=float(ec.get("amount_usd", 0)),
                min_value=0.01, step=0.50, format="%.2f",
            )
            cat_idx  = COST_CATEGORIES.index(ec.get("category", "other")) \
                       if ec.get("category") in COST_CATEGORIES else 0
            edit_cat = ecc2.selectbox("Category", COST_CATEGORIES, index=cat_idx)
            edit_notes = st.text_area("Notes", value=ec.get("notes", ""), height=60)

            btn_save, btn_del = st.columns(2)
            if btn_save.form_submit_button("Save Changes", type="primary"):
                try:
                    api.update_cost(watch_id, ec["cost_id"],
                                    {"amount_usd": edit_amt, "category": edit_cat,
                                     "notes": edit_notes})
                    st.cache_data.clear()
                    st.success("Updated.")
                    log.info("cost updated %s/%s", watch_id, ec["cost_id"])
                    st.rerun()
                except Exception as e:
                    st.error(f"Update failed: {e}")
            if btn_del.form_submit_button("🗑️ Delete"):
                try:
                    api.delete_cost(watch_id, ec["cost_id"])
                    st.cache_data.clear()
                    st.success("Deleted.")
                    log.info("cost deleted %s/%s", watch_id, ec["cost_id"])
                    st.rerun()
                except Exception as e:
                    st.error(f"Delete failed: {e}")
    else:
        st.info("No additional costs logged.")

    st.divider()
    st.subheader("Add Cost")
    with st.form("add_cost"):
        cc1, cc2 = st.columns(2)
        amount   = cc1.number_input("Amount (USD)", min_value=0.01, step=0.50, format="%.2f")
        category = cc2.selectbox("Category", COST_CATEGORIES)
        notes_c  = st.text_area("Notes (part number, source, reason…)", height=80)
        if st.form_submit_button("Add", type="primary"):
            try:
                api.add_cost(watch_id, amount, category, notes_c)
                st.cache_data.clear()
                st.success("Added.")
                st.rerun()
            except Exception as e:
                st.error(f"Failed: {e}")


# ── Photos ────────────────────────────────────────────────────────────────────

with tab_photos:
    st.caption(
        "Photo 1 is the lead: it's the inventory thumbnail and the first photo in eBay exports."
    )
    try:
        report = api.get_listing_report(watch_id)
        existing_photos = report.get("photos", [])     # already in display order
    except Exception as e:
        existing_photos = None
        st.error(f"Could not load photos: {e}")

    photo_keys = [p["key"] for p in existing_photos or []]
    photo_names = [pm.filename(k) for k in photo_keys]
    pending_key = f"photo_delete_pending_{watch_id}"
    editor_key = f"photo_editor_{watch_id}"

    if existing_photos:
        st.subheader(f"Photos ({len(existing_photos)})")
        cols = st.columns(3)
        for i, photo in enumerate(existing_photos):
            with cols[i % 3]:
                lead = "⭐ Lead · " if i == 0 else ""
                st.image(photo["url"], caption=f"{i + 1}. {lead}{photo_names[i]}", width='stretch')

        if watch.get("thumbnail_key", "") != photo_keys[0]:
            st.info("The inventory thumbnail isn't photo 1.")
            if st.button("Use photo 1 as the thumbnail", key="sync_thumb_btn"):
                api.set_photo_order(watch_id, photo_keys)
                st.cache_data.clear()
                st.rerun()

        # ── Arrange and delete ────────────────────────────────────────────────
        st.divider()
        st.subheader("Arrange and delete")
        st.caption(
            "Type a new position to move a photo (1 makes it the lead), tick Delete to remove "
            "it, then save. Deleting asks for confirmation."
        )
        table = pd.DataFrame({
            "Photo": [p["url"] for p in existing_photos],
            "File": photo_names,
            "Position": list(range(1, len(existing_photos) + 1)),
            "Delete": [False] * len(existing_photos),
        })
        edited = st.data_editor(
            table,
            key=editor_key,
            hide_index=True,
            width='stretch',
            disabled=["Photo", "File"],
            column_config={
                "Photo": st.column_config.ImageColumn("Photo", width="small"),
                "File": st.column_config.TextColumn("File"),
                "Position": st.column_config.NumberColumn(
                    "Position", min_value=1, max_value=len(existing_photos), step=1, format="%d",
                ),
                "Delete": st.column_config.CheckboxColumn("Delete"),
            },
        )

        if st.button("Save photo changes", type="primary", key="save_photos_btn"):
            positions = dict(zip(photo_keys, edited["Position"].tolist()))
            to_delete = {k for k, d in zip(photo_keys, edited["Delete"].tolist()) if d}
            new_order, deletions = pm.plan_changes(photo_keys, positions, to_delete)
            if deletions:
                st.session_state[pending_key] = {"order": new_order, "delete": deletions}
            elif new_order != photo_keys:
                try:
                    api.set_photo_order(watch_id, new_order)
                    st.session_state.pop(editor_key, None)
                    st.cache_data.clear()
                    log.info("photo order saved for %s", watch_id)
                    st.rerun()
                except Exception as e:
                    st.error(f"Could not save the order: {e}")
            else:
                st.info("Nothing to save.")

        pending = st.session_state.get(pending_key)
        if pending:
            names = ", ".join(pm.filename(k) for k in pending["delete"])
            st.warning(
                f"Delete {len(pending['delete'])} photo(s) for good: **{names}**? "
                "They can't be recovered."
            )
            d1, d2 = st.columns(2)
            if d1.button("Delete photos", type="primary", key="confirm_photo_delete"):
                failed = []
                for key in pending["delete"]:
                    try:
                        api.delete_photo(watch_id, key)
                    except Exception as e:
                        failed.append(f"{pm.filename(key)}: {e}")
                try:
                    remaining = api.get_listing_report(watch_id).get("photos", [])
                    remaining_keys = {p["key"] for p in remaining}
                    order = [k for k in pending["order"] if k in remaining_keys]
                    order += [p["key"] for p in remaining if p["key"] not in order]
                    api.set_photo_order(watch_id, order)
                except Exception as e:
                    failed.append(f"saving the new order: {e}")
                st.session_state.pop(pending_key, None)
                st.session_state.pop(editor_key, None)
                st.cache_data.clear()
                if failed:
                    st.error("Some changes failed:\n\n" + "\n\n".join(failed))
                else:
                    st.rerun()
            if d2.button("Cancel", key="cancel_photo_delete"):
                st.session_state.pop(pending_key, None)
                st.rerun()
    elif existing_photos is not None:
        st.info("No photos uploaded yet.")

    # ── Upload ────────────────────────────────────────────────────────────────
    st.divider()
    st.subheader("Upload photos")
    st.caption(
        "Pick a slot for each file. A slot that already has a photo is replaced and keeps its "
        "position; new photos go after the ones you've arranged."
    )

    upload_round = st.session_state.setdefault(f"photo_upload_round_{watch_id}", 0)
    uploaded_files = st.file_uploader(
        "Select files",
        accept_multiple_files=True,
        type=["jpg", "jpeg", "png", "webp"],
        key=f"photo_uploader_{watch_id}_{upload_round}",
    )

    if uploaded_files:
        slot_options = PHOTO_SLOTS + ["custom…"]
        suggested = pm.default_slots(PHOTO_SLOTS, photo_keys, len(uploaded_files))
        targets = {}
        for i, f in enumerate(uploaded_files):
            row_c1, row_c2, row_c3 = st.columns([2, 2, 2])
            row_c1.write(f"📎 {f.name}")
            slot_choice = row_c2.selectbox(
                "Slot", slot_options, index=slot_options.index(suggested[i]),
                key=f"slot_{upload_round}_{i}", label_visibility="collapsed",
            )
            if slot_choice == "custom…":
                custom = row_c3.text_input(
                    "Name", key=f"custom_{upload_round}_{i}", label_visibility="collapsed",
                    placeholder="e.g. 09_lume",
                )
                slot = "".join(ch for ch in custom.strip() if ch.isalnum() or ch in "_-") or f"custom_{i + 1:02d}"
            else:
                slot = slot_choice
            target = pm.upload_filename(slot, f.name, photo_keys)
            targets[i] = target
            if target in photo_names:
                row_c3.caption(f"Replaces {target}")

        clashes = sorted({t for t in targets.values() if list(targets.values()).count(t) > 1})
        if clashes:
            st.error(f"Two files are going to the same slot: {', '.join(clashes)}. Pick different slots.")

        if st.button("Upload all", type="primary", disabled=bool(clashes)):
            progress = st.progress(0, text="Uploading…")
            errors = []
            for i, f in enumerate(uploaded_files):
                target = targets[i]
                ctype = f.type or "image/jpeg"
                try:
                    upload_url = api.get_upload_url(watch_id, target, ctype)
                    api.upload_photo(upload_url, f.getvalue(), ctype)
                except Exception as e:
                    errors.append(f"{target}: {e}")
                progress.progress((i + 1) / len(uploaded_files), text=f"Uploading {target}…")
            progress.empty()
            # First photos for this watch: make the lead the inventory thumbnail right away.
            if not watch.get("thumbnail_key"):
                try:
                    ordered = [p["key"] for p in api.get_listing_report(watch_id).get("photos", [])]
                    if ordered:
                        api.set_photo_order(watch_id, ordered)
                except Exception as e:
                    errors.append(f"setting the thumbnail: {e}")
            st.cache_data.clear()
            if errors:
                st.error("Some uploads failed:\n\n" + "\n\n".join(errors))
            else:
                st.session_state[f"photo_upload_round_{watch_id}"] = upload_round + 1
                st.session_state.pop(editor_key, None)
                st.rerun()


# ── Listing ───────────────────────────────────────────────────────────────────

with tab_listing:
    try:
        report = api.get_listing_report(watch_id)
    except Exception as e:
        st.error(f"Could not generate listing report: {e}")
        st.stop()

    pricing   = report.get("pricing", {})
    breakdown = pricing.get("breakdown", {})

    # cost_basis (landed + pre-sale bench costs) drives the ROI targets in pricing.py —
    # use the same figure here so the what-if calculator matches the backend numbers.
    landed     = breakdown.get(
        "total_cost_basis",
        watch.get("total_cost_basis_usd") or watch.get("total_landed_cost_usd") or 0,
    )
    labor_cost = breakdown.get("labor_cost", 0)
    labor_hrs  = watch.get("total_labor_hours") or 0

    # ── Feature pitch ─────────────────────────────────────────────────────────
    st.subheader("Pitch")
    st.caption("Why should someone buy this specific watch? Generated by Claude, edited by you, saved to the record.")

    pitch_key = f"pitch_ta_{watch_id}"
    # Seed session state from the watch record (only on first load for this watch)
    if pitch_key not in st.session_state:
        st.session_state[pitch_key] = watch.get("feature_pitch", "")

    pb1, pb2 = st.columns([1, 1])
    if pb1.button("Generate ✨", key="gen_pitch"):
        if "ANTHROPIC_API_KEY" not in st.secrets:
            st.error("ANTHROPIC_API_KEY not set in secrets.toml.")
        else:
            with st.spinner("Asking Claude…"):
                try:
                    generated = _generate_pitch(watch)
                    st.session_state[pitch_key] = generated
                    log.info("pitch generated for %s", watch_id)
                except Exception as e:
                    st.error(f"Generation failed: {e}")
                    log.error("pitch generation failed for %s: %s", watch_id, e)

    pitch_text = st.text_area(
        "Pitch text",
        value=st.session_state[pitch_key],
        height=120,
        key=pitch_key,
        label_visibility="collapsed",
    )

    if pb2.button("Save pitch 💾", key="save_pitch"):
        try:
            api.update_watch(watch_id, {"feature_pitch": pitch_text})
            st.cache_data.clear()
            st.success("Pitch saved.")
            log.info("pitch saved for %s", watch_id)
        except Exception as e:
            st.error(f"Save failed: {e}")

    st.divider()

    # ── eBay listing (JDM-16) ─────────────────────────────────────────────────
    st.subheader("eBay listing")
    st.caption(
        "Built only from this record and what you type here. Anything missing is left out and "
        "listed as a warning. Your private notes are never used."
    )
    col_form, col_preview = st.columns(2)
    with col_form:
        title_auto = listing.build_title(watch)
        ebay_title = st.text_input("Title", title_auto, key=f"ebay_title_{watch_id}_{title_auto}")
        st.caption(f"{len(ebay_title)}/{listing.TITLE_MAX} characters (eBay's limit)")

        shown = [
            s for s, label in listing.SECTIONS.items()
            if st.checkbox(label, True, key=f"ebay_sec_{s}_{watch_id}")
        ]
        condition = st.text_area(
            "Condition (buyers see this)", watch.get("condition_notes") or "", height=110,
            key=f"ebay_condition_{watch_id}",
            placeholder="Light hairlines on the clasp, crystal clean, keeping time…",
        )
        extra_specs = st.text_area(
            "Extra specs, one per line", watch.get("listing_specs") or "", height=80,
            key=f"ebay_extra_{watch_id}", placeholder="Beat rate: 28,800 vph\nOrigin: Made in Japan",
        )
        if st.button("Save condition and specs 💾", key="save_listing_text"):
            text_changes = record_fields.changes(
                {"condition_notes": condition.strip(), "listing_specs": extra_specs.strip()}, watch)
            try:
                if text_changes:
                    api.update_watch(watch_id, text_changes)
                    st.cache_data.clear()
                st.success("Saved.")
            except Exception as e:
                st.error(f"Save failed: {e}")
        with st.expander("Shipping, seller note and color"):
            ship_text = st.text_area("Shipping & returns", listing.DEFAULT_SHIPPING, height=100,
                                     key=f"ebay_ship_{watch_id}")
            seller_text = st.text_area("Seller note", listing.DEFAULT_SELLER_NOTE, height=100,
                                       key=f"ebay_seller_{watch_id}")
            accent_auto = listing.accent_for(watch.get("color"))
            accent = st.color_picker("Color (picked from the dial)", accent_auto,
                                     key=f"ebay_accent_{watch_id}_{accent_auto}")

    built = listing.build(
        watch, hero=pitch_text, condition=condition, extra=extra_specs, shipping=ship_text,
        seller=seller_text, sections=shown, accent=accent,
    )
    problems = list(dict.fromkeys(listing.title_errors(ebay_title) + built["errors"]))
    with col_preview:
        for problem in problems:
            st.error(problem.replace("$", "\\$"))
        if built["warnings"]:
            st.warning("\n".join(f"- {w}" for w in built["warnings"]).replace("$", "\\$"))
        st.html(built["html"])

    if problems:
        st.info("Fix the problems above to get the text to copy.")
    else:
        st.caption("Copy each block with the button in its corner. In eBay's description box, turn on "
                   "Show HTML code before pasting.")
        st.code(ebay_title, language=None, wrap_lines=True)
        st.code(built["html"], language="html", height=110)

    eb1, eb2 = st.columns(2)
    with eb1:
        st.markdown("**Item specifics**")
        st.dataframe(
            pd.DataFrame(listing.item_specifics(watch).items(), columns=["eBay field", "Value"]),
            hide_index=True, width="stretch",
        )
    with eb2:
        st.markdown("**Price**")
        patient_price = (pricing.get("patient") or {}).get("ebay_price")
        ask = watch.get("list_price_usd")
        st.markdown(
            (f"List price: **\\${ask:,.2f}**" if ask else "List price: not set (Edit tab)")
            + (f"  \nPatient-tier suggestion: \\${patient_price:,.2f}" if patient_price else "")
            + f"  \nAd rate in that suggestion: {breakdown.get('ad_rate_pct', 0):g}%"
            + f"  \nShipping in that suggestion: \\${breakdown.get('shipping_to_buyer', 0):,.2f}"
        )
        st.markdown("**Photos, in upload order**")
        photo_names = [pm.filename(p["key"]) for p in report.get("photos", [])]
        st.markdown("\n".join(f"{i}. {n}" + (" (lead)" if i == 1 else "")
                              for i, n in enumerate(photo_names, 1)) or "No photos yet.")
        taken = {pm.stem(n) for n in photo_names}
        gaps = [slot for slot in PHOTO_SLOTS if slot not in taken]
        if gaps:
            st.caption("Not taken yet: " + ", ".join(slot[3:].replace("_", " ") for slot in gaps))

    st.divider()

    # ── Platform pricing calculator ───────────────────────────────────────────
    st.subheader("Pricing by platform")
    st.caption(
        "Each platform's fee is taken on the sale price plus the buyer's sales tax, then "
        "deducted from the payout — so a cheaper platform lets you list lower for the same profit."
    )

    ac1, ac2, ac3, ac4 = st.columns(4)
    tax_pct = ac1.number_input(
        "Buyer sales tax %", min_value=0.0, max_value=15.0,
        value=fees.default_tax_pct(cfg), step=0.25, format="%.2f",
        help="Varies by state/county. Included in the fee base on platforms that charge fees on tax.",
    )
    ad_rate = ac2.number_input(
        "Ad rate %", min_value=0.0, max_value=20.0,
        value=float(breakdown.get("ad_rate_pct", fees.default_ad_pct(cfg))),
        step=0.5, format="%.1f",
        help="Promoted Listings rate — applies only to platforms that support ads (eBay). "
             "A planning assumption; charged only on promoted sales.",
    )
    shipping_out = ac3.number_input(
        "Shipping to buyer ($)", min_value=0.0, max_value=50.0,
        value=float(breakdown.get("shipping_to_buyer", 6.0)), step=0.50, format="%.2f",
    )
    min_profit = ac4.number_input(
        "Min profit floor ($)", min_value=0.0,
        value=float(breakdown.get("min_profit_usd", 20)),
        step=5.0, format="%.0f",
        help="Profit floor — protects against scaling too low on cheap pieces.",
    )

    st.caption(f"Cost basis: **\\${landed:,.2f}**  ·  Labor: **\\${labor_cost:,.2f}**")
    fee_rows = fees.fee_summary(cfg, tax_pct, ad_rate)
    st.caption("  ·  ".join(
        f"**{r['label']}** {r['rate_pct']:.1f}%" + (f" + \\${r['flat']:.2f}" if r["flat"] else "")
        for r in fee_rows
    ) + "  (effective share of price taken)")

    priced = fees.forward_price(watch, cfg, tax_pct, ad_rate, shipping_out, min_profit)
    tier_rows = []
    for tier in ("fast", "standard", "patient"):
        t = priced[tier]
        row = {"Tier": f"{tier.title()} ({t['roi_pct']:.0f}% ROI)",
               "Target profit": f"${t['profit_target']:,.2f}"}
        for r in fee_rows:
            row[r["label"]] = f"${t['prices'][r['id']]:,.2f}"
        tier_rows.append(row)
    st.dataframe(pd.DataFrame(tier_rows), hide_index=True, width='stretch')

    if len(fee_rows) > 1:
        std = priced["standard"]["prices"]
        hi = max(std, key=std.get)
        lo = min(std, key=std.get)
        st.caption(
            f"At the Standard tier, listing on **{fees.platform_label(cfg, lo)}** instead of "
            f"**{fees.platform_label(cfg, hi)}** gives the same profit at "
            f"**\\${std[hi] - std[lo]:,.2f}** lower. Use the Offer Analyzer to compare a specific price."
        )

    st.divider()

    # ── Plain text, for other platforms ───────────────────────────────────────
    with st.expander("Plain-text listing (other platforms)"):
        st.markdown("**Title**")
        st.code(report.get("title", ""), language=None)
        specs = report.get("specs", {})
        if specs:
            st.markdown("**Specs**")
            st.dataframe(pd.DataFrame([(k, str(v)) for k, v in specs.items()], columns=["Field", "Value"]),
                         hide_index=True, width="content")
        st.markdown("**Description**")
        st.code(report.get("description", ""), language=None)


# ── Admin ─────────────────────────────────────────────────────────────────────
# Every field already has a home in Edit/Transitions/Costs/Photos — this tab is for
# (1) a one-glance audit of the derived/computed fields for reconciling against eBay, and
# (2) a raw patch escape hatch for anything the specific forms don't cover well, instead of
# hand-editing DynamoDB.

_ADMIN_PATCH_FIELDS = [
    "sale_price_usd", "platform_fees_usd", "shipping_cost_usd", "shipping_label_source",
    "sale_platform", "sale_date", "listed_date", "auction_price_jpy", "auction_price_usd",
    "auction_charged_usd", "fx_rate_effective", "fx_rate_source",
    "customs_duty_usd", "customs_clearance_usd", "buyee_platform_jpy", "buyee_inspection_jpy",
    "domestic_shipping_jpy", "buyee_fees_usd", "intl_shipping_usd", "shipment_id",
    "total_labor_hours", "thumbnail_key", "notes",
    "caliber", "case_code", "box_papers", "list_price_usd", "ad_rate_pct", "condition_notes", "listing_specs",
]
_ADMIN_NUMERIC_FIELDS = {
    "sale_price_usd", "platform_fees_usd", "shipping_cost_usd", "auction_price_jpy",
    "auction_price_usd", "auction_charged_usd", "fx_rate_effective", "customs_duty_usd",
    "customs_clearance_usd", "buyee_platform_jpy", "buyee_inspection_jpy",
    "domestic_shipping_jpy", "buyee_fees_usd", "intl_shipping_usd", "total_labor_hours",
    "list_price_usd", "ad_rate_pct",
}

with tab_admin:
    st.subheader("Cost Breakdown Audit")
    st.caption(
        "Every derived cost field in one place, for checking against real eBay/Buyee "
        "numbers during reconciliation. These aren't directly editable — fix the inputs "
        "(Edit tab, Costs tab, or the patch field below) and they recompute automatically."
    )

    audit_rows = [
        ("Landed (acquisition only)", watch.get("total_landed_cost_usd")),
        ("Pre-sale Costs (parts/repair)", watch.get("total_presale_costs_usd")),
        ("Cost Basis (landed + pre-sale)", watch.get("total_cost_basis_usd")),
        ("Additional Costs (all ADDCOST, any category)", watch.get("total_additional_costs_usd")),
        ("Sale Price", watch.get("sale_price_usd")),
        ("Platform Fees", watch.get("platform_fees_usd")),
        ("Shipping Cost", watch.get("shipping_cost_usd")),
        ("Net Profit", watch.get("net_profit_usd")),
    ]
    audit_df = pd.DataFrame(
        [(label, f"${v:,.2f}" if v is not None else "—") for label, v in audit_rows],
        columns=["Field", "Value"],
    )
    st.dataframe(audit_df, hide_index=True, width="stretch")

    label_src = watch.get("shipping_label_source") or "—"
    st.caption(
        f"Shipping label source: **{SHIPPING_LABEL_SOURCE_LABELS.get(label_src, label_src)}**  ·  "
        f"Listed date: **{watch.get('listed_date') or '—'}**  ·  "
        f"Sale platform: **{fees.platform_label(cfg, watch['sale_platform']) if watch.get('sale_platform') else '—'}**"
    )

    st.divider()
    st.subheader("Quick Patch")
    st.caption(
        "Set any single field directly via the API — for corrections the other tabs don't "
        "cover well. Numeric-looking values are cast to numbers, true/false to booleans, "
        "everything else stored as text. An empty value clears the field."
    )
    with st.form("admin_patch"):
        pf1, pf2 = st.columns([1, 2])
        patch_field = pf1.selectbox("Field", _ADMIN_PATCH_FIELDS)
        current_val = watch.get(patch_field)
        patch_value = pf2.text_input(
            "New value", value="" if current_val is None else str(current_val),
            help=f"Current value: {current_val!r}",
        )
        if st.form_submit_button("Patch field", type="primary"):
            val = patch_value.strip()
            if val.lower() in ("true", "false"):
                parsed = val.lower() == "true"
            else:
                try:
                    parsed = float(val) if val else None
                    if parsed is not None and parsed.is_integer():
                        parsed = int(parsed)
                except ValueError:
                    parsed = val

            if patch_field in _ADMIN_NUMERIC_FIELDS and not isinstance(parsed, (int, float, type(None))):
                st.error(
                    f"'{patch_field}' is a numeric field — '{patch_value}' isn't a number. "
                    "Nothing was sent."
                )
            else:
                try:
                    api.update_watch(watch_id, {patch_field: parsed})
                    st.cache_data.clear()
                    st.success(f"Patched {patch_field} → {parsed!r}")
                    log.info("admin patch %s.%s = %r", watch_id, patch_field, parsed)
                    st.rerun()
                except Exception as e:
                    st.error(f"Patch failed: {e}")

    with st.expander("Raw record (read-only)", expanded=False):
        st.json({k: v for k, v in watch.items() if k not in ("transitions", "additional_costs")})
