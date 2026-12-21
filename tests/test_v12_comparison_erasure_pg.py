"""W8-8: health erasure removes Pump Check comparisons (disposable PostgreSQL).

The existing erasure authority only: real F01 withdrawal, real erasure, real
owner-checked storage helpers and the installed completion fence. Every case
keeps a second account with the same records, which must stay untouched.
"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.health_consent_models import HealthErasure, HealthLegalHold
from app.models import (
    CompletionClaimTransaction, PumpCheck, PumpCheckComparison, PumpCheckComparisonRequest,
    WorkoutCompletionDay)
from app.services import completion_fence, health_consent, health_erasure
from app.services.mobile_pump_check_comparisons import service
from app.services.mobile_pump_checks.analysis import ANALYSIS_VERSION as SOURCE_VERSION
from test_health_consent import command as health_command
from test_health_consent_pg import pg_app  # noqa: F401
from test_health_erasure_pg import stop, world  # noqa: F401

pytestmark = pytest.mark.pg_concurrency
BASELINE, CURRENT = "C" * 24, "D" * 24
KEY = "w88-comparison-0001"
RESULT = {"summary": "Framing stayed consistent.", "observed_changes": [], "stable_areas": [],
          "focus_areas": [], "limitations": [], "comparability_reasons": [],
          "next_check_guidance": "Repeat this framing.", "context_used": ["goal"]}
SOURCE = {"summary": "Definition can be assessed.", "observations": [], "strengths": [],
          "focus_areas": [], "limitations": [], "next_check_guidance": "Repeat this framing.",
          "quality": "sufficient"}


@pytest.fixture
def compared(world, monkeypatch):  # noqa: F811
    """Both owners hold one completed comparison made by the real service."""
    app, s3, _, _, ak, bk = world
    app.config["SECRET_KEY"] = "disposable-comparison-erasure"
    calls = []

    def analyze(*args, **kwargs):
        calls.append(args)
        return "comparable", dict(RESULT)

    monkeypatch.setattr(service, "analyze_images", analyze)
    monkeypatch.setattr(service, "_load_image", lambda *args: (b"synthetic", "image/jpeg"))
    photos = {}
    for owner in (1, 2):
        photos[owner] = []
        for token, day in ((BASELINE, 1), (CURRENT, 14)):
            key = f"pump-checks/{owner}/2026/08/{token[0].lower() * 32}.jpg"
            s3.objects.add(key)
            photos[owner].append(key)
            db.session.add(PumpCheck(
                user_id=owner, public_id=token, captured_at=datetime(2026, 8, day, 9),
                body_region="upper_body", location_type="gym", visibility="private", valid=True,
                analysis_status="completed", analysis=dict(SOURCE),
                analysis_version=SOURCE_VERSION, image_key=key))
        db.session.commit()
    result = SimpleNamespace(app=app, s3=s3, calls=calls, photos=photos, ids={})
    for owner in (1, 2):
        result.ids[owner] = compare(owner).public_id
    db.session.rollback()
    return result


def compare(owner, key=KEY):
    with health_consent.processing(owner):
        row, _ = service.create_or_replay(owner, key, service.create_command(
            {"baseline_pump_check_id": BASELINE, "current_pump_check_id": CURRENT}))
        return row


def derived(owner):
    """Every comparison-derived row of one owner, by owner and by source photo."""
    db.session.rollback()
    sources = db.session.query(PumpCheck.id).filter_by(user_id=owner)
    return (PumpCheckComparison.query.filter_by(user_id=owner).count(),
            PumpCheckComparisonRequest.query.filter_by(user_id=owner).count(),
            PumpCheckComparison.query.filter(db.or_(
                PumpCheckComparison.baseline_pump_check_id.in_(sources),
                PumpCheckComparison.current_pump_check_id.in_(sources))).count())


def make_retryable(compared):
    """Owner 1's comparison as a transient provider failure leaves it."""
    row = service.get_owned(1, compared.ids[1])
    row.status, row.analysis, row.comparability = "failed", db.null(), None
    row.analysis_failure_kind = "provider"
    db.session.commit()
    return row.id


def assert_bystander_untouched(compared):
    row = service.get_owned(2, compared.ids[2])
    assert row.status == "completed" and row.analysis == RESULT
    assert derived(2) == (2, 2, 2)  # the seeded pair and the service's
    assert set(compared.photos[2]) <= compared.s3.objects
    assert not set(compared.photos[2]) & set(compared.s3.deleted)


