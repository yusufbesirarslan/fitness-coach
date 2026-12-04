"""Support MVP: first-party in-app Help & feedback (#547 FD-S2/S3/S4/S6).

Synthetic owners and mocked delivery only: nothing here reaches a provider.
"""
import json
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.extensions import db, limiter
from app.models import SupportMessage
from app.services import mobile_auth, support_inbox

PATH = "/api/v1/support/messages"
KEY = "support:0123456789abcdef0123"
BODY = {"category": "issue", "message": "Coach kept failing after I sent a message.",
        "locale": "en"}
SECRET_TEXT = "my blood pressure is 150/95 and I take metformin"


@pytest.fixture
def enabled(app):
    app.config[support_inbox.FLAG] = True
    yield
    app.config[support_inbox.FLAG] = False


@pytest.fixture
def principal(monkeypatch):
    current = {}

    def authenticate(raw):
        user = current["user"]
        return mobile_auth.MobilePrincipal(user, SimpleNamespace(id=1), {"sub": user.cognito_sub})

    monkeypatch.setattr(mobile_auth, "authenticate_access", authenticate)

    def select(user, key=KEY):
        current["user"] = user
        headers = {"Authorization": "Bearer opaque-support-access"}
        if key is not None:
            headers["Idempotency-Key"] = key
        return headers
    return select


def _error(response, status, code, retryable=False):
    assert response.status_code == status, response.get_data(as_text=True)
    error = response.get_json()["error"]
    assert (error["code"], error["retryable"]) == (code, retryable)
    return error


def test_flag_off_is_404_before_auth(raw_client, app):
    assert not app.config.get(support_inbox.FLAG)
    assert raw_client.post(PATH, json=BODY).status_code == 404
    assert SupportMessage.query.count() == 0


def test_unauthenticated_is_401(raw_client, enabled):
    response = raw_client.post(PATH, json=BODY, headers={"Idempotency-Key": KEY})
    assert response.status_code == 401


def test_accepts_and_commits_one_owner_scoped_row(raw_client, make_user, principal, enabled):
    owner = make_user("support-owner")
    response = raw_client.post(PATH, json=BODY, headers=principal(owner))
    assert response.status_code == 202
    receipt = response.get_json()["support_message"]
    assert set(receipt) == {"reference", "accepted_at"}
    assert receipt["reference"].startswith("S-") and len(receipt["reference"]) == 10
    assert receipt["accepted_at"].endswith("Z")
    row = SupportMessage.query.one()
    assert (row.user_id, row.category, row.locale, row.status) == (owner.id, "issue", "en", "new")
    assert row.message == BODY["message"]
    assert row.diagnostics is None
    assert row.key_digest != KEY and len(row.key_digest) == 64   # raw key never stored


def test_same_key_same_body_replays_original_receipt(raw_client, make_user, principal, enabled):
    owner = make_user("support-replay")
    first = raw_client.post(PATH, json=BODY, headers=principal(owner)).get_json()
    second = raw_client.post(PATH, json=BODY, headers=principal(owner))
    assert second.status_code == 202
    assert second.get_json() == first
    assert SupportMessage.query.count() == 1


def test_same_key_different_body_is_a_conflict(raw_client, make_user, principal, enabled):
    owner = make_user("support-conflict")
    raw_client.post(PATH, json=BODY, headers=principal(owner))
    changed = dict(BODY, message="Something else entirely.")
    _error(raw_client.post(PATH, json=changed, headers=principal(owner)),
           409, "SUPPORT_IDEMPOTENCY_CONFLICT")
    assert SupportMessage.query.count() == 1


def test_keys_are_owner_scoped(raw_client, make_user, principal, enabled):
    first, second = make_user("support-a"), make_user("support-b")
    a = raw_client.post(PATH, json=BODY, headers=principal(first)).get_json()
    other = dict(BODY, message="A different person, same key.")
    b = raw_client.post(PATH, json=other, headers=principal(second))
    assert b.status_code == 202
    assert b.get_json()["support_message"]["reference"] != a["support_message"]["reference"]
    assert {row.user_id for row in SupportMessage.query.all()} == {first.id, second.id}


@pytest.mark.parametrize("key", [None, "", "short", "has space in it 12345", "x" * 65])
def test_missing_or_invalid_key_is_400(raw_client, make_user, principal, enabled, key):
    owner = make_user("support-key")
    _error(raw_client.post(PATH, json=BODY, headers=principal(owner, key=key)),
           400, "SUPPORT_INVALID_REQUEST")


@pytest.mark.parametrize("body", [
    None, [], {}, {"category": "issue", "message": "hi there"},
    dict(BODY, category="rating"), dict(BODY, locale="de"), dict(BODY, user_id=1),
    dict(BODY, email="a@b.c"), dict(BODY, message=""), dict(BODY, message="   \n\t "),
    dict(BODY, message="?!...  ---"), dict(BODY, message="x" * 2001), dict(BODY, message=5),
    dict(BODY, diagnostics={}), dict(BODY, diagnostics={"stack": "Traceback"}),
    dict(BODY, diagnostics={"error_code": "Has Spaces"}),
    dict(BODY, diagnostics={"feature": "nutrition_values"}),
    dict(BODY, diagnostics={"request_id": "not-hex"}), dict(BODY, diagnostics={"build": 101119}),
])
def test_invalid_bodies_are_400_and_never_echoed(raw_client, make_user, principal, enabled, body):
    owner = make_user("support-invalid")
    response = raw_client.post(PATH, json=body, headers=principal(owner))
    _error(response, 400, "SUPPORT_INVALID_REQUEST")
    assert "Traceback" not in response.get_data(as_text=True)
    assert SupportMessage.query.count() == 0


