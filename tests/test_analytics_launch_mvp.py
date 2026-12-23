"""Analytics launch MVP (#547 AXISAI-FIRST-PARTY-ANALYTICS-LAUNCH-MVP-IMPLEMENTATION-02).

FD-2/FD-2b: seven client observation families admitted only through the exact
semantic allowlist (union of catalog combination blocks, pinned), the canonical
server ``workout_completed``, ingress fencing (closed capture, no retroactive
capture), first-party storage, and the extended founder reports. Everything
that opens anything is SYNTHETIC (fixtures reused from the Phase 2 suite).
"""
import hashlib
import itertools
import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import ProductAnalyticsEvent, ProductAnalyticsOutbox, User
from app.services.product_analytics import (FLAG, allowlist, catalog, consent, fence, ingress,
                                            queries, reporting, settings, store)
from app.services.product_analytics.catalog import NOTICE_VERSION
from tests.test_first_party_analytics_phase2 import (  # noqa: F401  (fixtures)
    FOUNDER, POLICY, Plane, _consent, _events, _outbox, _pass, approved, journal, no_network,
    opened, reporter)

FAMILIES = allowlist.CLIENT_FAMILIES
LEGACY_CLIENT = {"axis_v2_app_opened", "axis_v2_app_resumed", "axis_v2_onboarding_started",
                 "axis_v2_onboarding_step_completed", "axis_v2_training_plan_requested",
                 "axis_v2_plan_viewed", "axis_v2_progress_viewed", "axis_v2_coach_message_sent"}
#: Property keys a client event may ever carry. Anything that could hold a URL,
#: route, identifier, text, health/nutrition value or device fingerprint is absent.
ALLOWED_KEYS = {"entry", "app_version", "duration", "screens", "end", "screen", "flow", "step",
                "feature", "outcome", "attempt", "latency", "category"}


# ── 1. exact semantic allowlist ─────────────────────────────────────────────


def test_the_client_allowlist_is_exact_pinned_and_smaller_than_the_cross_product():
    assert set(allowlist.CLIENT_CEILING) == set(FAMILIES)
    assert len(allowlist.CLIENT_CEILING) == allowlist.CLIENT_EVENT_COUNT == 7
    total = sum(len(v) for v in allowlist.CLIENT_CEILING.values())
    assert total == allowlist.CLIENT_VARIANT_COUNT == 1008
    assert allowlist._digest(allowlist.CLIENT_CEILING) == allowlist.CLIENT_VARIANT_DIGEST
    cross = 0
    for name in FAMILIES:
        props = catalog.EVENTS[name]["properties"]
        size = 1
        for values in props.values():
            size *= len(values)
        cross += size
        for variant in allowlist.CLIENT_CEILING[name]:
            assert catalog.valid_properties(name, dict(variant), "client")
            assert len(store.variant_of(dict(variant))) <= store.MAX_VARIANT
    assert cross > total          # semantic, not the permissive cross-product
    assert not set(allowlist.CLIENT_CEILING) & LEGACY_CLIENT
    assert not set(allowlist.CLIENT_CEILING) & set(allowlist.CEILING)


def test_catalog_drift_fails_closed(monkeypatch):
    spec = catalog.EVENTS["axis_v2_flow_step"]
    monkeypatch.setitem(spec, "combinations",
                        spec["combinations"] + [{"flow": ["workout"], "step": ["accepted"]}])
    drifted = allowlist._client_ceiling()
    assert allowlist._digest(drifted) != allowlist.CLIENT_VARIANT_DIGEST
    monkeypatch.setitem(spec, "combinations", [{"flow": ["workout"], "step": ["teleported"]}])
    with pytest.raises(RuntimeError):
        allowlist._client_ceiling()


