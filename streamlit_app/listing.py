"""eBay listing builder: title, item specifics and HTML from one watch record (JDM-16).

Everything printed comes from a record field or from text Paulo typed. A section with nothing
behind it is left out and reported as a warning, never padded. No Streamlit calls in here.
"""
import re
from html import escape

from record_fields import production

TITLE_MAX = 80  # eBay rejects longer titles

SECTIONS = {
    "hero": "Intro",
    "specs": "Specifications",
    "condition": "Condition",
    "included": "What's included",
    "shipping": "Shipping & returns",
    "seller": "Seller note",
}

DEFAULT_SHIPPING = (
    "Free USPS Ground Advantage shipping within the US.\n"
    "Ships within 1 business day of payment.\n"
    "14-day returns accepted. Buyer pays return shipping."
)
DEFAULT_SELLER_NOTE = (
    "I source JDM watches directly from Japan, verify every reference against the caseback, and "
    "disclose condition honestly. What you see is what ships."
)

# Dial color word -> dark header color. The first word found in the dial color wins.
ACCENTS = {
    "emerald": "#0f3d2e", "green": "#0f3d2e", "mint": "#1c4f4a", "turquoise": "#12494f",
    "navy": "#14253f", "blue": "#173a5e", "champagne": "#5a4522", "gold": "#5a4522",
    "cream": "#5a4a32", "ivory": "#5a4a32", "brown": "#4a2f1d", "red": "#5c1a1f",
    "pink": "#6b3346", "purple": "#3d2850", "grey": "#343a40", "gray": "#343a40",
    "silver": "#3a4650", "white": "#2f3b46", "black": "#1c1c1e",
}
DEFAULT_ACCENT = "#1f2933"


def _text(value) -> str:
    return " ".join(str(value if value is not None else "").split())


def _num(value) -> str:
    try:
        return f"{float(value):g}" if float(value) else ""
    except (TypeError, ValueError):
        return ""


def accent_for(color) -> str:
    words = re.findall(r"[a-z]+", _text(color).lower())
    return next((ACCENTS[w] for w in words if w in ACCENTS), DEFAULT_ACCENT)


def _mix(color: str, share: float) -> str:
    """`color` blended with white; share is how much of the color is kept."""
    rgb = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(c * share + 255 * (1 - share)):02x}" for c in rgb)


def _movement(watch: dict) -> str:
    if _text(watch.get("movement_type")):
        return _text(watch["movement_type"])
    solar, radio = watch.get("solar"), watch.get("radio_sync")
    if solar and radio:
        return "Solar Radio-Controlled Quartz"
    return "Solar Quartz" if solar else "Radio-Controlled Quartz" if radio else ""


# ── Title ─────────────────────────────────────────────────────────────────────

def build_title(watch: dict) -> str:
    """Keyword-ordered title of at most TITLE_MAX characters.

    Each word group has a priority; the least important ones are left out when space runs out.
    """
    ref, model = _text(watch.get("reference")), _text(watch.get("jdm_model"))
    movement = _movement(watch).lower()
    caliber = _text(watch.get("caliber"))
    size = _num(watch.get("diameter_mm"))
    crystal = _text(watch.get("crystal_type"))
    # (priority, text) in the order they appear
    parts = [
        (0, _text(watch.get("brand"))),
        (3, _text(watch.get("collection"))),
        (1, model if model.lower() != ref.lower() else ""),
        (0, ref),
        (6, f"Cal.{caliber}" if caliber and caliber.lower() not in ref.lower() else ""),
        (2, "Titanium" if watch.get("case_material") == "Titanium" else ""),
        (2, " ".join(w for w, on in (("Solar", watch.get("solar")), ("Radio", watch.get("radio_sync"))) if on)),
        (5, _text(watch.get("color"))),
        (7, f"{size}mm" if size else ""),
        (8, "Sapphire" if crystal == "Sapphire" else ""),
        (1, "JDM"),
        (9, "Automatic" if "automatic" in movement else ""),
    ]
    chosen, used = set(), -1
    for i in sorted(range(len(parts)), key=lambda i: parts[i][0]):
        text = parts[i][1]
        if text and used + 1 + len(text) <= TITLE_MAX:
            chosen.add(i)
            used += 1 + len(text)
    return " ".join(parts[i][1] for i in sorted(chosen))


# ── Specifications ────────────────────────────────────────────────────────────