@pytest.mark.parametrize("message", ["ok", "Yo", "ğ", "7", "Tamam 👍"])
def test_short_meaningful_messages_are_accepted(raw_client, make_user, principal, enabled,
                                                message):
    # FD-S5: no arbitrary ten-character minimum.
    owner = make_user("support-short")
    response = raw_client.post(PATH, json=dict(BODY, message=message), headers=principal(owner))
    assert response.status_code == 202


def test_message_is_normalized_and_bounded_at_2000_characters(raw_client, make_user, principal,
                                                              enabled):
    owner = make_user("support-bound")
    text = "İ" * 1999 + "a"     # 2000 code points (multi-byte in UTF-8)
    response = raw_client.post(PATH, json=dict(BODY, message="  \r\n" + text + "\x00\x07 "),
                               headers=principal(owner))
    assert response.status_code == 202
    assert SupportMessage.query.one().message == text


def test_allowlisted_diagnostics_are_stored_exactly(raw_client, make_user, principal, enabled):
    owner = make_user("support-diag")
    diagnostics = {"app_version": "1.0.3", "build": "101119", "platform": "ios",
                   "feature": "coach", "error_code": "coach_unavailable",
                   "request_id": "0123456789abcdef"}
    response = raw_client.post(PATH, json=dict(BODY, diagnostics=diagnostics),
                               headers=principal(owner))
    assert response.status_code == 202
    assert SupportMessage.query.one().diagnostics == diagnostics


def test_complaint_and_help_categories(raw_client, make_user, principal, enabled):
    owner = make_user("support-cats")
    for index, category in enumerate(support_inbox.CATEGORIES):
        key = f"support:{index:032d}"
        response = raw_client.post(PATH, json=dict(BODY, category=category),
                                   headers=principal(owner, key=key))
        assert response.status_code == 202
    assert sorted(r.category for r in SupportMessage.query.all()) == sorted(
        ["suggestion", "issue", "complaint", "help"])


def test_no_health_consent_needed(raw_client, make_user, principal, enabled):
    owner = make_user("support-no-health", health_consent=False)
    assert raw_client.post(PATH, json=BODY, headers=principal(owner)).status_code == 202


def test_independent_of_product_analytics(raw_client, app, make_user, principal, enabled):
    assert not app.config.get("FITX_PRODUCT_ANALYTICS_ENABLED")
    owner = make_user("support-no-analytics")
    assert raw_client.post(PATH, json=BODY, headers=principal(owner)).status_code == 202
    from app.models import ProductAnalyticsOutbox
    assert ProductAnalyticsOutbox.query.count() == 0


def test_storage_failure_is_503_retryable_and_nothing_committed(raw_client, make_user, principal,
                                                                enabled, monkeypatch, caplog):
    owner = make_user("support-fail")

    def broken(*args, **kwargs):
        raise RuntimeError(SECRET_TEXT)
    monkeypatch.setattr(support_inbox, "submit", broken)
    caplog.set_level(logging.INFO)
    body = dict(BODY, message=SECRET_TEXT)
    _error(raw_client.post(PATH, json=body, headers=principal(owner)),
           503, "SUPPORT_TEMPORARILY_UNAVAILABLE", retryable=True)
    assert SupportMessage.query.count() == 0
    assert SECRET_TEXT not in caplog.text
    assert "event=failed" in caplog.text and "error_type=RuntimeError" in caplog.text


def test_logs_never_carry_message_email_key_or_diagnostics(raw_client, make_user, principal,
                                                           enabled, caplog):
    owner = make_user("support-logs")
    caplog.set_level(logging.DEBUG)
    body = dict(BODY, message=SECRET_TEXT,
                diagnostics={"error_code": "coach_unavailable", "request_id": "0123456789abcdef"})
    assert raw_client.post(PATH, json=body, headers=principal(owner)).status_code == 202
    text = caplog.text
    for forbidden in (SECRET_TEXT, "metformin", owner.email, KEY, "0123456789abcdef",
                      "coach_unavailable"):
        assert forbidden not in text
    assert "mobile_support event=accepted" in text


def test_rate_limited_after_three_in_ten_minutes(raw_client, make_user, principal, enabled):
    owner = make_user("support-limit")
    limiter.enabled = True
    limiter.reset()
    try:
        for index in range(3):
            key = f"support:limit{index:026d}"
            body = dict(BODY, message=f"Attempt {index}")
            assert raw_client.post(PATH, json=body,
                                   headers=principal(owner, key=key)).status_code == 202
        response = raw_client.post(PATH, json=dict(BODY, message="Fourth"),
                                   headers=principal(owner, key="support:limit" + "9" * 26))
        _error(response, 429, "SUPPORT_RATE_LIMITED", retryable=True)
        assert int(response.headers["Retry-After"]) > 0
    finally:
        limiter.reset()
        limiter.enabled = False
    assert SupportMessage.query.count() == 3


