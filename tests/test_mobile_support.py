"""Support MVP: first-party in-app Help & feedback (#547 FD-S2/S3/S4/S6).

Synthetic owners and mocked delivery only: nothing here reaches a provider.
"""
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


def test_retention_purge_and_legal_hold_keep(app, make_user):
    owner = make_user("support-retention")
    now = datetime(2027, 6, 1)
    fields = support_inbox.parse(BODY)
    old = support_inbox.submit(owner.id, "support:" + "a" * 24, fields,
                               now=now - timedelta(days=366))
    held = support_inbox.submit(owner.id, "support:" + "b" * 24, dict(fields, message="held one"),
                                now=now - timedelta(days=400))
    fresh = support_inbox.submit(owner.id, "support:" + "c" * 24, dict(fields, message="fresh"),
                                 now=now - timedelta(days=364))
    assert support_inbox.purge_expired(now=now, keep=[held.reference]) == 1
    remaining = {row.reference for row in SupportMessage.query.all()}
    assert remaining == {held.reference, fresh.reference}
    assert old.reference not in remaining


def test_legal_hold_survives_daily_retention_close_and_delete(app, make_user):
    owner = make_user("support-hold")
    now = datetime(2027, 6, 1)
    receipt = support_inbox.submit(owner.id, "support:" + "h" * 24, support_inbox.parse(BODY),
                                   now=now - timedelta(days=900))
    assert support_inbox.hold(receipt.reference)
    assert support_inbox.purge_expired(now=now) == 0        # the daily pass, no keep list
    with pytest.raises(support_inbox.MessageHeld):
        support_inbox.close(receipt.reference, now=now)
    with pytest.raises(support_inbox.MessageHeld):
        support_inbox.delete(receipt.reference)
    assert SupportMessage.query.one().status == "held"
    assert support_inbox.release(receipt.reference, now=now)
    row = SupportMessage.query.one()
    assert (row.status, row.last_activity_at) == ("closed", now)
    assert support_inbox.purge_expired(now=now + timedelta(days=366)) == 1
    assert not support_inbox.release("S-00000000")


def test_close_restarts_retention_from_the_final_interaction(app, make_user):
    owner = make_user("support-close")
    now = datetime(2027, 6, 1)
    receipt = support_inbox.submit(owner.id, "support:" + "d" * 24, support_inbox.parse(BODY),
                                   now=now - timedelta(days=500))
    assert support_inbox.close(receipt.reference, now=now - timedelta(days=10))
    assert support_inbox.purge_expired(now=now) == 0
    assert SupportMessage.query.one().status == "closed"


def test_founder_views(app, make_user):
    owner = make_user("support-founder")
    receipt = support_inbox.submit(owner.id, "support:" + "e" * 24,
                                   support_inbox.parse(dict(BODY, message=SECRET_TEXT)))
    listing = support_inbox.summaries("new")
    assert len(listing) == 1 and SECRET_TEXT not in str(listing) and owner.email not in str(listing)
    shown = support_inbox.open_message(receipt.reference)
    assert shown["message"] == SECRET_TEXT and shown["reply_to"] == owner.email
    assert SupportMessage.query.one().status == "read"
    assert support_inbox.open_message("S-NOPE0000") is None
    assert support_inbox.open_message("'; DROP TABLE x;--") is None
    assert support_inbox.delete(receipt.reference)
    assert SupportMessage.query.count() == 0


def test_account_purge_removes_support_messages(app, make_user):
    from app.cli import _USER_CHILD_MODELS, _purge_user
    owner = make_user("support-purge")
    support_inbox.submit(owner.id, "support:" + "f" * 24, support_inbox.parse(BODY))
    assert SupportMessage in _USER_CHILD_MODELS
    _purge_user(owner)
    db.session.commit()
    assert SupportMessage.query.count() == 0


