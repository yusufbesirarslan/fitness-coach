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
    assert set(grouped) == set(copy.LAUNCH_VERSIONS)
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
    offered = [d["purpose"] for d in status["available_disclosures"]]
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
