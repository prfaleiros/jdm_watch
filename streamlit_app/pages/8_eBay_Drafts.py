import io
import csv
import streamlit as st
import api
import listing
from watch_picker import watch_picker
from constants import STATUS_LABELS

st.set_page_config(page_title="eBay Draft Export", layout="wide", page_icon="⌚")
st.title("eBay Draft Export")
st.caption("Generate an eBay bulk-upload CSV to pre-populate draft listings.")

ELIGIBLE_STATUSES = {"in_transit_us", "received", "ready_to_list"}
CATEGORY_ID = "31387"

# ── Fixed header rows (rows 1-4) and column header (row 5) ───────────────────

_FIXED_ROWS = [
    ["#INFO", "Version=0.0.2", "Template= eBay-draft-listings-template_US",
     "", "", "", "", "", "", "", ""],
    ["#INFO Action and Category ID are required fields. 1) Set Action to Draft "
     "2) Please find the category ID for your listings here: "
     "https://pages.ebay.com/sellerinformation/news/categorychanges.html",
     "", "", "", "", "", "", "", "", "", ""],
    ["#INFO After you've successfully uploaded your draft from the Seller Hub "
     "Reports tab, complete your drafts to active listings here: "
     "https://www.ebay.com/sh/lst/drafts",
     "", "", "", "", "", "", "", "", "", ""],
    ["#INFO", "", "", "", "", "", "", "", "", "", ""],
]

_HEADER_ROW = [
    "Action(SiteID=US|Country=US|Currency=USD|Version=1193|CC=UTF-8)",
    "Custom label (SKU)",
    "Category ID",
    "Title",
    "UPC",
    "Price",
    "Quantity",
    "Item photo URL",
    "Condition ID",
    "Description",
    "Format",
]


# ── Watch selection ───────────────────────────────────────────────────────────

@st.cache_data(ttl=60)
def _load_watches():
    return api.list_watches()


try:
    all_watches = _load_watches()
except Exception as e:
    st.error(f"Failed to load watches: {e}")
    st.stop()

eligible = [
    w for w in all_watches
    if w.get("current_status") in ELIGIBLE_STATUSES and not w.get("is_personal")
]

if not eligible:
    st.info("No eligible watches (in transit US / received / ready to list).")
    st.stop()


def _label(w):
    status = STATUS_LABELS.get(w.get("current_status", ""), w.get("current_status", ""))
    return f"[{w['watch_id']}] {w.get('brand', '')} {w.get('collection', '')} {w.get('reference', '')} · {status}"


watch_opts = {w["watch_id"]: _label(w) for w in eligible}

st.write("Select watches to include")
selected_ids = watch_picker(eligible, key="drafts", multi=True, status_filter=False)

if not selected_ids:
    st.info("Select at least one watch to generate the CSV.")
    st.stop()

# ── Generate ──────────────────────────────────────────────────────────────────

if st.button(f"Generate CSV for {len(selected_ids)} watch(es)", type="primary"):
    data_rows = []
    errors = []
    gaps = []
    progress = st.progress(0, text="Fetching listing data…")

    for i, wid in enumerate(selected_ids):
        progress.progress(i / len(selected_ids), text=f"Fetching {watch_opts[wid]}…")
        try:
            watch = api.get_watch(wid)
            report = api.get_listing_report(wid)
        except Exception as e:
            errors.append(f"{watch_opts[wid]}: {e}")
            continue

        # Same builder as the Watch page's Listing tab
        title = listing.build_title(watch)
        built = listing.build(
            watch, hero=watch.get("feature_pitch"), condition=watch.get("condition_notes"),
            extra=watch.get("listing_specs"),
        )
        problems = listing.title_errors(title) + built["errors"]
        if problems:
            errors.append(f"{watch_opts[wid]}: {' '.join(problems)}")
            continue
        gaps += [f"**{watch.get('reference') or wid}:** {w}" for w in built["warnings"]]
        patient = report.get("pricing", {}).get("patient", {})
        price = watch.get("list_price_usd") or patient.get("ebay_price", "")
        photos = report.get("photos", [])
        photo_url = photos[0]["url"] if photos else ""

        data_rows.append([
            "Draft",
            wid,
            CATEGORY_ID,
            title,
            "",                                    # UPC
            f"{price:.2f}" if price else "",
            "1",
            photo_url,
            "",                                    # Condition ID
            built["html"],
            "FixedPrice",
        ])

    progress.progress(1.0, text="Done!")
    progress.empty()

    for err in errors:
        st.error(err)

    if gaps:
        st.warning("These drafts are missing something:\n\n" + "\n".join(f"- {g}" for g in gaps))

    if data_rows:
        buf = io.StringIO()
        writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL)
        for row in _FIXED_ROWS:
            writer.writerow(row)
        writer.writerow(_HEADER_ROW)
        for row in data_rows:
            writer.writerow(row)

        st.download_button(
            f"Download eBay drafts CSV ({len(data_rows)} listing(s))",
            buf.getvalue().encode("utf-8"),
            file_name="ebay_drafts.csv",
            mime="text/csv",
        )

        if len(data_rows) < len(selected_ids):
            st.warning(f"{len(selected_ids) - len(data_rows)} watch(es) failed — see errors above.")
        else:
            st.success(f"Ready. Upload to Seller Hub → Reports → Upload.")