@pytest.fixture
def limiter_clock(monkeypatch):
    """The shipped limits on Flask-Limiter's in-memory storage, with its clock
    under test control (fixed windows expire on ``limits.storage.memory.time``)."""
    import limits.storage.memory as memory
    clock = SimpleNamespace(now=1_900_000_000.0)
    monkeypatch.setattr(memory, "time", SimpleNamespace(time=lambda: clock.now))
    limiter.enabled = True
    limiter.reset()
    try:
        yield clock
    finally:
        limiter.reset()
        limiter.enabled = False


def test_daily_limit_is_ten_and_idempotent_retries_never_count(raw_client, make_user, principal,
                                                               enabled, limiter_clock):
    from app.blueprints import mobile_support
    assert mobile_support.RATE_LIMITS == ("3 per 10 minutes", "10 per day")
    owner = make_user("support-daily")
    other = make_user("support-daily-other")

    def send(index, user=owner):
        key = f"support:daily{index:026d}"
        body = dict(BODY, message=f"Daily attempt {index}")
        return raw_client.post(PATH, json=body, headers=principal(user, key=key))

    receipts = {}
    for index in range(10):
        if index and index % 3 == 0:
            limiter_clock.now += 11 * 60            # a fresh ten-minute window
        response = send(index)
        assert response.status_code == 202, (index, response.get_json())
        receipts[index] = response.get_json()
        # An honest retry of a committed message (lost response, same key and
        # body) answers the ORIGINAL receipt and consumes nothing.
        retry = send(index)
        assert retry.status_code == 202 and retry.get_json() == receipts[index]
    assert SupportMessage.query.filter_by(user_id=owner.id).count() == 10

    limiter_clock.now += 11 * 60                    # ten-minute window open again
    eleventh = send(10)
    _error(eleventh, 429, "SUPPORT_RATE_LIMITED", retryable=True)
    assert int(eleventh.headers["Retry-After"]) > 10 * 60       # the day limit, not the burst one
    # At the daily cap a retry of every committed message still replays.
    for index, receipt in receipts.items():
        replay = send(index)
        assert replay.status_code == 202 and replay.get_json() == receipt
    # Same key, new body is still a conflict at the cap (never a 429 or a row).
    conflict = raw_client.post(PATH, json=dict(BODY, message="Changed"),
                               headers=principal(owner, key="support:daily" + "0" * 26))
    _error(conflict, 409, "SUPPORT_IDEMPOTENCY_CONFLICT")
    # The cap is per owner.
    assert send(0, user=other).status_code == 202

    limiter_clock.now += 24 * 60 * 60               # the next day
    assert send(11).status_code == 202
    assert SupportMessage.query.filter_by(user_id=owner.id).count() == 11


def test_operator_notice_is_content_free_and_optional(raw_client, make_user, principal, enabled,
                                                      monkeypatch):
    from app import config as app_config
    sent = []
    monkeypatch.setattr("app.services.email_service.send_text_email",
                        lambda to, subject, text, **kw: sent.append((to, subject, text)) or "id")
    owner = make_user("support-notify")
    raw_client.post(PATH, json=dict(BODY, message=SECRET_TEXT), headers=principal(owner))
    assert sent == []                       # off by default
    monkeypatch.setattr(app_config, "SUPPORT_NOTIFY_EMAIL", "ops@example.invalid")
    raw_client.post(PATH, json=dict(BODY, message=SECRET_TEXT + " again"),
                    headers=principal(owner, key="support:" + "1" * 24))
    raw_client.post(PATH, json=dict(BODY, message=SECRET_TEXT + " again"),
                    headers=principal(owner, key="support:" + "1" * 24))   # replay: no notice
    assert len(sent) == 1
    to, subject, text = sent[0]
    assert to == "ops@example.invalid"
    reference = SupportMessage.query.order_by(SupportMessage.id.desc()).first().reference
    for leaked in (SECRET_TEXT, owner.email, reference, "issue", str(owner.id)):
        assert leaked not in subject + text


def test_notice_failure_never_changes_the_answer(raw_client, make_user, principal, enabled,
                                                 monkeypatch):
    from app import config as app_config
    monkeypatch.setattr(app_config, "SUPPORT_NOTIFY_EMAIL", "ops@example.invalid")

    def boom(*args, **kwargs):
        raise RuntimeError("provider down")
    monkeypatch.setattr("app.services.email_service.send_text_email", boom)
    owner = make_user("support-notify-fail")
    assert raw_client.post(PATH, json=BODY, headers=principal(owner)).status_code == 202


def _submit(owner, letter, now, message=None):
    fields = support_inbox.parse(BODY if message is None else dict(BODY, message=message))
    return support_inbox.submit(owner.id, "support:" + letter * 24, fields, now=now)


def _row(receipt):
    return SupportMessage.query.filter_by(reference=receipt.reference).one()


# ── Retention: exact 12-calendar-month deadline (Support founder receipt 10) ──

