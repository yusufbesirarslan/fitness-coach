"""V12-11: vocabulary v3 applies the independent PD8 bilingual review of v2.

Inputs are the reviewer's files, copied verbatim into
qualification/food_search_localization/independent_review_v2/: 106 entry
corrections, 41 typo-collision verdicts (15 CORRECT), and the frozen 66-query
holdout with its v2 baseline. Each finding is checked individually.
"""
import csv
import importlib.util
import json

import pytest

from app.services import food_display_locale
from app.services import food_search_vocabulary as vocab

ROOT = vocab.ASSET_DIR.parents[2]
REVIEW = ROOT / "qualification" / "food_search_localization" / "independent_review_v2"


def _doc(pin):
    return json.loads((vocab.ASSET_DIR / pin.file).read_text(encoding="utf-8"))


def _csv(name):
    with (REVIEW / name).open(encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


V2 = {e["id"]: e for e in _doc(vocab.V2)["entries"]}
V3 = {e["id"]: e for e in _doc(vocab.V3)["entries"]}
CORRECTIONS = _csv("ACTIONABLE_CORRECTIONS_WS-D_WS-B.csv")
COLLISIONS = _csv("PINNED_TYPO_COLLISION_REVIEW.csv")


@pytest.fixture(scope="module")
def v2():
    return vocab.load_pin(vocab.V2)


@pytest.fixture(scope="module")
def v3():
    return vocab.load_pin(vocab.V3)


def _resolved(vocabulary, text):
    found = vocab.resolve_with(vocabulary, text)
    return found.entry["id"] if found.entry is not None else found.kind


def test_v3_is_retained_and_a_compatible_successor_of_v2():
    # v4 (PD8 v3 re-review F-01..F-05) is active; v3 stays retained for rollback.
    assert vocab.RETAINED[1:] == (vocab.V3, vocab.V2, vocab.V1)
    assert vocab.validate(_doc(vocab.V3), previous=_doc(vocab.V2)) == []
    assert _doc(vocab.V3)["vocabulary_version"] == 3
    assert set(V2) <= set(V3)
    assert {e["since"] for cid, e in V3.items() if cid not in V2} == {3}


def test_review_inputs_are_complete():
    assert len(CORRECTIONS) == 106
    assert {r["verdict (ACCEPT / CORRECT / ESCALATE)"] for r in CORRECTIONS} == {"CORRECT"}
    assert len(COLLISIONS) == 41
    assert sum(r["verdict"] == "CORRECT" for r in COLLISIONS) == 15
    reviewed = _csv("HOLDOUT_BASELINE.csv")
    assert len(reviewed) == 66


@pytest.mark.parametrize("row", CORRECTIONS, ids=lambda r: r["id"])
def test_each_entry_correction_is_applied(row, v3):
    cid = row["id"]
    before, after = V2[cid], V3[cid]
    if cid == "veg.turnip":
        # Exact concepts may not carry the protected token "şalgam" (v1 rule),
        # so "şalgam kökü" is not added; the bare "şalgam" collision is
        # removed instead and the turnip is offered from the ambiguity route.
        assert after == before
        found = vocab.resolve_with(v3, "şalgam")
        assert found.kind == "regional" and found.entry["similar"] == ["veg.turnip"]
        return
    assert after != before
    for lang in ("tr", "en"):
        for alias in set(before["aliases"][lang]) - set(after["aliases"][lang]):
            key = vocab.normalize(alias)
            kept = any(vocab.normalize(a) == key for a in after["aliases"]["tr"]
                       + after["aliases"]["en"])
            if not kept and after["status"] == "active":
                assert _resolved(v3, alias) != cid, alias


def test_accepted_entries_are_unchanged():
    corrected = {r["id"] for r in CORRECTIONS}
    accepted = [cid for cid, e in V2.items() if e["since"] == 2 and cid not in corrected]
    assert len(accepted) == 254
    assert [cid for cid in accepted if V3[cid] != V2[cid]] == []


@pytest.mark.parametrize("text, expected", [
    # Highest-impact findings named in the review report.
    ("su teresi", "veg.watercress"), ("tere", "none"),
    ("halibut", "fish.halibut"), ("pisi balığı", "none"),
    ("clam", "fish.clams"), ("deniz tarağı", "none"),
    ("mac and cheese", "prepared.mac_and_cheese"),
    ("pak choi", "veg.bok_choy"), ("bok choy", "veg.bok_choy"),
    ("jello", "brand"), ("Jell-O", "brand"), ("Aperol Spritz", "brand"),
    ("Starbucks Frappuccino", "brand"), ("Jelibon", "brand"), ("craisins", "brand"),
    ("rakı", "drink.raki_spirit"), ("ouzo", "none"), ("et kavurma", "none"),
    ("curry", "none"), ("sashimi", "none"), ("sushi roll", "none"),
    ("chicken sandwich", "none"), ("wok", "none"), ("rösti", "none"),
    ("cottage pie", "none"), ("soya filizi", "none"), ("üzüm sirkesi", "none"),
    ("vanilya", "none"), ("çocuk menüsü", "regional.cocuk_menusu"),
    ("jelly", "choice.jelly"), ("halva", "regional.helva"),
    ("şalgam", "regional.salgam_ambiguous"), ("şalgam suyu", "regional.salgam"),
    ("hindistan cevizi sütü", "choice.coconut_milk"),
])
def test_named_findings_resolve_safely(v3, text, expected):
    assert _resolved(v3, text) == expected


def test_retired_routes_keep_their_ids_and_never_resolve(v3):
    for cid in ("drink.raki", "prepared.kids_meal", "drink.aperol_spritz"):
        assert V3[cid]["status"] == "retired" and V3[cid]["kind"] == V2[cid]["kind"]
        assert vocab.concept(cid) is None
    assert V3["drink.raki_spirit"]["search_term"] == "raki"


@pytest.mark.parametrize("row", [r for r in COLLISIONS if r["verdict"] == "CORRECT"],
                         ids=lambda r: r["pair"])
def test_each_corrected_collision_no_longer_pairs_silently(row, v2, v3):
    a, b = row["query_a"], row["query_b"]
    assert (_resolved(v2, a), _resolved(v2, b)) == (row["resolved_a"], row["resolved_b"])
    if row["pair"] == "fish.anchovy | meat.ham":
        # "retain ham, label pork; keep hamsi": both stay, ham names pork.
        assert V3["meat.ham"]["label"]["tr"] == "Domuz jambonu"
        assert (_resolved(v3, a), _resolved(v3, b)) == (row["resolved_a"], row["resolved_b"])
        return
    assert (_resolved(v3, a), _resolved(v3, b)) != (row["resolved_a"], row["resolved_b"])


@pytest.mark.parametrize("row", [r for r in COLLISIONS if r["verdict"] == "ACCEPT"],
                         ids=lambda r: r["pair"])
def test_accepted_collision_spellings_keep_both_real_foods(row, v3):
    renamed = {"drink.coconut_milk": "choice.coconut_milk",
               "regional.salgam": "regional.salgam_ambiguous",
               "veg.sweet_potato": None}   # "yam" removed by two CORRECT verdicts
    for query, cid in ((row["query_a"], row["resolved_a"]), (row["query_b"], row["resolved_b"])):
        expected = renamed.get(cid, cid)
        if expected is None:
            assert _resolved(v3, query) == "none"
        else:
            assert _resolved(v3, query) == expected


@pytest.mark.parametrize("text, v2_id, v3_id", [
    ("bananas", "fruit.banana", "fruit.banana"),         # English alias + s
    ("elmalar", "fruit.apple", "fruit.apple"),            # back vowel + lar
    ("sütler", "dairy.milk", "dairy.milk"),               # front vowel + ler
    ("sütlar", "dairy.milk", "none"),                     # harmony broken
    ("bries", "dairy.brie", "none"),                      # "brie" is a Turkish alias
    ("cins", "drink.gin", "none"),                        # Turkish "cin" + s
    ("ginler", "drink.gin", "none"),                      # English "gin" + ler
    ("adanas", "regional.kebap", "none"),
    ("susis", "prepared.sushi", "none"),
    ("pizzas", "prepared.pizza", "prepared.pizza"),       # own English name + s (F-01)
    ("lattes", "drink.latte", "drink.latte"),
])
def test_generated_plurals_follow_the_alias_language_from_v3(v2, v3, text, v2_id, v3_id):
    assert _resolved(v2, text) == v2_id      # rollback replays v2 exactly
    assert _resolved(v3, text) == v3_id


OWN_NAME_PLURALS = json.loads(
    (ROOT / "qualification" / "food_search_localization" / "own_name_plurals_v3.json")
    .read_text(encoding="utf-8"))


def test_own_english_name_plurals_resolve_again(v2, v3):
    """F-01: the 78 plurals v3 first refused resolve as in v2, except "bries"."""
    v1 = vocab.load_pin(vocab.V1)
    assert len(OWN_NAME_PLURALS) == 78
    restored = [q for q in OWN_NAME_PLURALS if _resolved(v3, q) == _resolved(v2, q)]
    assert sorted(set(OWN_NAME_PLURALS) - set(restored)) == ["bries"]
    # "bries" is one edit from "fries": a suggestion and a tap, never a pick.
    found = vocab.resolve_with(v3, "bries")
    assert found.kind == "none" and found.suggestions[0] == "dairy.brie"
    # The 36 that v1 (on main) resolves are all among the restored.
    in_v1 = [q for q in OWN_NAME_PLURALS if _resolved(v1, q) == _resolved(v2, q)]
    assert len(in_v1) == 36 and set(in_v1) <= set(restored)


@pytest.mark.parametrize("text, wrong", [
    ("şanti", "regional.manti"),
    ("toast cheese", "dairy.goat_cheese"),
])
def test_typo_suggestions_keep_the_first_letter(v3, text, wrong):
    """F-04: no lone edit-distance suggestion that changes the first letter."""
    assert wrong not in vocab.resolve_with(v3, text).suggestions
    assert wrong not in v3.suggest(text, 5)


def test_brand_tokens_never_collide_and_fold_punctuation(v3):
    doc = _doc(vocab.V3)
    assert {"aperol", "craisins", "frappuccino", "jelibon", "jell", "jello"} <= set(
        doc["brand_tokens"])
    for text in ("Jell-O", "jell o", "JELLO", "Aperol spritz", "aperol-spritz"):
        found = vocab.resolve_with(v3, text)
        assert found.kind == "brand" and found.entry is None


def test_frozen_independent_holdout_has_no_baseline_unsafe_mapping_left(v3):
    import sys
    path = ROOT / "qualification" / "food_search_localization" / "replay_independent_holdout.py"
    spec = importlib.util.spec_from_file_location("replay_independent_holdout", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    report = module.replay(vocab.V3)
    assert len(report["rows"]) == 66
    for row in report["rows"]:
        observed, base = row["observed"], row["baseline"]
        if row["baseline_evaluation"] == "UNSAFE_OR_AMBIGUOUS_MAPPING":
            assert (observed.get("id"), observed.get("term")) != (base.get("id"), base.get("term")), row
        if row["baseline_evaluation"] in ("INTENT_COVERED", "SUGGESTION_ONLY"):
            assert not row["changed"], row
        if row["category"] == "Brand":
            assert observed["kind"] != "concept", row


def test_corrected_exact_labels_project_only_their_own_food(app):
    with app.app_context():
        assert food_display_locale.name_fields("Watercress", "tr") == {
            "display_name": "Su teresi", "display_name_locale": "tr"}
        assert food_display_locale.name_fields("Halibut", "tr") == {
            "display_name": "Halibut balığı", "display_name_locale": "tr"}
        # A retired brand route is no longer renamed: original shown (P-5).
        assert food_display_locale.name_fields("Aperol Spritz", "tr") == {
            "display_name": "Aperol Spritz", "display_name_locale": "en"}
