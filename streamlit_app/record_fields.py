"""The collector-detail fields (caliber, case code, box/papers…), shared by Edit and New Watch."""
import streamlit as st

BOX_PAPERS_LABELS = {"": "Not recorded", "none": "No box or papers", "box": "Box only",
                     "full_set": "Box and papers"}
MONTHS = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
CASE_SHAPES = ["", "Round", "Tonneau", "Cushion", "Square", "Rectangular", "Oval", "Other"]
BRACELET_TYPES = ["", "Bracelet", "Strap", "Expansion", "Other"]

# 0 is a real answer for these; elsewhere a 0 in a form means "not recorded".
ZERO_COUNTS = {"spare_links"}


def options(choices: list, current) -> list:
    """`choices` plus the record's own value, so opening a form can't replace an unlisted one."""
    return choices if (current or "") in choices else [*choices, current]


def production(watch: dict) -> str:
    year, month = watch.get("production_year"), watch.get("production_month")
    if not year:
        return ""
    return f"{MONTHS[int(month)]} {int(year)}" if month else str(int(year))


def changes(new: dict, watch: dict) -> dict:
    """The form values that differ from the record. Blank, 0 and missing count as the same, so
    saving a form only ever writes what was edited."""
    def blank(field, value):
        return value in (None, "") or (not value and field not in ZERO_COUNTS)

    return {f: v for f, v in new.items()
            if v != watch.get(f) and not (blank(f, v) and blank(f, watch.get(f)))}


def inputs(watch: dict, key: str) -> dict:
    """Draw the fields inside the current form and return their values (None = blank)."""
    c1, c2, c3 = st.columns(3)
    caliber = c1.text_input("Caliber", watch.get("caliber") or "", key=f"{key}_caliber",
                            placeholder="7B24, 9011…")
    case_code = c2.text_input("Case code", watch.get("case_code") or "", key=f"{key}_case_code",
                              placeholder="0BH0")
    shapes = options(CASE_SHAPES, watch.get("case_shape"))
    shape = c3.selectbox("Case shape", shapes, shapes.index(watch.get("case_shape") or ""),
                         key=f"{key}_case_shape")

    c4, c5, c6 = st.columns(3)
    types = options(BRACELET_TYPES, watch.get("bracelet_type"))
    bracelet = c4.selectbox("Bracelet type", types, types.index(watch.get("bracelet_type") or ""),
                            key=f"{key}_bracelet_type")
    wrist = c5.number_input("Fits wrist up to (cm)", 0.0, value=_float(watch.get("wrist_size_cm")),
                            step=0.5, format="%.1f", key=f"{key}_wrist")
    links = c6.number_input("Spare links", 0, value=_int(watch.get("spare_links")), step=1,
                            key=f"{key}_links", help="Leave blank if unknown; 0 means none.")

    c7, c8, c9, c10 = st.columns(4)
    year = c7.number_input("Production year", 1900, 2100, value=_int(watch.get("production_year")),
                           step=1, key=f"{key}_year")
    month = c8.selectbox("Production month", range(13), _int(watch.get("production_month")) or 0,
                         format_func=lambda m: MONTHS[m] or "—", key=f"{key}_month")
    box = c9.selectbox("Box and papers", list(BOX_PAPERS_LABELS),
                       list(BOX_PAPERS_LABELS).index(watch.get("box_papers") or ""),
                       format_func=BOX_PAPERS_LABELS.get, key=f"{key}_box")
    price = c10.number_input("List price (USD)", 0.0, value=_float(watch.get("list_price_usd")),
                             step=1.0, format="%.2f", key=f"{key}_list_price",
                             help="Your asking price. eBay Drafts uses it when set.")
    return {
        "caliber": caliber.strip(), "case_code": case_code.strip(), "case_shape": shape,
        "bracelet_type": bracelet, "wrist_size_cm": wrist or None, "spare_links": links,
        "production_year": year, "production_month": month or None, "box_papers": box,
        "list_price_usd": price or None,
    }


def _float(value):
    try:
        return float(value) or None
    except (TypeError, ValueError):
        return None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