@pytest.mark.parametrize("name, properties, expected", [
    ("axis_v2_app_error", {"screen": "coach", "feature": "coach_message",
                           "category": "rate_limited", "app_version": "1.0.0"}, True),
    ("axis_v2_app_error", {"screen": "today", "feature": "coach_message",
                           "category": "offline", "app_version": "1.0.0"}, False),
    ("axis_v2_app_error", {"screen": "workout", "feature": "workout_save",
                           "category": "rate_limited", "app_version": "1.0.0"}, False),
    ("axis_v2_app_error", {"screen": "workout", "feature": "workout_save",
                           "category": "exception", "app_version": "1.0.0"}, False),
    ("axis_v2_app_error", {"screen": "settings", "feature": "none",
                           "category": "exception", "app_version": "other"}, True),
    ("axis_v2_feature_interaction", {"feature": "food_log", "outcome": "timeout",
                                     "attempt": "first", "latency": "lt1s"}, False),
    ("axis_v2_feature_interaction", {"feature": "food_log", "outcome": "timeout",
                                     "attempt": "retry", "latency": "gt30s"}, True),
    ("axis_v2_feature_interaction", {"feature": "check_in", "outcome": "rate_limited",
                                     "attempt": "first", "latency": "lt1s"}, False),
    ("axis_v2_feature_interaction", {"feature": "coach_message", "outcome": "cancelled",
                                     "attempt": "first", "latency": "1_3s"}, False),
    ("axis_v2_flow_step", {"flow": "workout", "step": "accepted"}, False),
    ("axis_v2_flow_step", {"flow": "plan_create", "step": "accepted"}, True),
    ("axis_v2_session_summary", {"duration": "lt10s", "screens": "gt10",
                                 "end": "background"}, False),
    ("axis_v2_session_summary", {"duration": "1_5m", "screens": "gt10", "end": "sign_out"}, True),
    ("axis_v2_screen_viewed", {"screen": "check_in"}, True),
    ("axis_v2_screen_viewed", {"screen": "coach/thread/42"}, False),
    ("axis_v2_session_started", {"entry": "cold", "app_version": "1.0.0", "x": "y"}, False),
    # Founder analytics GO 12-22: the actual release version 1.2.0 is admitted;
    # 1.0.0 and other stay admitted for older clients.
    ("axis_v2_session_started", {"entry": "cold", "app_version": "1.2.0"}, True),
    ("axis_v2_session_started", {"entry": "warm", "app_version": "1.0.0"}, True),
    ("axis_v2_session_started", {"entry": "warm", "app_version": "1.2.1"}, False),
    ("axis_v2_app_error", {"screen": "coach", "feature": "coach_message",
                           "category": "rate_limited", "app_version": "1.2.0"}, True),
    ("axis_v2_app_error", {"screen": "workout", "feature": "workout_save",
                           "category": "rate_limited", "app_version": "1.2.0"}, False),
    # 1.2.0 stops sending workout started/exited_unfinished (mobile); the server
    # keeps admitting them for older clients and historical compatibility.
    ("axis_v2_flow_step", {"flow": "workout", "step": "finished"}, True),
    ("axis_v2_flow_step", {"flow": "workout", "step": "started"}, True),
    ("axis_v2_flow_step", {"flow": "workout", "step": "exited_unfinished"}, True),
])
def test_semantic_combinations(name, properties, expected):
    assert allowlist.permitted(name, properties, "client") is expected
    assert allowlist.permitted(name, properties, "server") is False


def test_no_client_property_can_carry_identity_text_or_health_values():
    for name in FAMILIES:
        props = catalog.EVENTS[name]["properties"]
        assert set(props) <= ALLOWED_KEYS, name
        for values in props.values():
            for value in values:
                assert len(value) <= 20 and "/" not in value and "@" not in value
                assert value.replace("_", "").replace(".", "").isalnum()


def test_server_workout_completed_is_canonical_and_never_a_client_event():
    assert allowlist.permitted("axis_v2_workout_completed", {}, "server")
    assert not allowlist.permitted("axis_v2_workout_completed", {}, "client")
    assert catalog.EVENTS["axis_v2_workout_completed"]["authority"] == "server"


def test_the_notice_version_is_v2_and_the_mobile_mirror_is_the_same_file():
    assert NOTICE_VERSION == "analytics-first-party-optin-v2"
    assert catalog.CATALOG["product_scope_approval"]["LAUNCH-MVP"]["client_events"] == list(
        FAMILIES)


# ── 2. ingress and capture ──────────────────────────────────────────────────


def _item(name, props, at=None):
    at = at or datetime.utcnow()
    return {"event_id": str(uuid.uuid4()), "name": name,
            "occurred_at": at.isoformat(timespec="milliseconds") + "Z", "properties": props}


def _body(grant, items):
    return json.dumps({"schema_version": 2, "consent_grant": grant, "events": items}).encode()


GOOD = [
    ("axis_v2_session_started", {"entry": "cold", "app_version": "1.0.0"}),
    ("axis_v2_screen_viewed", {"screen": "coach"}),
    ("axis_v2_screen_engagement", {"screen": "coach", "duration": "1_3m"}),
    ("axis_v2_flow_step", {"flow": "coach_change", "step": "shown"}),
    ("axis_v2_feature_interaction", {"feature": "coach_message", "outcome": "success",
                                     "attempt": "first", "latency": "3_10s"}),
    ("axis_v2_app_error", {"screen": "coach", "feature": "coach_message",
                           "category": "timeout", "app_version": "1.0.0"}),
    ("axis_v2_session_summary", {"duration": "1_5m", "screens": "2_3", "end": "background"}),
]


