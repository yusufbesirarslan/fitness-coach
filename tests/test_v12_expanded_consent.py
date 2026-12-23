"""FD-4 / FD-5 expanded consent (WS-C records 42/43/45): source contract.

Pure checks over the real registry. Grant writes, the event audit trail and the
real HTTP status/admission path are in ``test_v12_expanded_consent_pg.py``.
"""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from app.services import ai_consent as consent, ai_consent_disclosures as copy

PUMP_L, PUMP_S = "d1-closure02-pump-check-candidate", "v12-pump-check-analysis-v2"
WEEK_L, WEEK_S = "d1-pd6-weekly-checkin-review-v1", "d1-pd6-weekly-checkin-review-v2"
CASES = [  # (legacy version, expanded version, legacy feature, expanded feature)
    (PUMP_L, PUMP_S, "vision", "vision_goal"),
    (WEEK_L, WEEK_S, "coach_weekly_review", "coach_weekly_review_workouts"),
]
# Record 42/43/45 pins: each file's SHA-256 in 42_texts/ equals its digest.
PINS = {
    (PUMP_S, "en"): "854ab7a6eb543fcd39798bcd6e4e0677ed60e43375914a9e8d2102bc8c1243d1",
    (PUMP_S, "tr"): "eca73d99956c02f2c6474ba9282296b0a88fa0913b1346a157727cb3a9a05a2f",
    (WEEK_S, "en"): "ab014d39e0e7487726fc4d3807de74cffd75aeaa940a5c5b42530ad22c0e5e81",
    (WEEK_S, "tr"): "1b2894126544a69b8c341c2c2d9ac70b1638b294130cfa2e6f1f76dda4d2893a",
}
ROUTE = ("bedrock", "eu.anthropic.claude-sonnet-5-5")


@pytest.fixture
def open_switch(monkeypatch):
    def _open(*versions):
        monkeypatch.setattr(copy, "EXPANDED_OFFERS", frozenset(versions))
    return _open


def _record(version, locale="en", revoked=False):
    policy = consent.POLICIES[version]
    return {"version": version, "locale": locale, "text_digest": dict(policy.texts)[locale],
            "contract_digest": consent.contract_digest(policy), "action": "affirmative_grant",
            "state": "revoked" if revoked else "granted",
            "granted_at": (datetime.utcnow() - timedelta(minutes=5)).isoformat(),
            "revoked_at": datetime.utcnow().isoformat() if revoked else None}


def _state(*records, generation=3):
    return {"generation": generation,
            "grants": {consent.POLICIES[r["version"]].purpose: r for r in records}}


# ── registration (42 V-1..V-6, 45 pins) ──────────────────────────────────────

def test_expanded_texts_are_the_pinned_record_bytes():
    for (version, locale), digest in PINS.items():
        assert dict(consent.POLICIES[version].texts)[locale] == digest
        body = copy.PUBLISHED_TEXTS[(version, locale)]
        assert sha256(body.encode("utf-8")).hexdigest() == digest
    assert copy.localized_texts(consent.POLICIES[PUMP_S]) is not None
    assert copy.localized_texts(consent.POLICIES[WEEK_S]) is not None


def test_weekly_v2_in_app_copies_are_byte_identical_siblings():
    folder = Path(consent.__file__).parent / "weekly_review"
    for locale in ("en", "tr"):
        raw = (folder / f"PD6_DISCLOSURE_V2.{locale}.txt").read_bytes()
        assert raw.decode("utf-8") == copy.PUBLISHED_TEXTS[(WEEK_S, locale)]
        # v1 copies are untouched (the legacy contract still references them).
        v1 = (folder / f"PD6_DISCLOSURE.{locale}.txt").read_bytes()
        assert sha256(v1).hexdigest() == dict(consent.POLICIES[WEEK_L].texts)[locale]


@pytest.mark.parametrize("legacy,expanded,legacy_feature,feature", CASES)
def test_relation_is_static_and_only_widens_categories(legacy, expanded, legacy_feature, feature):
    s, l = consent.POLICIES[expanded], consent.POLICIES[legacy]
    assert consent.EXPANSIONS[expanded] == consent.Expansion(legacy, feature, legacy_feature)
    assert consent.covers(expanded)
    assert s.purpose == l.purpose and set(l.categories) < set(s.categories)
    assert s.recipients == l.recipients and s.external_scopes == l.external_scopes == ()
    assert consent.BINDINGS[feature] == (s.purpose, s.categories)
    assert consent.BINDINGS[legacy_feature] == (l.purpose, l.categories)   # unchanged
    assert not consent.covers(legacy)                                     # never L -> S


