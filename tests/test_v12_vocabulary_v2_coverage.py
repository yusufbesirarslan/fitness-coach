"""V12-11: vocabulary v2 coverage, parity and compatibility with v1.

The scenario set (qualification/food_search_localization/scenarios_v2.py) was
committed before v2 was authored and is never edited to raise a score. The
floors below are the measured v2 values; a later vocabulary may only raise
them.
"""
import importlib.util
import json

import pytest

from app.services import food_display_locale
from app.services import food_search_vocabulary as vocab

ROOT = vocab.ASSET_DIR.parents[2]


def _scenarios():
    path = ROOT / "qualification" / "food_search_localization" / "scenarios_v2.py"
    spec = importlib.util.spec_from_file_location("scenarios_v2", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _doc(pin):
    return json.loads((vocab.ASSET_DIR / pin.file).read_text(encoding="utf-8"))


def test_v2_stays_retained_for_rollback_and_valid_against_v1():
    # v3 (independent PD8 review corrections) is ACTIVE; v2 stays pinned.
    assert vocab.RETAINED[1:] == (vocab.V2, vocab.V1)
    assert vocab.validate(_doc(vocab.V2), previous=_doc(vocab.V1)) == []


def test_every_v1_entry_is_carried_byte_for_byte():
    old = {e["id"]: e for e in _doc(vocab.V1)["entries"]}
    new = {e["id"]: e for e in _doc(vocab.V2)["entries"]}
    assert all(new[cid] == entry for cid, entry in old.items())
    added = [e for cid, e in new.items() if cid not in old]
    assert len(added) >= 300
    assert {e["since"] for e in added} == {2}
    assert _doc(vocab.V2)["brand_tokens"] == _doc(vocab.V1)["brand_tokens"]


def test_scenario_parity_improves_over_v1():
    scenarios = _scenarios()
    before = scenarios.score(vocab.load_pin(vocab.V1), vocab.resolve_with)["total"]
    after = scenarios.score(vocab.load_pin(vocab.V2), vocab.resolve_with)["total"]
    assert before == {"n": 193, "tr": 81, "en": 80, "parity": 76}
    assert after["n"] == 193
    assert after["tr"] >= 184 and after["en"] >= 185 and after["parity"] >= 178


@pytest.mark.parametrize("english, turkish", [
    ("Grilled Salmon", "Izgara somon"),
    ("Cold Brew Coffee", "Soğuk demleme kahve"),
    ("Chicken Sausage", "Tavuk sosis"),
    ("Hot Chocolate", "Sıcak çikolata"),
])
def test_new_exact_concepts_give_a_turkish_display_name(app, english, turkish):
    with app.app_context():
        fields = food_display_locale.name_fields(english, "tr")
    assert fields == {"display_name": turkish, "display_name_locale": "tr"}


def test_similar_and_regional_entries_never_rename_a_provider_food(app):
    # No Turkish label: the original provider name is shown unchanged (P-5).
    with app.app_context():
        assert vocab.current() is not None
        for entry in _doc(vocab.ACTIVE)["entries"]:
            if entry["since"] < 2 or entry.get("match") == "exact":
                continue
            for alias in entry["aliases"]["en"]:
                assert food_display_locale.name_fields(alias, "tr") == {
                    "display_name": alias, "display_name_locale": "en"}


# A new exact label whose head (the label without its parenthetical) is
# another entry's name would claim that entry's food. Each allowed case is a
# deliberate refinement whose qualifier names the difference.
QUALIFIED_REFINEMENTS = {
    ("legume.baked_beans", "tr"),   # Fasulye (domates soslu, konserve) vs choice.beans
    ("veg.turnip", "tr"),           # Şalgam (sebze) vs regional.salgam, the drink
    ("nut.trail_mix", "tr"),        # Karışık çerez (kuru meyveli) vs nut.mixed_nuts
}


def test_no_new_exact_label_names_a_different_entry():
    import re
    doc = _doc(vocab.V2)
    owner = {}
    for entry in doc["entries"]:
        for lang in ("tr", "en"):
            for text in [entry["label"][lang], *entry["aliases"][lang]]:
                key = vocab.normalize(text)
                if key:
                    owner.setdefault(key, set()).add(entry["id"])
    clashes = set()
    for entry in doc["entries"]:
        if entry["since"] != 2 or entry.get("match") != "exact":
            continue
        for lang in ("tr", "en"):
            head = re.sub(r"\s*\(.*?\)\s*", " ", entry["label"][lang]).strip()
            key = vocab.normalize(head)
            if key and owner.get(key, set()) - {entry["id"]}:
                clashes.add((entry["id"], lang))
    assert clashes == QUALIFIED_REFINEMENTS