@pytest.mark.parametrize("anchor, expected", [
    (datetime(2027, 3, 15, 10, 30), datetime(2028, 3, 15, 10, 30)),
    (datetime(2028, 2, 29, 23, 59), datetime(2029, 2, 28, 23, 59)),   # leap day clamps
    (datetime(2027, 2, 28, 8, 0), datetime(2028, 2, 28, 8, 0)),       # not to 29 Feb
    (datetime(2027, 1, 31, 0, 0), datetime(2028, 1, 31, 0, 0)),
    (datetime(2027, 12, 31, 23, 59, 59), datetime(2028, 12, 31, 23, 59, 59)),
    (datetime(2027, 7, 1, 0, 0), datetime(2028, 7, 1, 0, 0)),
])
def test_the_deadline_is_twelve_calendar_months_after_the_anchor(anchor, expected):
    assert support_inbox.deadline(anchor) == expected


def test_receipt_sets_the_deadline_and_purge_erases_ahead_of_it(app, make_user):
    owner = make_user("support-deadline")
    received = datetime(2027, 3, 15, 10, 30)
    receipt = _submit(owner, "a", received)
    row = _row(receipt)
    assert (row.last_substantive_at, row.retain_until) == (received, datetime(2028, 3, 15, 10, 30))
    margin = support_inbox.DEADLINE_MARGIN
    assert margin == timedelta(days=7)
    # One second before the margin opens: kept. At it: erased, a week early.
    assert support_inbox.purge_expired(now=row.retain_until - margin - timedelta(seconds=1)) == 0
    assert support_inbox.purge_expired(now=row.retain_until - margin) == 1
    assert SupportMessage.query.count() == 0


def test_a_missed_run_is_recovered_by_the_next_one_before_any_deadline(app, make_user):
    owner = make_user("support-catch-up")
    base = datetime(2027, 1, 10, 12, 0)
    receipts = [_submit(owner, letter, base + timedelta(days=offset), message=f"m {offset}")
                for letter, offset in (("a", 0), ("b", 2), ("c", 5), ("d", 40))]
    deadlines = {r.reference: _row(r).retain_until for r in receipts}
    # The daily pass last ran (or succeeded) when the first margin opened, then
    # missed six days in a row; the seventh run catches up on everything due.
    first = deadlines[receipts[0].reference] - support_inbox.DEADLINE_MARGIN
    assert support_inbox.purge_expired(now=first - timedelta(days=1)) == 0
    recovery = first + timedelta(days=6)
    assert all(recovery < until for until in deadlines.values())     # still before each deadline
    assert support_inbox.purge_expired(now=recovery) == 3
    assert {r.reference for r in SupportMessage.query} == {receipts[3].reference}
    assert support_inbox.purge_expired(now=recovery) == 0             # retry is idempotent


def test_administrative_steps_never_move_the_deadline(app, make_user):
    owner = make_user("support-clock")
    receipt = _submit(owner, "e", datetime(2027, 3, 1, 9, 0))
    before = (_row(receipt).last_substantive_at, _row(receipt).retain_until)
    support_inbox.open_message(receipt.reference)                     # marks read
    assert support_inbox.close(receipt.reference)
    hold_id = support_inbox.place_hold(
        receipt.reference, matter="M-1", legal_basis="claim defence", reviewer="legal owner",
        release_trigger="claim closed", fields=["message"])
    assert support_inbox.release_hold(hold_id) == receipt.reference
    support_inbox.purge_expired(now=datetime(2027, 6, 1))             # automated work
    row = _row(receipt)
    assert row.status == "closed"
    assert (row.last_substantive_at, row.retain_until) == before


def test_a_recorded_communication_re_anchors_forward_only(app, make_user):
    owner = make_user("support-communicated")
    received = datetime(2027, 3, 1, 9, 0)
    receipt = _submit(owner, "f", received)
    sent = datetime(2027, 4, 30, 16, 45)
    assert support_inbox.record_communication(receipt.reference, at=sent,
                                              now=datetime(2027, 5, 1)) == datetime(2028, 4, 30, 16, 45)
    with pytest.raises(support_inbox.InvalidCommunication):          # never backwards
        support_inbox.record_communication(receipt.reference, at=received, now=datetime(2027, 5, 1))
    with pytest.raises(support_inbox.InvalidCommunication):          # never in the future
        support_inbox.record_communication(receipt.reference, at=datetime(2027, 6, 1),
                                           now=datetime(2027, 5, 1))
    assert _row(receipt).retain_until == datetime(2028, 4, 30, 16, 45)
    assert support_inbox.record_communication("S-00000000") is None


# ── Traffic-independent trigger of the existing daily maintenance path ──

def test_daily_maintenance_runs_the_support_purge(app, monkeypatch):
    from app.jobs import tasks
    calls = []
    monkeypatch.setattr(support_inbox, "purge_expired", lambda now=None: calls.append(now) or 0)
    monkeypatch.setattr(tasks, "_in_app_context", lambda body: body())
    results = tasks.run_daily_maintenance("2027-06-01T03:00:00")
    assert results["support_retention"] == 0
    assert calls == [datetime(2027, 6, 1, 3, 0)]


