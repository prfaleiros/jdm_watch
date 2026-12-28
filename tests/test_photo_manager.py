import math

import pytest

from photo_manager import default_slots, plan_changes, upload_filename

P = "photos/abc123/"
A, B, C, D = (P + n for n in ("01_dial.jpg", "02_caseback.jpg", "03_crown.jpg", "04_side.jpg"))
KEYS = [A, B, C, D]


def positions(*nums):
    return dict(zip(KEYS, nums))


@pytest.mark.parametrize("nums,expected", [
    ((1, 2, 3, 4), [A, B, C, D]),            # unchanged
    ((1, 2, 1, 4), [C, A, B, D]),            # C typed as 1 -> new lead
    ((1, 4, 3, 4), [A, C, D, B]),            # B moved to the end
    ((1, 3, 3, 4), [A, C, B, D]),            # B moved down one
    ((4, 3, 2, 1), [D, C, B, A]),            # full reverse
    ((1, None, 3, math.nan), [A, C, B, D]),  # blanks go last, in current order
])
def test_reorder(nums, expected):
    order, deleted = plan_changes(KEYS, positions(*nums), set())
    assert order == expected
    assert deleted == []


def test_delete_removes_from_order_and_reports():
    order, deleted = plan_changes(KEYS, positions(1, 2, 3, 4), {A, C})
    assert order == [B, D]
    assert deleted == [A, C]


def test_upload_replaces_existing_slot_in_place():
    assert upload_filename("01_dial", "IMG_2041.PNG", KEYS) == "01_dial.jpg"
    assert upload_filename("05_bracelet", "IMG_2041.PNG", KEYS) == "05_bracelet.png"
    assert upload_filename("06_clasp", "noext", KEYS) == "06_clasp.jpg"


def test_default_slots_prefer_empty_ones():
    slots = ["01_dial", "02_caseback", "03_crown", "04_side", "05_bracelet"]
    assert default_slots(slots, [A, C], 3) == ["02_caseback", "04_side", "05_bracelet"]
    assert default_slots(slots, [], 7)[-1] == "05_bracelet"
