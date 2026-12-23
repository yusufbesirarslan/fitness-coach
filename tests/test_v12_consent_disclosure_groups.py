"""V12-03 unified onboarding consent: server-owned presentation groups.

Grouping is presentation only: grants, records and withdrawal stay per purpose.
"""
from test_mobile_coach_api import bearer  # noqa: F401  (fixture)

from app.services import ai_consent as consent, ai_consent_disclosures as copy


GROUP_IDS = ("training", "nutrition", "coach_weekly_checkin", "visual_progress")


def _entry(purpose):
    return {"purpose": purpose}


def test_groups_cover_every_launched_purpose_exactly_once(year_end_coach_capabilities):
    grouped = [purpose for _, purposes in copy.DISCLOSURE_GROUPS for purpose in purposes]
    assert len(grouped) == len(set(grouped))
    # WS-C 45_ §7.1 (R-1): every launched purpose is grouped exactly once,
    # except the context-only Coach capabilities, which are in no group.
    assert not set(grouped) & copy.CONTEXT_ONLY_PURPOSES
    # V12-08 W8-9: pump_check.comparison is grouped ahead of its launch (FD-1)
    # and shown only once offered; it is the one grouped unlaunched purpose.
    assert set(grouped) | copy.CONTEXT_ONLY_PURPOSES == set(copy.LAUNCH_VERSIONS) | {
        "pump_check.comparison"}
    assert tuple(group_id for group_id, _ in copy.DISCLOSURE_GROUPS) == GROUP_IDS


def test_projection_keeps_order_and_lists_only_offered_purposes():
    offered = [_entry(p) for p in ("pump_check.analysis", "coach.conversation",
                                   "training.plan", "qr_menu.analysis")]
    assert copy.disclosure_groups(offered) == [
        {"id": "training", "purposes": ["training.plan"]},
        {"id": "nutrition", "purposes": ["qr_menu.analysis"]},
        {"id": "coach_weekly_checkin", "purposes": ["coach.conversation"]},
        {"id": "visual_progress", "purposes": ["pump_check.analysis"]},
    ]


def test_group_with_nothing_offered_is_omitted_and_unknown_purpose_is_not_hidden():
    groups = copy.disclosure_groups([_entry("training.plan"), _entry("synthetic.new")])
    assert groups == [{"id": "training", "purposes": ["training.plan"]},
                      {"id": "other", "purposes": ["synthetic.new"]}]
    assert copy.disclosure_groups([]) == []


_EMPTY = {"generation": 0, "grants": {}}


def test_status_groups_exactly_the_published_disclosures(year_end_coach_capabilities):
    status = consent._public(dict(_EMPTY))
    assert {d["purpose"] for d in status["available_disclosures"]} == set(copy.LAUNCH_VERSIONS)
    offered = [d["purpose"] for d in status["available_disclosures"]
               if d["purpose"] not in copy.CONTEXT_ONLY_PURPOSES]
    grouped = [p for group in status["disclosure_groups"] for p in group["purposes"]]
    assert sorted(grouped) == sorted(offered)
    assert [g["id"] for g in status["disclosure_groups"]] == [
        group_id for group_id in GROUP_IDS
        if any(p in offered for p in dict(copy.DISCLOSURE_GROUPS)[group_id])]


def test_unapproved_capability_purpose_is_not_grouped(year_end_coach_capabilities, monkeypatch):
    from app.services import coach_capabilities
    monkeypatch.setattr(coach_capabilities, "APPROVED_VERSIONS", {})
    status = consent._public(dict(_EMPTY))
    grouped = {p for group in status["disclosure_groups"] for p in group["purposes"]}
    assert not grouped & coach_capabilities.CAPABILITY_PURPOSES


def test_native_status_is_additive_for_older_clients(client, make_user, bearer, monkeypatch,
                                                      year_end_coach_capabilities):
    # SQLite never claims consent authority (503); the PG read is covered by the
    # existing consent PG suites. This pins the wire shape over the real _public.
    monkeypatch.setattr(consent, "status", lambda owner: consent._public(dict(_EMPTY)))
    monkeypatch.setattr(copy, "EXPANDED_OFFERS", frozenset())  # pin the closed wire shape
    user = make_user("v12_consent_groups_api")
    response = client.get("/api/v1/ai-consent", headers=bearer(user))
    assert response.status_code == 200
    body = response.json
    # FD-4/FD-5 adds two more additive members (record 43 C-2, X-2).
    assert set(body) == {"generation", "scopes", "available_disclosures", "disclosure_groups",
                         "upgrade_disclosures", "granted_versions"}
    assert body["upgrade_disclosures"] == [] and body["granted_versions"] == {}
    assert body["generation"] == 0 and body["scopes"] == {}
    for group in body["disclosure_groups"]:
        assert set(group) == {"id", "purposes"}
    assert [g["id"] for g in body["disclosure_groups"]] == list(GROUP_IDS)


def test_coach_capabilities_are_context_only_never_grouped(year_end_coach_capabilities):
    """WS-C 45_ §7.1 (R-1): #533 offers the capabilities in context only."""
    from app.services import coach_capabilities
    assert copy.CONTEXT_ONLY_PURPOSES == {"coach.training_plan_edit",
                                          "coach.nutrition_plan_access"}
    assert copy.CONTEXT_ONLY_PURPOSES == set(coach_capabilities.CAPABILITY_PURPOSES)
    status = consent._public(dict(_EMPTY))
    offered = {d["purpose"] for d in status["available_disclosures"]}
    # Still published for the request card and Settings (C-1: listing unchanged) ...
    assert copy.CONTEXT_ONLY_PURPOSES <= offered
    # ... but in no group, not even the ``other`` fallback.
    grouped = {p for group in status["disclosure_groups"] for p in group["purposes"]}
    assert not grouped & copy.CONTEXT_ONLY_PURPOSES
    assert "other" not in {g["id"] for g in status["disclosure_groups"]}
    assert "coach.weekly_checkin_review" in dict(
        (g["id"], g["purposes"]) for g in status["disclosure_groups"])["coach_weekly_checkin"]
    direct = copy.disclosure_groups([_entry(p) for p in sorted(copy.CONTEXT_ONLY_PURPOSES)])
    assert direct == []


def test_available_disclosures_listing_is_unchanged_by_r1(year_end_coach_capabilities, monkeypatch):
    before = copy.available_disclosures()
    monkeypatch.setattr(copy, "CONTEXT_ONLY_PURPOSES", frozenset())
    assert copy.available_disclosures() == before
    status = consent._public(dict(_EMPTY))
    assert status["available_disclosures"] == before