def test_allowlisted_client_events_are_stored_as_client_rows(opened, make_user, no_network):
    user = make_user("mvp-ingress")
    consent.grant(user.id, NOTICE_VERSION)
    row = _consent(user.id)
    items = [_item(n, p) for n, p in GOOD] + [
        _item("axis_v2_app_opened", {}),                                   # legacy
        _item("axis_v2_flow_step", {"flow": "workout", "step": "accepted"}),   # semantic
        _item("axis_v2_workout_completed", {}),                            # server authority
    ]
    assert ingress.accept(user.id, _body(row.grant_id, items)) == (7, 3)
    stats = _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert stats["capture"] == "running" and stats["sent"] == 7
    stored = {(e.name, e.variant, e.source) for e in _events()}
    assert stored == {(n, store.variant_of(p), "client") for n, p in GOOD}


def test_ingress_drops_everything_while_capture_is_refused(opened, make_user, monkeypatch):
    user = make_user("mvp-closed")
    consent.grant(user.id, NOTICE_VERSION)
    row = _consent(user.id)
    monkeypatch.setattr(fence, "APPROVED_NOTICE", None)
    assert ingress.accept(user.id, _body(row.grant_id, [_item(*GOOD[1])])) == (0, 1)
    assert _outbox() == []


def test_ingress_never_captures_before_the_grant_subject_existed(opened, make_user):
    user = make_user("mvp-retro")
    consent.grant(user.id, NOTICE_VERSION)
    row = _consent(user.id)
    before = row.subject_issued_at - timedelta(minutes=5)
    assert ingress.accept(user.id, _body(row.grant_id, [_item(*GOOD[1], at=before)])) == (0, 1)
    assert _outbox() == []


def test_the_http_route_accepts_a_batch_under_the_current_grant(opened, make_user, client,
                                                                monkeypatch):
    from app.services import mobile_auth
    user = make_user("mvp-http")
    consent.grant(user.id, NOTICE_VERSION)
    row = _consent(user.id)

    def authenticate(raw):
        owner = db.session.get(User, user.id)
        return mobile_auth.MobilePrincipal(owner, SimpleNamespace(id=1),
                                           {"sub": owner.cognito_sub})
    monkeypatch.setattr(mobile_auth, "authenticate_access", authenticate)
    response = client.post("/api/v1/analytics/events", headers={"Authorization": "Bearer x"},
                           data=_body(row.grant_id, [_item(n, p) for n, p in GOOD[:3]]),
                           content_type="application/json")
    assert response.status_code == 202 and response.get_json() == {"accepted": 3, "dropped": 0}
    stale = client.post("/api/v1/analytics/events", headers={"Authorization": "Bearer x"},
                        data=_body(str(uuid.uuid4()), [_item(*GOOD[0])]),
                        content_type="application/json")
    assert stale.status_code == 409


# ── 3. reports ──────────────────────────────────────────────────────────────


def _seed(subject, day_offset, name, props, minute=0):
    at = (datetime.utcnow().replace(hour=9, minute=0, second=0, microsecond=0)
          - timedelta(days=day_offset) + timedelta(minutes=minute))
    db.session.add(ProductAnalyticsEvent(
        subject=subject, event_id=str(uuid.uuid4()), model="c", generation=1, name=name,
        variant=store.variant_of(props), source=catalog.EVENTS[name]["authority"],
        occurred_at=at, persisted_at=at))