def test_the_worker_offers_daily_maintenance_hourly_without_any_request(monkeypatch):
    import worker
    from app import jobs
    from app.jobs import tasks
    offered = []

    class Queue:
        def enqueue_call(self, func, **kwargs):
            offered.append((func, kwargs))
    monkeypatch.setattr(jobs, "get_queue", lambda: Queue())
    interval = worker.DAILY_MAINTENANCE_INTERVAL_SECONDS
    assert interval == 3600
    last = worker._daily_maintenance_tick(-float(interval), 0.0)
    assert last == 0.0 and offered[0][0] is tasks.run_scheduled_daily_maintenance
    assert worker._daily_maintenance_tick(last, 1800.0) == last        # inside the hour
    assert worker._daily_maintenance_tick(last, 3600.0) == 3600.0
    assert len(offered) == 2 and offered[0][1]["ttl"] == interval
    monkeypatch.setattr(jobs, "get_queue", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    assert worker._daily_maintenance_tick(-float(interval), 9.0) == 9.0   # logged, never raised
    # Wired into the long-lived heartbeat loop, next to the other ticks.
    import inspect
    loop = inspect.getsource(worker._start_heartbeat)
    assert "last_maintenance = _daily_maintenance_tick(last_maintenance, time.monotonic())" in loop


def test_the_offer_claims_the_shared_daily_lock_and_runs_the_same_pass(app, make_user,
                                                                       monkeypatch):
    """Idle system (no request ever ran): the worker's offer alone erases a
    message due within the margin, once per day across both triggers."""
    from app import hooks
    from app.jobs import tasks
    owner = make_user("support-idle")
    receipt = _submit(owner, "g", datetime(2020, 1, 1))              # long past due
    claims = iter([True, False])
    monkeypatch.setattr(hooks, "_purge_throttle_passed", lambda now: next(claims))
    ran = []
    real = tasks.run_daily_maintenance
    monkeypatch.setattr(tasks, "run_daily_maintenance",
                        lambda now_iso: ran.append(now_iso) or real(now_iso))
    results = tasks.run_scheduled_daily_maintenance()
    assert results["support_retention"] == 1 and len(ran) == 1
    assert SupportMessage.query.filter_by(reference=receipt.reference).count() == 0
    assert tasks.run_scheduled_daily_maintenance() is None and len(ran) == 1   # lock taken


def test_a_failed_support_pass_is_retried_by_the_next_daily_run(app, make_user, monkeypatch):
    from app.jobs import tasks
    owner = make_user("support-retry")
    _submit(owner, "h", datetime(2020, 1, 1))
    real = support_inbox.purge_expired
    monkeypatch.setattr(support_inbox, "purge_expired",
                        lambda now=None: (_ for _ in ()).throw(RuntimeError("db blip")))
    assert tasks.run_daily_maintenance("2027-06-01T03:00:00")["support_retention"] == "error"
    assert SupportMessage.query.count() == 1
    monkeypatch.setattr(support_inbox, "purge_expired", real)
    assert tasks.run_daily_maintenance("2027-06-02T03:00:00")["support_retention"] == 1


# ── Earlier erasure (request and account deletion) ──

def test_founder_views(app, make_user):
    owner = make_user("support-founder")
    receipt = support_inbox.submit(owner.id, "support:" + "e" * 24,
                                   support_inbox.parse(dict(BODY, message=SECRET_TEXT)))
    listing = support_inbox.summaries("new")
    assert len(listing) == 1 and SECRET_TEXT not in str(listing) and owner.email not in str(listing)
    shown = support_inbox.open_message(receipt.reference)
    assert shown["message"] == SECRET_TEXT and shown["reply_to"] == owner.email
    assert shown["retain_until"] == _row(receipt).retain_until.isoformat(timespec="seconds")
    assert SupportMessage.query.one().status == "read"
    assert support_inbox.open_message("S-NOPE0000") is None
    assert support_inbox.open_message("'; DROP TABLE x;--") is None


def test_request_erasure_leaves_a_minimal_locator_until_the_mailbox_sweep(app, make_user, caplog):
    from app.models import SupportErasureLocator
    owner = make_user("support-erase")
    other = make_user("support-erase-other")
    first = _submit(owner, "a", datetime(2027, 1, 1), message=SECRET_TEXT)
    second = _submit(owner, "b", datetime(2027, 1, 2))
    kept = _submit(other, "a", datetime(2027, 1, 1))
    assert support_inbox.erase(first.reference) == {"erased": [first.reference],
                                                    "held_evidence": 0, "erasure_logged": False}
    result = support_inbox.erase_owner(owner.id)
    assert result == {"erased": [second.reference], "held_evidence": 0, "erasure_logged": False}
    assert {r.reference for r in SupportMessage.query} == {kept.reference}
    locators = support_inbox.locators()
    assert [row["references"] for row in locators] == [[first.reference], [second.reference]]
    assert all(row["reason"] == "request" and row["has_email_digest"] for row in locators)
    stored = str([(row.email_digest, row.reference_list) for row in SupportErasureLocator.query])
    assert owner.email not in stored and SECRET_TEXT not in stored
    # The sweep finds the account's mailbox copies by address, case-insensitively
    # (fallback emails have no Support row), and by reference.
    found = support_inbox.locate([owner.email.upper(), "stranger@example.com"])
    assert [row["locator_id"] for row in found] == [row["locator_id"] for row in locators]
    for row in locators:
        assert support_inbox.complete_locator(row["locator_id"])
    assert support_inbox.locators() == [] and not support_inbox.complete_locator(10 ** 6)
    assert SECRET_TEXT not in caplog.text and owner.email not in caplog.text
    assert support_inbox.erase("S-00000000") is None and support_inbox.erase_owner(10 ** 6) is None


def test_request_erasures_are_recorded_by_the_worker_whose_log_reaches_cloudwatch(
        app, make_user, monkeypatch, caplog):
    """A ``docker compose exec`` CLI's own output never reaches CloudWatch, so
    the erasure record is handed to the worker queue and written there."""
    from app import jobs
    from app.jobs import tasks
    owner = make_user("support-erasure-record")
    first = _submit(owner, "a", datetime(2027, 1, 1), message=SECRET_TEXT)
    second = _submit(owner, "b", datetime(2027, 1, 2))
    queued = []

    class Queue:
        def enqueue_call(self, func, args=(), **kwargs):
            queued.append((func, args))
    monkeypatch.setattr(jobs, "get_queue", lambda: Queue())
    assert support_inbox.erase(first.reference)["erasure_logged"] is True
    assert support_inbox.erase_owner(owner.id)["erasure_logged"] is True
    assert queued == [(tasks.log_support_erasures, ([first.reference], None)),
                      (tasks.log_support_erasures, ([second.reference], owner.id))]
    with caplog.at_level(logging.INFO):
        for func, args in queued:
            func(*args)                                               # the worker side
    for reference in (first.reference, second.reference):
        assert f"support_inbox event=erased reference={reference}" in caplog.text
    assert f"support_inbox event=erased_account user_id={owner.id}" in caplog.text
    assert SECRET_TEXT not in caplog.text and owner.email not in caplog.text
    monkeypatch.setattr(jobs, "get_queue", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    late = _submit(owner, "c", datetime(2027, 1, 3))
    assert support_inbox.erase(late.reference)["erasure_logged"] is False


def test_a_request_erasure_without_support_rows_still_leaves_a_locator(app, make_user):
    """An unconfirmed in-app send followed by the email fallback: no row, but
    the mailbox may hold the fallback mail."""
    owner = make_user("support-fallback")
    assert support_inbox.erase_owner(owner.id) == {"erased": [], "held_evidence": 0,
                                                   "erasure_logged": False}
    assert [row["references"] for row in support_inbox.locate([owner.email])] == [[]]
    # An account with neither rows nor an address leaves nothing to sweep.
    owner.email = ""
    db.session.commit()
    before = len(support_inbox.locators())
    assert support_inbox.erase_owner(owner.id)["erased"] == []
    assert len(support_inbox.locators()) == before


def test_account_purge_removes_support_rows_and_leaves_a_locator(app, make_user):
    from app.cli import _USER_CHILD_MODELS, _purge_user
    owner = make_user("support-purge")
    plain = make_user("support-purge-none")
    receipt = _submit(owner, "f", datetime(2027, 1, 1))
    assert SupportMessage in _USER_CHILD_MODELS
    email = owner.email
    _purge_user(owner)
    _purge_user(plain)
    db.session.commit()
    assert SupportMessage.query.count() == 0
    found = support_inbox.locate([email])
    assert [(row["reason"], row["references"]) for row in found] == [("account", [receipt.reference])]
    assert len(support_inbox.locators()) == 2          # also for an account with no rows


def test_reapply_erasures_after_a_restore_recreates_the_lost_locators(app, make_user):
    owner = make_user("support-restore")
    other = make_user("support-restore-other")
    restored = _submit(owner, "r", datetime(2027, 1, 1))
    also = _submit(other, "r", datetime(2027, 1, 1))
    live = _submit(owner, "s", datetime(2027, 1, 2))
    lines = [restored.reference, also.reference, "  ", "not-a-reference", "S-00000000"]
    assert support_inbox.locators() == []                 # lost with the restore
    assert support_inbox.reapply_erasures(lines) == 2
    assert {r.reference for r in SupportMessage.query} == {live.reference}
    assert [row["references"] for row in support_inbox.locate([owner.email])] == [
        [restored.reference]]
    assert [row["references"] for row in support_inbox.locate([other.email])] == [[also.reference]]
    assert support_inbox.reapply_erasures([]) == 0


# ── Proportionate legal hold: restricted evidence that survives erasure ──

def _hold(reference, fields=("message", "created_at"), matter="M-7"):
    return support_inbox.place_hold(reference, matter=matter, legal_basis="defence of claim M-7",
                                    reviewer="legal owner", release_trigger="claim M-7 closed",
                                    fields=fields)


def test_a_hold_keeps_only_scoped_evidence_and_never_blocks_account_erasure(app, make_user):
    from app.cli import _purge_user
    from app.models import SupportLegalHold, User
    from app.services import account_deletion, health_erasure
    owner = make_user("support-held-account")
    receipt = _submit(owner, "k", datetime(2027, 2, 1), message=SECRET_TEXT)
    other = _submit(owner, "l", datetime(2027, 2, 2))
    deadline = _row(receipt).retain_until
    hold_id = _hold(receipt.reference)
    held = db.session.get(SupportLegalHold, hold_id)
    assert set(held.evidence) == {"reference", "message", "created_at"}   # nothing unscoped
    assert (held.legal_basis, held.reviewer, held.release_trigger) == (
        "defence of claim M-7", "legal owner", "claim M-7 closed")
    assert held.source_retain_until == deadline
    # Not an account hold: unrelated erasure goes ahead.
    assert not health_erasure.active_hold(owner.id)
    account_deletion._refuse_if_held(owner.id)
    _purge_user(db.session.get(User, owner.id))
    db.session.commit()
    assert db.session.get(User, owner.id) is None
    assert SupportMessage.query.count() == 0                         # ordinary rows erased
    shown = support_inbox.hold_evidence(hold_id)                       # restricted copy survives
    assert shown["evidence"]["message"] == SECRET_TEXT and shown["reference"] == receipt.reference
    assert other.reference not in str(support_inbox.holds())
    # Release removes the evidence at once.
    assert support_inbox.release_hold(hold_id) == receipt.reference
    assert SupportLegalHold.query.count() == 0 and support_inbox.hold_evidence(hold_id) is None
    assert support_inbox.release_hold(hold_id) is None


def test_a_health_hold_still_refuses_account_deletion(app, make_user):
    from app.cli import _purge_user
    from app.health_consent_models import HealthLegalHold
    from app.services import health_erasure
    owner = make_user("support-health-hold")
    _submit(owner, "m", datetime(2027, 2, 1))
    db.session.add(HealthLegalHold(owner_id=owner.id, categories=["meal_log"], matter_ref="H-1",
                                   created_at=datetime(2027, 2, 2),
                                   review_at=datetime(2027, 8, 1)))
    db.session.commit()
    with pytest.raises(health_erasure.LegalHoldActive):
        _purge_user(owner)
    db.session.rollback()
    assert SupportMessage.query.count() == 1 and support_inbox.locators() == []


def test_held_evidence_survives_retention_and_request_erasure_with_the_deadline_intact(
        app, make_user):
    owner = make_user("support-held-retention")
    receipt = _submit(owner, "n", datetime(2026, 12, 20))
    deadline = _row(receipt).retain_until
    hold_id = _hold(receipt.reference, fields=["category", "reply_to"])
    assert _row(receipt).retain_until == deadline
    shown = support_inbox.hold_evidence(hold_id)
    assert shown["evidence"] == {"reference": receipt.reference, "category": "issue",
                                 "reply_to": owner.email}
    # The message still expires on its ORIGINAL schedule; the copy stays.
    assert support_inbox.purge_expired(now=deadline - support_inbox.DEADLINE_MARGIN) == 1
    assert support_inbox.hold_evidence(hold_id) is not None
    later = _submit(owner, "o", datetime(2027, 3, 1))
    second = _hold(later.reference)
    assert support_inbox.erase(later.reference)["held_evidence"] == 1
    assert support_inbox.hold_evidence(second)["evidence"]["reference"] == later.reference


@pytest.mark.parametrize("change", [
    {"matter": " "}, {"legal_basis": ""}, {"reviewer": None}, {"release_trigger": "x" * 201},
    {"fields": []}, {"fields": ["message", "password"]},
])
def test_a_hold_needs_basis_scope_reviewer_and_release_trigger(app, make_user, change):
    owner = make_user("support-hold-invalid")
    receipt = _submit(owner, "p", datetime(2027, 1, 1))
    arguments = dict(matter="M-1", legal_basis="claim", reviewer="legal owner",
                     release_trigger="closed", fields=["message"])
    arguments.update(change)
    with pytest.raises(support_inbox.InvalidHold):
        support_inbox.place_hold(receipt.reference, **arguments)
    assert support_inbox.holds() == []


def test_one_hold_per_message_and_matter(app, make_user):
    owner = make_user("support-hold-duplicate")
    receipt = _submit(owner, "q", datetime(2027, 1, 1))
    assert _hold(receipt.reference)
    with pytest.raises(support_inbox.DuplicateHold):
        _hold(receipt.reference)
    assert _hold(receipt.reference, matter="M-8")
    assert len(support_inbox.holds()) == 2
    assert _hold("S-00000000") is None


def test_hold_and_erasure_take_the_owner_exclusive_authority(app, make_user, monkeypatch):
    from contextlib import contextmanager
    from app.services import health_consent
    owner = make_user("support-hold-lock")
    receipt = _submit(owner, "m", datetime(2027, 1, 1))
    taken = []
    real = health_consent._authority

    @contextmanager
    def recording(owner_id, *, exclusive=False):
        taken.append((owner_id, exclusive))
        with real(owner_id, exclusive=exclusive) as connection:
            yield connection
    monkeypatch.setattr(health_consent, "_authority", recording)
    assert _hold(receipt.reference)
    assert support_inbox.erase(receipt.reference)
    assert support_inbox.erase_owner(owner.id)
    assert taken == [(owner.id, True)] * 3


def test_an_erasure_that_wins_the_lock_leaves_nothing_for_a_late_hold(app, make_user,
                                                                      monkeypatch):
    """Concurrent hold vs erasure, the erasure first: the hold re-reads under
    the lock, finds no message and copies nothing (never a half hold)."""
    from contextlib import contextmanager
    from app.services import health_consent
    owner = make_user("support-hold-race")
    receipt = _submit(owner, "t", datetime(2027, 1, 1))
    real = health_consent._authority

    @contextmanager
    def erasure_first(owner_id, *, exclusive=False):
        monkeypatch.setattr(health_consent, "_authority", real)
        support_inbox.erase(receipt.reference)                       # wins the lock
        with real(owner_id, exclusive=exclusive) as connection:
            yield connection
    monkeypatch.setattr(health_consent, "_authority", erasure_first)
    assert _hold(receipt.reference) is None
    assert support_inbox.holds() == [] and SupportMessage.query.count() == 0


# ── CLI ──

def test_cli_access_logs_are_content_free(app, make_user, caplog):
    owner = make_user("support-cli-log")
    receipt = support_inbox.submit(owner.id, "support:" + "n" * 24,
                                   support_inbox.parse(dict(BODY, message=SECRET_TEXT)))
    runner = app.test_cli_runner()
    with caplog.at_level(logging.DEBUG):
        for args in (["list"], ["show", receipt.reference], ["close", receipt.reference],
                     ["communicated", receipt.reference], ["status"], ["locators"],
                     ["holds"], ["purge"]):
            result = runner.invoke(args=["support-inbox", *args])
            assert result.exit_code == 0, (args, result.output)
        held = runner.invoke(args=["support-inbox", "hold", receipt.reference, "--matter", "M-1",
                                   "--legal-basis", "claim", "--reviewer", "legal owner",
                                   "--release-trigger", "closed", "--field", "message"])
        hold_id = str(json.loads(held.output)["hold_id"])
        for args in (["hold-show", hold_id], ["release", hold_id],
                     ["delete", receipt.reference, "--yes"]):
            result = runner.invoke(args=["support-inbox", *args])
            assert result.exit_code == 0, (args, result.output)
        located = runner.invoke(args=["support-inbox", "locate"], input=owner.email + "\n")
        assert located.exit_code == 0
    assert "support_inbox event=show reference=" + receipt.reference in caplog.text
    for forbidden in (SECRET_TEXT, "metformin", owner.email):
        assert forbidden not in caplog.text


def test_cli_support_inbox(app, make_user):
    owner = make_user("support-cli")
    receipt = support_inbox.submit(owner.id, "support:" + "g" * 24,
                                   support_inbox.parse(dict(BODY, message=SECRET_TEXT)))
    runner = app.test_cli_runner()

    def run(*args):
        return runner.invoke(args=["support-inbox", *args])
    listed = run("list")
    assert listed.exit_code == 0 and receipt.reference in listed.output
    assert SECRET_TEXT not in listed.output and "retain_until" in listed.output
    shown = run("show", receipt.reference)
    assert shown.exit_code == 0 and SECRET_TEXT in shown.output
    assert run("communicated", receipt.reference, "--at", "2000-01-01T00:00:00Z").exit_code != 0
    assert run("communicated", "S-00000000").exit_code != 0
    hold_args = ["hold", receipt.reference, "--matter", "M-1", "--legal-basis", "claim",
                 "--reviewer", "legal owner", "--release-trigger", "closed"]
    assert run(*hold_args).exit_code != 0                             # a scope is required
    assert run(*hold_args, "--field", "password").exit_code != 0
    held = run(*hold_args, "--field", "message")
    assert held.exit_code == 0
    hold_id = json.loads(held.output)["hold_id"]
    assert run(*hold_args, "--field", "message").exit_code != 0       # duplicate matter
    holds = run("holds")
    assert receipt.reference in holds.output and SECRET_TEXT not in holds.output
    assert SECRET_TEXT in run("hold-show", str(hold_id)).output
    assert run("close", receipt.reference).exit_code == 0             # a hold blocks nothing
    assert run("delete", receipt.reference).exit_code != 0            # needs --yes
    erased = run("delete", receipt.reference, "--yes")
    assert erased.exit_code == 0
    assert json.loads(erased.output.splitlines()[0])["held_evidence"] == 1
    assert run("show", receipt.reference).exit_code != 0
    status = json.loads(run("status").output)
    assert (status["messages"], status["open_locators"], status["held_evidence"]) == (0, 1, 1)
    assert run("release", str(hold_id)).exit_code == 0
    assert run("release", str(hold_id)).exit_code != 0
    locator = json.loads(run("locators").output)
    assert locator["references"] == [receipt.reference]
    assert run("locator-done", str(locator["locator_id"])).exit_code != 0     # needs --yes
    assert run("locator-done", str(locator["locator_id"]), "--yes").exit_code == 0
    assert run("erase-account", "--user-id", str(owner.id)).exit_code != 0     # needs --yes
    assert run("erase-account", "--user-id", str(owner.id), "--yes").exit_code == 0
    other = support_inbox.submit(owner.id, "support:" + "z" * 24, support_inbox.parse(BODY))
    reapplied = runner.invoke(args=["support-inbox", "reapply-erasures"],
                              input=other.reference + "\n")
    assert json.loads(reapplied.output) == {"reapplied": 1}
    located = runner.invoke(args=["support-inbox", "locate"], input=owner.email.upper() + "\n\n")
    assert located.exit_code == 0 and other.reference in located.output
    assert "rights-handling register" in run("erase-account", "--user-id", str(owner.id),
                                              "--yes").output


def test_status_reports_missed_deadlines_without_content(app, make_user):
    owner = make_user("support-status")
    receipt = _submit(owner, "u", datetime(2026, 1, 1), message=SECRET_TEXT)
    now = _row(receipt).retain_until + timedelta(days=1)
    _hold(receipt.reference)
    status = support_inbox.status(now=now)
    assert status["past_deadline"] == 1 and status["due_within_margin"] == 1
    assert status["held_evidence"] == 1 and status["oldest_hold_days"] >= 0
    assert SECRET_TEXT not in json.dumps(status) and owner.email not in json.dumps(status)
