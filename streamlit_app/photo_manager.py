"""Pure helpers for the Watch page's Photos tab (no Streamlit calls, so they can be tested)."""
import math


def filename(key: str) -> str:
    return key.rsplit("/", 1)[-1]


def stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name else name


def plan_changes(current_keys: list, positions: dict, delete: set) -> tuple[list, list]:
    """New photo order and photos to delete, from the Arrange table.

    `positions` maps key -> the number typed in the Position column. Photos are ordered by
    that number; ties and blanks keep their current relative order, so renumbering one photo
    to 1 makes it the lead and shifts the rest down.
    """
    def pos(i_key):
        i, key = i_key
        value = positions.get(key)
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = math.inf
        if math.isnan(value):
            value = math.inf
        # On a tie with the photo already at that position, a photo moved up lands before it
        # and a photo moved down lands after it.
        if value < i + 1:
            tie = 0
        elif value > i + 1:
            tie = 2
        else:
            tie = 1
        return (value, tie, i)

    kept = [(i, k) for i, k in enumerate(current_keys) if k not in delete]
    order = [k for _, k in sorted(kept, key=pos)]
    return order, [k for k in current_keys if k in delete]


def upload_filename(slot: str, upload_name: str, existing_keys: list) -> str:
    """File name to upload to. A slot that already has a photo is replaced in place (same
    name, whatever the new file's extension), so it keeps its position and doesn't leave a
    second 01_dial behind."""
    for key in existing_keys:
        if stem(filename(key)) == slot:
            return filename(key)
    ext = upload_name.rsplit(".", 1)[-1].lower() if "." in upload_name else "jpg"
    return f"{slot}.{ext}"


def default_slots(slots: list, existing_keys: list, count: int) -> list:
    """Slot suggestions for `count` new files: empty slots first, in slot order."""
    used = {stem(filename(k)) for k in existing_keys}
    free = [s for s in slots if s not in used]
    picks = (free + [s for s in slots if s in used])[:count]
    return picks + [slots[-1]] * (count - len(picks))