@pytest.fixture
def seeded(reporter):
    a, b, c = (str(uuid.uuid4()) for _ in range(3))
    for subject in (a, b):           # cohort 10 days ago, a returns on d1 and d7
        _seed(subject, 10, "axis_v2_session_started", {"entry": "cold", "app_version": "1.0.0"})
        _seed(subject, 10, "axis_v2_screen_viewed", {"screen": "plan_create"}, 1)
        _seed(subject, 10, "axis_v2_flow_step", {"flow": "plan_create", "step": "opened"}, 2)
    _seed(a, 10, "axis_v2_flow_step", {"flow": "plan_create", "step": "preview_shown"}, 3)
    _seed(a, 10, "axis_v2_flow_step", {"flow": "plan_create", "step": "accepted"}, 4)
    _seed(a, 10, "axis_v2_training_plan_created", {"path": "ai_preview_accepted"}, 5)
    _seed(a, 10, "axis_v2_session_summary", {"duration": "1_5m", "screens": "1",
                                              "end": "background"}, 6)
    for offset in (9, 3):
        _seed(a, offset, "axis_v2_screen_viewed", {"screen": "coach"})
    _seed(b, 10, "axis_v2_feature_interaction", {"feature": "plan_generation",
                                                  "outcome": "timeout", "attempt": "first",
                                                  "latency": "gt30s"}, 3)
    _seed(b, 10, "axis_v2_app_error", {"screen": "plan_create", "feature": "plan_generation",
                                        "category": "timeout", "app_version": "1.0.0"}, 4)
    _seed(b, 10, "axis_v2_feature_interaction", {"feature": "plan_generation",
                                                  "outcome": "success", "attempt": "retry",
                                                  "latency": "10_30s"}, 5)
    _seed(c, 2, "axis_v2_app_error", {"screen": "settings", "feature": "none",
                                       "category": "exception", "app_version": "other"})
    db.session.commit()
    return a, b, c


def test_overview_reports_activity_sessions_and_reliability(seeded):
    result = reporting.report("overview", POLICY)
    cohort_day = (datetime.utcnow() - timedelta(days=10)).date().isoformat()
    assert result["activity"]["dau"][cohort_day] == 2
    assert result["activity"]["mau_rolling_30d"] is None          # 28-day window
    sessions = result["sessions"]
    assert sessions["started"][cohort_day] == 2
    assert sessions["unclosed"][cohort_day] == 1                   # counted, never inferred
    errors = {(e["screen"], e["feature"], e["category"]): e for e in result["reliability"]["errors"]}
    assert errors[("plan_create", "plan_generation", "timeout")]["affected_subjects"] == 1
    assert errors[("settings", "none", "exception")]["count"] == 1
    feature = result["reliability"]["features"]["plan_generation"]
    assert feature["failure_rate"] == {"numerator": 1, "denominator": 2}
    assert feature["retries"] == 1
    assert result["disclosure"] == queries.DISCLOSURE


def test_engagement_funnels_and_retention(seeded):
    engagement = reporting.report("adoption", POLICY)
    assert engagement["screens"]["plan_create"]["subjects"] == 2
    assert engagement["screen_ranking"]["most_used"][0] in ("plan_create", "coach")
    assert engagement["last_observed_screen"]["before_session_end"] == {"plan_create": 1}
    assert "never why" in engagement["last_observed_screen"]["note"]

    funnels = reporting.report("funnels", POLICY)
    plan = funnels["flows"]["plan_create"]
    assert [s["subjects"] for s in plan["steps"]] == [2, 1, 1]
    assert plan["committed_outcome"]["of_entered"] == {"numerator": 1, "denominator": 2}
    retry = funnels["feature_attempt_fail_retry"]["plan_generation"]
    assert retry["recovered_on_retry"] == {"numerator": 1, "denominator": 1}
    assert "opted in" in funnels["flows"]["onboarding"]["limitation"]

    retention = reporting.report("retention", POLICY)
    cohort_day = (datetime.utcnow() - timedelta(days=10)).date().isoformat()
    exact = retention["first_seen_exact"][cohort_day]
    rolling = retention["first_seen_rolling"][cohort_day]
    assert exact["cohort"] == 2
    assert exact["d1"] == {"numerator": 1, "denominator": 2}
    assert exact["d3"] == {"numerator": 0, "denominator": 2}
    assert rolling["d7"] == {"numerator": 1, "denominator": 2}
    assert exact["d14"] is None and exact["d30"] is None          # immature
    assert retention["return_interval_days"] == {"1": 1, "4_7": 1}


def test_reports_never_expose_subjects_or_raw_values(seeded):
    blob = json.dumps([reporting.report(view, POLICY)
                       for view in ("overview", "adoption", "funnels", "retention")])
    for subject in seeded:
        assert subject not in blob
    assert "user_id" not in blob and "@" not in blob


def test_reports_are_still_audited_per_view_without_a_new_action(seeded):
    from app.models import ProductAnalyticsAdminAccess
    for view in ("overview", "adoption", "funnels", "retention"):
        reporting.report(view, POLICY)
    actions = [row.action for row in ProductAnalyticsAdminAccess.query.order_by(
        ProductAnalyticsAdminAccess.id)]
    assert [a for a in actions if a not in ("session_start", "session_end")] == [
        "overview", "adoption", "funnels", "retention"]
    assert set(store.ACTIONS) == {"overview", "journeys_list", "journey_view", "funnels",
                                  "retention", "adoption", "session_start", "session_end"}