@pytest.mark.parametrize("change", ["equal_categories", "other_purpose", "extra_recipient",
                                    "external_scope", "binding_drift"])
def test_a_declared_relation_that_does_not_strictly_widen_is_not_honoured(monkeypatch, open_switch,
                                                                          change):
    from dataclasses import replace
    from types import MappingProxyType
    legacy = consent.POLICIES[PUMP_L]
    expanded = consent.POLICIES[PUMP_S]
    bindings = dict(consent.BINDINGS)
    if change == "equal_categories":
        expanded = replace(expanded, categories=legacy.categories)
        bindings["vision_goal"] = (expanded.purpose, expanded.categories)
    elif change == "other_purpose":
        expanded = replace(expanded, purpose="qr_menu.analysis")
    elif change == "extra_recipient":
        expanded = replace(expanded, recipients=expanded.recipients + (("openai", "gpt-4o-mini"),))
    elif change == "external_scope":
        expanded = replace(expanded, external_scopes=("public_https_menu_source",))
    else:
        bindings["vision_goal"] = (expanded.purpose, expanded.categories[:-1] + ("tool_results",))
    monkeypatch.setattr(consent, "POLICIES", MappingProxyType(dict(consent.POLICIES, **{PUMP_S: expanded})))
    monkeypatch.setattr(consent, "BINDINGS", MappingProxyType(bindings))
    open_switch(PUMP_S)
    assert not consent.covers(PUMP_S)
    assert not consent.expansion_open(PUMP_S)
    assert consent.admitted_version(PUMP_S) is None      # never admitted under either binding
    assert copy.upgrade_disclosures() == []


def test_goal_and_workout_categories_exist_only_in_the_expanded_contracts():
    assert set(consent.POLICIES[PUMP_S].categories) - set(consent.POLICIES[PUMP_L].categories) \
        == {"fitness_preferences"}                                        # FD-4 goal
    assert set(consent.POLICIES[WEEK_S].categories) - set(consent.POLICIES[WEEK_L].categories) \
        == {"training_history"}                                           # FD-5 workouts


def test_staging_switch_opens_exactly_fd4_fd5_and_launch_versions_unchanged():
    # Founder FD-1 GO 12-22: opened in the release source; production deploy
    # waits for the published, verified Privacy §5 / Terms (43 P-6, 42 V-5).
    assert copy.EXPANDED_OFFERS == frozenset({"v12-pump-check-analysis-v2", "d1-pd6-weekly-checkin-review-v2"})
    assert copy.LAUNCH_VERSIONS["pump_check.analysis"] == PUMP_L
    assert copy.LAUNCH_VERSIONS["coach.weekly_checkin_review"] == WEEK_L
    assert all(consent.expansion_open(v) for v in consent.EXPANSIONS)
    assert {d["version"] for d in copy.upgrade_disclosures()} == set(consent.EXPANSIONS)


def test_a_switch_entry_alone_cannot_open_without_its_exact_text(open_switch, monkeypatch):
    open_switch(PUMP_S)
    assert consent.expansion_open(PUMP_S)
    texts = dict(copy.PUBLISHED_TEXTS)
    texts.pop((PUMP_S, "tr"))
    monkeypatch.setattr(copy, "PUBLISHED_TEXTS", texts)
    assert not consent.expansion_open(PUMP_S)
    assert copy.upgrade_disclosures() == []


def test_a_switch_entry_alone_cannot_open_unless_legacy_is_launched(open_switch, monkeypatch):
    open_switch(PUMP_S)
    monkeypatch.setattr(copy, "LAUNCH_VERSIONS", dict(copy.LAUNCH_VERSIONS,
                                                       **{"pump_check.analysis": "other"}))
    assert not consent.expansion_open(PUMP_S)


# ── C-1 / C-2: legacy listing frozen, offer additive ─────────────────────────

@pytest.mark.parametrize("launch", ["real", "empty"])
def test_legacy_listing_never_carries_an_expanded_version(open_switch, monkeypatch, launch):
    before = copy.available_disclosures()
    open_switch(PUMP_S, WEEK_S)
    if launch == "empty":
        monkeypatch.setattr(copy, "LAUNCH_VERSIONS", {})
    listed = copy.available_disclosures()
    assert not {d["version"] for d in listed} & set(consent.EXPANSIONS)
    if launch == "real":
        assert listed == before                      # byte-identical, switch on or off