def test_withdrawal_erases_comparisons_ledger_and_source_photos_of_the_owner_only(compared):
    assert derived(1) == derived(2) == (2, 2, 2)
    stop()
    assert health_erasure.run(1) == "completed"

    assert derived(1) == (0, 0, 0)
    assert PumpCheck.query.filter_by(user_id=1).count() == 0
    assert set(compared.photos[1]) <= set(compared.s3.deleted)
    with pytest.raises(service.ComparisonNotFound):
        service.get_owned(1, compared.ids[1])
    erasure = HealthErasure.query.filter_by(owner_id=1).one()
    assert erasure.completed_at is not None and erasure.summary["held"] == []
    assert RESULT["summary"] not in json.dumps(erasure.summary)
    assert_bystander_untouched(compared)

    # The installed completion fence still verifies; only its owner's claim went.
    assert WorkoutCompletionDay.query.filter_by(user_id=1).count() == 0
    assert WorkoutCompletionDay.query.filter_by(user_id=2).count() == 1
    assert CompletionClaimTransaction.query.count() == 1
    db.session.rollback()
    with db.engine.connect() as conn:
        completion_fence.verify_fence(conn)

    # A new grant restores nothing, and a replay of the old key finds no pair.
    health_consent.mutate(1, health_command(2, request_id="w88-regrant-0001"))
    sent = len(compared.calls)
    with pytest.raises(service.PumpCheckNotFound):
        compare(1)
    assert derived(1) == (0, 0, 0) and len(compared.calls) == sent


def test_failed_photo_release_keeps_every_comparison_until_the_retry(compared):
    compared.s3.failing.add(compared.photos[1][0])
    stop()
    with pytest.raises(health_erasure.ErasureUnavailable):
        health_erasure.run(1)
    assert derived(1) == (2, 2, 2)
    assert HealthErasure.query.filter_by(owner_id=1).one().completed_at is None
    # Unreachable meanwhile: no processing, so no new comparison either.
    with pytest.raises(health_consent.HealthConsentDenied):
        compare(1, "w88-while-pending")
    db.session.rollback()

    compared.s3.failing.clear()
    assert health_erasure.run(1) == "completed"
    assert derived(1) == (0, 0, 0)
    assert_bystander_untouched(compared)


def test_pump_hold_keeps_the_comparison_with_its_photos_until_release(compared):
    hold = HealthLegalHold(owner_id=1, categories=["pump"], matter_ref="SYNTHETIC",
                           created_at=datetime.utcnow(),
                           review_at=datetime.utcnow() + timedelta(days=1))
    db.session.add(hold)
    db.session.commit()
    stop()
    assert health_erasure.run(1) == "held"
    assert derived(1) == (2, 2, 2)
    assert set(compared.photos[1]) <= compared.s3.objects

    db.session.get(HealthLegalHold, hold.id).released_at = datetime.utcnow()
    db.session.commit()
    assert health_erasure.run(1) == "completed"
    assert derived(1) == (0, 0, 0)
    assert set(compared.photos[1]) <= set(compared.s3.deleted)
    assert_bystander_untouched(compared)


def test_inflight_comparison_finishes_before_withdrawal_and_is_then_erased(compared, monkeypatch):
    make_retryable(compared)
    db.session.remove()
    entered, finish, withdrawing, withdrawn = (threading.Event() for _ in range(4))

    def paused(*args, **kwargs):
        entered.set()
        assert finish.wait(10)
        return "comparable", dict(RESULT)

    monkeypatch.setattr(service, "analyze_images", paused)

    def work():
        with compared.app.app_context():
            return compare(1, "w88-inflight-0001").status

    def withdraw_and_erase():
        with compared.app.app_context():
            withdrawing.set()
            stop()
            withdrawn.set()
            return health_erasure.run(1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(work)
        assert entered.wait(10)
        erasing = pool.submit(withdraw_and_erase)
        assert withdrawing.wait(10)
        # The withdrawal is not acknowledged while health data is in use.
        assert not withdrawn.wait(0.15)
        finish.set()
        assert running.result(10) == "completed"
        assert erasing.result(10) == "completed"
    assert derived(1) == (0, 0, 0)
    assert_bystander_untouched(compared)


def test_a_late_completion_cannot_bring_an_erased_comparison_back(compared):
    """A worker that outlived its request finalizes after the erasure."""
    row_id = make_retryable(compared)
    attempt = service._claim_analysis(row_id, 1)
    assert attempt is not None
    stop()
    assert health_erasure.run(1) == "completed"

    assert service._owns_attempt(row_id, 1, attempt) is False
    assert service._finalize_success(row_id, 1, attempt, "comparable", dict(RESULT)) is False
    service._finalize_failure(row_id, 1, attempt, "provider")
    assert service._claim_analysis(row_id, 1) is None
    assert derived(1) == (0, 0, 0)
    assert_bystander_untouched(compared)