def test_a_held_support_message_refuses_account_deletion_until_released(app, make_user):
    from app.cli import _purge_user
    from app.models import User
    from app.services import account_deletion, health_erasure
    owner = make_user("support-held-account")
    other = make_user("support-free-account")
    receipt = support_inbox.submit(owner.id, "support:" + "k" * 24, support_inbox.parse(BODY))
    support_inbox.submit(other.id, "support:" + "k" * 24, support_inbox.parse(BODY))
    assert not health_erasure.active_hold(owner.id)
    assert support_inbox.hold(receipt.reference)

    # The one account-level hold check: self-service deletion refuses before
    # the provider call, and the canonical purge refuses before any delete, so
    # neither the purge nor the owner FK CASCADE can remove the held message.
    assert health_erasure.active_hold(owner.id) and not health_erasure.active_hold(other.id)
    with pytest.raises(account_deletion.DeletionUnavailable):
        account_deletion._refuse_if_held(owner.id)
    with pytest.raises(health_erasure.LegalHoldActive):
        _purge_user(db.session.get(User, owner.id))
    db.session.rollback()
    assert db.session.get(User, owner.id) is not None
    assert SupportMessage.query.filter_by(user_id=owner.id).one().status == "held"

    assert support_inbox.release(receipt.reference)
    assert not health_erasure.active_hold(owner.id)
    _purge_user(db.session.get(User, owner.id))
    db.session.commit()
    assert SupportMessage.query.filter_by(user_id=owner.id).count() == 0
    assert SupportMessage.query.filter_by(user_id=other.id).count() == 1


def test_a_hold_is_placed_under_the_owner_exclusive_authority(app, make_user, monkeypatch):
    from contextlib import contextmanager
    from app.services import health_consent
    owner = make_user("support-hold-lock")
    receipt = support_inbox.submit(owner.id, "support:" + "m" * 24, support_inbox.parse(BODY))
    taken = []
    real = health_consent._authority

    @contextmanager
    def recording(owner_id, *, exclusive=False):
        taken.append((owner_id, exclusive))
        with real(owner_id, exclusive=exclusive) as connection:
            yield connection
    monkeypatch.setattr(health_consent, "_authority", recording)
    assert support_inbox.hold(receipt.reference)
    assert taken == [(owner.id, True)]


def test_cli_access_logs_are_content_free(app, make_user, caplog):
    owner = make_user("support-cli-log")
    receipt = support_inbox.submit(owner.id, "support:" + "n" * 24,
                                   support_inbox.parse(dict(BODY, message=SECRET_TEXT)))
    runner = app.test_cli_runner()
    with caplog.at_level(logging.DEBUG):
        for args in (["list"], ["show", receipt.reference], ["close", receipt.reference],
                     ["purge"]):
            assert runner.invoke(args=["support-inbox", *args]).exit_code == 0
    assert "support_inbox event=show reference=" + receipt.reference in caplog.text
    for forbidden in (SECRET_TEXT, "metformin", owner.email):
        assert forbidden not in caplog.text


def test_daily_maintenance_runs_the_support_purge(app, monkeypatch):
    from app.jobs import tasks
    calls = []
    monkeypatch.setattr(support_inbox, "purge_expired", lambda now=None, keep=(): calls.append(now) or 0)
    monkeypatch.setattr(tasks, "_in_app_context", lambda body: body())
    results = tasks.run_daily_maintenance("2027-06-01T03:00:00")
    assert results["support_retention"] == 0
    assert calls == [datetime(2027, 6, 1, 3, 0)]


def test_cli_support_inbox(app, make_user):
    owner = make_user("support-cli")
    receipt = support_inbox.submit(owner.id, "support:" + "g" * 24,
                                   support_inbox.parse(dict(BODY, message=SECRET_TEXT)))
    runner = app.test_cli_runner()
    listed = runner.invoke(args=["support-inbox", "list"])
    assert listed.exit_code == 0 and receipt.reference in listed.output
    assert SECRET_TEXT not in listed.output
    shown = runner.invoke(args=["support-inbox", "show", receipt.reference])
    assert shown.exit_code == 0 and SECRET_TEXT in shown.output
    assert runner.invoke(args=["support-inbox", "hold", receipt.reference]).exit_code != 0
    assert runner.invoke(args=["support-inbox", "hold", receipt.reference, "--yes"]).exit_code == 0
    held = runner.invoke(args=["support-inbox", "list", "--status", "held"])
    assert receipt.reference in held.output and SECRET_TEXT not in held.output
    for refused in (["close", receipt.reference], ["delete", receipt.reference, "--yes"]):
        result = runner.invoke(args=["support-inbox", *refused])
        assert result.exit_code != 0 and "legal hold" in result.output
    assert runner.invoke(args=["support-inbox", "release", receipt.reference]).exit_code == 0
    assert runner.invoke(args=["support-inbox", "close", receipt.reference]).exit_code == 0
    assert runner.invoke(args=["support-inbox", "delete", receipt.reference]).exit_code != 0
    assert runner.invoke(args=["support-inbox", "delete", receipt.reference, "--yes"]).exit_code == 0
    assert runner.invoke(args=["support-inbox", "show", receipt.reference]).exit_code != 0