def test_upgrade_offer_has_the_legacy_entry_shape_and_opens_per_purpose(open_switch):
    legacy = {d["purpose"]: d for d in copy.available_disclosures()}
    open_switch(PUMP_S)
    offers = copy.upgrade_disclosures()
    assert [o["version"] for o in offers] == [PUMP_S]            # weekly still closed
    assert set(offers[0]) == set(legacy["pump_check.analysis"])
    assert offers[0]["contract_digest"] == consent.contract_digest(consent.POLICIES[PUMP_S])
    assert set(offers[0]["localized_texts"]) == {"en", "tr"}
    open_switch(PUMP_S, WEEK_S)
    assert [o["version"] for o in copy.upgrade_disclosures()] == [PUMP_S, WEEK_S]


def test_disclosure_groups_are_unchanged_by_the_offer(open_switch):
    before = consent._public({"generation": 0, "grants": {}})["disclosure_groups"]
    open_switch(PUMP_S, WEEK_S)
    assert consent._public({"generation": 0, "grants": {}})["disclosure_groups"] == before


# ── X-2: display alias, true version additive (T-2, T-4, T-5, T-9) ───────────

LEGACY_MEMBERS = ("generation", "scopes", "available_disclosures", "disclosure_groups")


@pytest.mark.parametrize("switch", [(), (PUMP_S, WEEK_S)])
def test_legacy_members_are_identical_for_a_user_without_an_expanded_grant(open_switch, switch):
    closed = consent._public(_state(_record(PUMP_L), _record(WEEK_L, "tr")))
    open_switch(*switch)
    status = consent._public(_state(_record(PUMP_L), _record(WEEK_L, "tr")))
    assert {k: status[k] for k in LEGACY_MEMBERS} == {k: closed[k] for k in LEGACY_MEMBERS}
    assert status["scopes"]["pump_check.analysis"] == {"state": "granted", "version": PUMP_L}
    assert status["granted_versions"] == {"pump_check.analysis": PUMP_L,
                                          "coach.weekly_checkin_review": WEEK_L}


@pytest.mark.parametrize("switch", [(), (PUMP_S, WEEK_S)])
@pytest.mark.parametrize("legacy,expanded,_lf,_f", CASES)
def test_expanded_holder_reads_as_legacy_on_101127(open_switch, switch, legacy, expanded, _lf, _f):
    open_switch(*switch)
    status = consent._public(_state(_record(expanded)))
    purpose = consent.POLICIES[expanded].purpose
    assert status["scopes"][purpose] == {"state": "granted", "version": legacy}
    assert status["granted_versions"] == {purpose: expanded}
    assert expanded not in {d["version"] for d in status["available_disclosures"]}


def test_revoked_expanded_grant_is_not_granted_anywhere(open_switch):
    open_switch(PUMP_S)
    status = consent._public(_state(_record(PUMP_S, revoked=True)))
    assert status["scopes"]["pump_check.analysis"]["state"] == "unavailable"
    assert status["granted_versions"] == {}


# ── C-4 / X-5 / V-1: admission by the stored version ─────────────────────────

@pytest.mark.parametrize("legacy,expanded,legacy_feature,feature", CASES)
def test_selection_matrix(open_switch, legacy, expanded, legacy_feature, feature):
    open_switch()  # start explicitly closed
    select = consent.selected_feature
    assert select(_state(_record(legacy)), legacy_feature) == legacy_feature
    assert select(_state(_record(expanded)), legacy_feature) == legacy_feature   # closed: X-5
    open_switch(expanded)
    assert select(_state(_record(legacy)), legacy_feature) == legacy_feature     # never upgraded
    assert select(_state(_record(expanded)), legacy_feature) == feature
    for state in (_state(), _state(_record(expanded, revoked=True))):
        with pytest.raises(consent.ConsentDenied) as refused:
            select(state, legacy_feature)
        assert refused.value.code == "AI_CONSENT_REQUIRED"
    unknown = dict(_record(expanded), version="v12-pump-check-analysis-v9")
    with pytest.raises(consent.ConsentDenied):
        select({"generation": 1, "grants": {consent.POLICIES[expanded].purpose: unknown}},
               legacy_feature)