def parse_extra(text) -> tuple:
    """Typed 'Label: value' lines -> ({label: value}, [lines that aren't in that form])."""
    specs, bad = {}, []
    for line in str(text or "").splitlines():
        label, colon, value = (_text(p) for p in line.partition(":"))
        if label and value:
            specs[label] = value
        elif label or value:
            bad.append(_text(line))
    return specs, bad


def specifications(watch: dict, extra: dict = None) -> dict:
    """Label -> value for every recorded spec, extra lines last (they win on the same label)."""
    def mm(field):
        n = _num(watch.get(field))
        return f"{n} mm" if n else ""

    jewels = _num(watch.get("jewel_count"))
    wrist = _num(watch.get("wrist_size_cm"))
    collection = _text(watch.get("collection"))
    if collection == "Collection":  # Citizen's line is just called that
        collection = _text(f"{watch.get('brand') or ''} Collection")
    ref, model = _text(watch.get("reference")), _text(watch.get("jdm_model"))
    bracelet = " ".join(filter(None, [_text(watch.get("bracelet_material")),
                                      _text(watch.get("bracelet_type")).lower()]))
    specs = {
        "Brand": _text(watch.get("brand")),
        "Collection": collection,
        "Reference": ref,
        "Model": model if model.lower() != ref.lower() else "",
        "Caliber": _text(watch.get("caliber")),
        "Movement": _movement(watch),
        "Jewels": jewels,
        "Power reserve": _text(watch.get("power_reserve")),
        "Case code": _text(watch.get("case_code")),
        "Case material": _text(watch.get("case_material")),
        "Case shape": _text(watch.get("case_shape")),
        "Case diameter": mm("diameter_mm"),
        "Thickness": mm("thickness_mm"),
        "Lug to lug": mm("lug_to_lug_mm"),
        "Lug width": mm("lug_width_mm"),
        "Crystal": _text(watch.get("crystal_type")),
        "Dial color": _text(watch.get("color")),
        "Bracelet": bracelet,
        "Fits wrist up to": f"{wrist} cm" if wrist else "",
        "Water resistance": _text(watch.get("water_resistance")),
        "Produced": production(watch),
    }
    return {k: v for k, v in {**specs, **(extra or {})}.items() if v}


def item_specifics(watch: dict) -> dict:
    """The same facts under eBay's item-specific names, for typing into the listing form."""
    s = specifications(watch)
    names = {
        "Brand": "Brand", "Model": "Collection", "Reference Number": "Reference",
        "Movement": "Movement", "Caliber": "Caliber", "Number of Jewels": "Jewels",
        "Case Size": "Case diameter", "Case Thickness": "Thickness", "Case Material": "Case material",
        "Watch Shape": "Case shape", "Dial Color": "Dial color", "Lug Width": "Lug width",
        "Max Wrist Size": "Fits wrist up to", "Water Resistance": "Water resistance",
    }
    out = {name: s[label] for name, label in names.items() if label in s}
    if _text(watch.get("bracelet_material")):
        out["Band Material"] = _text(watch["bracelet_material"])
    if watch.get("production_year"):
        out["Year Manufactured"] = _num(watch["production_year"])
    if watch.get("box_papers"):
        out["With Original Box/Packaging"] = "No" if watch["box_papers"] == "none" else "Yes"
        out["With Papers"] = "Yes" if watch["box_papers"] == "full_set" else "No"
    return out


def included(watch: dict) -> str:
    lines = {
        "none": ["Watch only. No box or papers."],
        "box": ["Watch and box. No papers."],
        "full_set": ["Watch, box and papers."],
    }.get(watch.get("box_papers"), [])
    links = _num(watch.get("spare_links"))
    if lines and links:
        lines.append(f"{links} spare link{'' if links == '1' else 's'}.")
    return "\n".join(lines)


# ── HTML ──────────────────────────────────────────────────────────────────────