def test_selection_never_crosses_purposes(open_switch):
    open_switch(PUMP_S)
    with pytest.raises(consent.ConsentDenied):
        consent.selected_feature(_state(_record(PUMP_S)), "coach_weekly_review")


def _authorizes(state, feature):
    try:
        consent._authorize(state, consent.BINDINGS[feature], *ROUTE)
        return True
    except consent.ConsentDenied as error:
        return error.code


@pytest.mark.parametrize("legacy,expanded,legacy_feature,feature", CASES)
def test_each_grant_is_admitted_under_exactly_one_binding(open_switch, legacy, expanded,
                                                         legacy_feature, feature):
    scope = "AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE"
    open_switch()  # start explicitly closed
    l_state, s_state = _state(_record(legacy)), _state(_record(expanded))
    # Switch closed: L -> L only; S -> L only (narrower than consented, X-5).
    assert _authorizes(l_state, legacy_feature) is True
    assert _authorizes(l_state, feature) == scope
    assert _authorizes(s_state, legacy_feature) is True
    assert _authorizes(s_state, feature) == scope
    open_switch(expanded)
    # Switch open (42 V-1 both directions): L -> L only; S -> S only.
    assert _authorizes(l_state, legacy_feature) is True
    assert _authorizes(l_state, feature) == scope
    assert _authorizes(s_state, feature) is True
    assert _authorizes(s_state, legacy_feature) == scope


def test_an_expanded_operation_stops_when_the_switch_closes(open_switch, monkeypatch):
    open_switch(PUMP_S)
    state = _state(_record(PUMP_S))
    authority = consent.OperationAuthority(1, "vision_goal", state["generation"], PUMP_S)
    consent._check_operation(state, authority)              # open: passes
    open_switch()
    with pytest.raises(consent.ConsentDenied) as refused:
        consent._check_operation(state, authority)
    assert refused.value.code == "AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE"


def test_expanded_operation_family_requires_operation_authority():
    expanded = {entry.feature for entry in consent.EXPANSIONS.values()}
    assert expanded == {"vision_goal", "coach_weekly_review_workouts"}
    for feature in expanded:
        # No captured operation: refused, never a fallback to the current generation.
        with pytest.raises(consent.ConsentDenied) as refused:
            consent.admission_generation(7, feature)
        assert refused.value.code == "AI_CONSENT_PATH_UNAVAILABLE"
    assert consent.OperationAuthority.from_context(
        7, {"owner": 7, "feature": "coach_weekly_review_workouts", "generation": 2,
            "version": WEEK_S}).feature == "coach_weekly_review_workouts"


# ── #615 review P3-1: a corrupt stored version fails closed, never raises ────

CORRUPT_VERSIONS = ([], ["v12-pump-check-analysis-v2"], {}, {"v": 1}, 7, 1.5, True, None, b"x")


@pytest.mark.parametrize("version", CORRUPT_VERSIONS, ids=repr)
def test_corrupt_version_is_never_an_expanded_version(open_switch, version):
    open_switch(PUMP_S, WEEK_S)
    assert consent._expansion(version) is None
    assert consent.covers(version) is False
    assert consent.expansion_open(version) is False
    assert consent.admitted_version(version) is None


@pytest.mark.parametrize("version", CORRUPT_VERSIONS, ids=repr)
@pytest.mark.parametrize("legacy,expanded,legacy_feature,feature", CASES)
def test_corrupt_stored_record_is_unavailable_everywhere(open_switch, version, legacy, expanded,
                                                         legacy_feature, feature):
    open_switch(expanded)
    purpose = consent.POLICIES[legacy].purpose
    for record in ({"version": version}, {**_record(legacy), "version": version}):
        state = {"generation": 4, "grants": {purpose: record}}
        public = consent._public(state)                           # GET status: no exception
        assert public["scopes"][purpose] == {"state": "unavailable", "version": version}
        assert purpose not in public["granted_versions"]
        with pytest.raises(consent.ConsentDenied) as error:      # admission: fail closed
            consent.selected_feature(state, legacy_feature)
        assert error.value.code == "AI_CONSENT_REQUIRED"
        grant = {"purpose": purpose, "version": legacy}
        assert consent._retains_expanded(grant, record) is False  # a re-grant replaces it
    assert consent._retains_expanded({"purpose": purpose, "version": legacy}, "not-a-dict") is False