def build(watch: dict, *, hero="", condition="", extra="", shipping=DEFAULT_SHIPPING,
          seller=DEFAULT_SELLER_NOTE, sections=tuple(SECTIONS), accent="") -> dict:
    """{"html", "warnings", "errors"}. Warnings name sections left out for lack of data; errors
    are things eBay doesn't allow and must be fixed before the listing is used."""
    accent = accent if re.fullmatch(r"#[0-9a-fA-F]{6}", accent or "") else accent_for(watch.get("color"))
    extra_specs, bad_lines = parse_extra(extra)
    specs = specifications(watch, extra_specs)
    content = {
        "hero": str(hero or "").strip(),
        "specs": specs if len(specs) > 3 else {},
        "condition": str(condition or "").strip(),
        "included": included(watch),
        "shipping": str(shipping or "").strip(),
        "seller": str(seller or "").strip(),
    }
    missing = {
        "hero": "Intro left out: there is no pitch text.",
        "specs": "Specifications left out: the record has almost none. Fill in the Edit tab.",
        "condition": "Condition left out: fill in the Condition box.",
        "included": "What's included left out: set Box and papers in the Edit tab.",
        "shipping": "Shipping & returns left out: the text is empty.",
        "seller": "Seller note left out: the text is empty.",
    }
    warnings = [missing[s] for s in SECTIONS if s in sections and not content[s]]
    warnings += [f"Extra spec ignored, write it as Label: value — {line}" for line in bad_lines]

    typed = " \n ".join([content["hero"], content["condition"], content["shipping"], content["seller"],
                         *(f"{k} {v}" for k, v in specs.items())])
    body = [_section(s, content[s], accent) for s in SECTIONS if s in sections and content[s]]
    return {"html": _page(watch, body, accent), "warnings": warnings, "errors": _policy_errors(typed)}


def title_errors(title: str) -> list:
    if not title.strip():
        return ["The title is empty."]
    over = len(title) - TITLE_MAX
    return ([f"The title is {over} character(s) too long."] if over > 0 else []) + _policy_errors(title)


def _policy_errors(text: str) -> list:
    errors = []
    if re.search(r"https?:|www\.|\b[\w-]+\.(com|net|org|shop|store)\b", text, re.I):
        errors.append("eBay doesn't allow links to other sites. Remove the web address.")
    if re.search(r"\S+@\S+\.\w+", text) or re.search(r"\(?\b\d{3}\)?[ .-]\d{3}[ .-]\d{4}\b", text):
        errors.append("eBay doesn't allow contact details. Remove the email address or phone number.")
    return errors


def _paragraphs(text: str) -> str:
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    return "".join(
        '<p style="margin:0 0 12px">' + "<br>".join(escape(_text(line)) for line in b.splitlines()) + "</p>"
        for b in blocks
    )


def _section(name: str, content, accent: str) -> str:
    if name == "hero":
        return _paragraphs(content)
    if name == "seller":
        return (f'<div style="background:{_mix(accent, 0.05)};border-left:4px solid {accent};'
                f'padding:12px 16px;margin-top:20px">{_paragraphs(content)}</div>')
    heading = (f'<h3 style="color:{accent};border-bottom:2px solid {accent};padding-bottom:4px;'
               f'margin:22px 0 10px;font-size:17px">{escape(SECTIONS[name])}</h3>')
    if name != "specs":
        return heading + _paragraphs(content)
    rows = "".join(
        f'<tr><td style="width:38%;padding:7px 8px;border-bottom:1px solid #eee;color:#666">{escape(k)}</td>'
        f'<td style="padding:7px 8px;border-bottom:1px solid #eee">{escape(v)}</td></tr>'
        for k, v in content.items()
    )
    return heading + f'<table style="width:100%;border-collapse:collapse;font-size:14px">{rows}</table>'


def _page(watch: dict, body: list, accent: str) -> str:
    name = " ".join(filter(None, [_text(watch.get("brand")), _text(watch.get("collection"))]))
    ref, model = _text(watch.get("reference")), _text(watch.get("jdm_model"))
    headline = " / ".join(filter(None, [model if model.lower() != ref.lower() else "", ref]))
    headline = " — ".join(filter(None, [headline, _text(watch.get("color"))]))
    size = _num(watch.get("diameter_mm"))
    caliber = _text(watch.get("caliber"))
    facts = [f"Caliber {caliber}" if caliber else _movement(watch), f"{size}mm" if size else "",
             _text(watch.get("case_material")), _text(watch.get("crystal_type"))]
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;color:#222;background:#fff;max-width:800px;'
        'margin:0 auto;line-height:1.55;font-size:15px">'
        f'<div style="background:{accent};color:#fff;padding:22px 24px">'
        f'<div style="font-size:12px;letter-spacing:2px;text-transform:uppercase;color:{_mix(accent, 0.3)}">'
        f'{escape(" · ".join(filter(None, [name, "Japan Domestic Market"])))}</div>'
        f'<div style="font-size:26px;font-weight:bold;line-height:1.25">{escape(headline)}</div>'
        f'<div style="font-size:14px;color:{_mix(accent, 0.15)}">{escape(" · ".join(filter(None, facts)))}</div>'
        '</div>'
        '<div style="border:1px solid #ddd;border-top:none;padding:20px 24px">' + "".join(body) + "</div></div>"
    )
