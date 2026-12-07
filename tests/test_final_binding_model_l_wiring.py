"""Final authority binding S2-S5: Model L subject lifecycle, erasure, owner
Settings API and capture/dispatch wiring. SOURCE ONLY, CLOSED.

Founder #547 c7271303104 F5/F6. Model L stays closed in source
(``MODEL_L_AVAILABLE`` False, no notice, empty allowlist), so the closed tests
pin that nothing is read, staged, sent or routed. Every open behaviour below is
SYNTHETIC: a test-only binding (``l_open``) and the in-process synthetic
transport; no vendor, no real notice, no real allowlist (S6 is not done).
Real row-lock order and the PostgreSQL migration are in
``tests/test_final_binding_model_l_wiring_pg.py``.
"""
import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from app.extensions import db
from app.models import (ProductAnalyticsConsent, ProductAnalyticsErasure, ProductAnalyticsOutbox,
                        ProductAnalyticsPreference, User)
from app.services.product_analytics import (FLAG, dispatch, emit, model_l as L, preference as P,
                                            retention, settings)
from app.services.product_analytics.transport import SyntheticTransport
from tests.test_product_analytics_v2 import _grant, owner, principal  # noqa: F401

# Phase 2 (#547 c7351386168): this suite qualifies the pre-Phase-2 machinery,
# so the Phase 2 gates are bypassed test-only (tests/conftest.py).
pytestmark = pytest.mark.usefixtures("analytics_phase1_seams")



ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "c4f8a2d61e93_model_l_subject_lifecycle.py"
PARENT = ROOT / "migrations" / "versions" / "47742cf2ff11_product_analytics_preference.py"
TABLE = "product_analytics_preference"
NOTICE = "model-l-synthetic-notice-v1"          # test-only; never a real approval
EVENT = "axis_v2_training_plan_created"
VARIANT = {"path": "ai_direct"}
L_DAYS = 60 + 1 + 14 + 7                         # rotation + backdate + overdue + margin

@pytest.fixture(autouse=True)
def inactive_vendor_adapter(monkeypatch):
    """First-party pivot (#547 c7284587020): the ACTIVE destination is the
    AxisAI-owned store (``tests/test_first_party_analytics_phase1*.py``). This
    suite qualifies the INACTIVE PostHog adapter and its vendor-erasure
    lifecycle, so it selects that adapter explicitly (test-only)."""
    from app.services.product_analytics import settings as _destination
    monkeypatch.setattr(_destination, "DESTINATION", _destination.POSTHOG)


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(connection, operation):
    with Operations.context(MigrationContext.configure(connection)):
        operation()


@pytest.fixture
def l_open(app, monkeypatch):
    """Synthetic Model L binding (test-only): one event, one variant, a notice."""
    monkeypatch.setattr(L, "MODEL_L_AVAILABLE", True)
    monkeypatch.setattr(L, "MODEL_L_EVENTS", frozenset({EVENT}))
    monkeypatch.setattr(L, "ORDINARY", MappingProxyType({EVENT: "ordinary"}))
    monkeypatch.setattr(L, "MODEL_L_VARIANTS",
                        MappingProxyType({EVENT: frozenset({frozenset(VARIANT.items())})}))
    monkeypatch.setattr(L, "MODEL_L_NOTICE_VERSION", NOTICE)
    app.config[FLAG] = True
    app.config[settings.SUBJECT_MAX_AGE] = "60"
    app.config[settings.ERASURE_OVERDUE] = "14"
    yield app
    app.config[FLAG] = False
    app.config.pop(settings.SUBJECT_MAX_AGE, None)
    app.config.pop(settings.ERASURE_OVERDUE, None)


def _emit(owner_id, properties=VARIANT, ref="plan:1"):
    emit.emit_authoritative(owner_id, EVENT, ref, dict(properties))


def _pref(owner_id):
    db.session.expire_all()
    return db.session.get(ProductAnalyticsPreference, owner_id)


def _l_rows(owner_id):
    row = _pref(owner_id)
    subject = row.subject if row is not None else None
    return [r for r in ProductAnalyticsOutbox.query.filter_by(user_id=owner_id).all()
            if subject is not None and r.subject == subject]


def _job(subject):
    return ProductAnalyticsErasure.query.filter_by(subject=subject).one_or_none()


def _send(now=None):
    transport = SyntheticTransport()
    stats = dispatch.dispatch_once(transport, now=now or datetime.utcnow() + timedelta(seconds=1),
                                   l_raw_retention_days=L_DAYS)
    sent = [item for body in transport.sent for item in json.loads(body)["batch"]]
    return stats, sent


# ── S2 migration ───────────────────────────────────────────────────────────


def _base(connection):
    connection.execute(sa.text("PRAGMA foreign_keys = ON"))
    connection.execute(sa.text("CREATE TABLE user (id INTEGER PRIMARY KEY, username TEXT)"))
    connection.execute(sa.text("INSERT INTO user VALUES (1, 'objected'), (2, 'noticed')"))
    _run(connection, _load(PARENT, "l_parent").upgrade)
    connection.execute(sa.text(
        f"INSERT INTO {TABLE} (user_id, objected_at, revision, updated_at) VALUES "
        "(1, '2027-01-04 09:00:00', 1, '2027-01-04 09:00:00')"))
    connection.execute(sa.text(
        f"INSERT INTO {TABLE} (user_id, notice_version, notice_effective_at, revision, updated_at)"
        " VALUES (2, 'n1', '2027-01-04 09:00:00', 2, '2027-01-04 09:00:00')"))


def _rows(connection):
    return [tuple(r) for r in connection.execute(sa.text(
        f"SELECT user_id, objected_at, notice_version, revision FROM {TABLE} ORDER BY user_id"))]


def test_revision_is_expand_only_single_head_and_writes_no_row():
    migration = _load(MIGRATION, "l_subject")
    assert (migration.revision, migration.down_revision) == ("c4f8a2d61e93", "47742cf2ff11")
    assert migration.expand_contract == "expand"
    from alembic.script import ScriptDirectory
    assert ScriptDirectory(str(ROOT / "migrations")).get_heads() == ["863578d8217f"]
    source = MIGRATION.read_text(encoding="utf-8")
    upgrade = source[source.index("def upgrade"):source.index("def downgrade")]
    assert "INSERT" not in upgrade.upper() and "UPDATE " not in upgrade.upper()
    assert migration._NEW == {"subject", "subject_issued_at", "vendor_exposed_at", "generation"}
    model = {c.name for c in ProductAnalyticsPreference.__table__.columns}
    assert migration._NEW <= model
    index = {i.name: i for i in ProductAnalyticsPreference.__table__.indexes}[migration.INDEX]
    assert [c.name for c in index.columns] == ["subject"] and not index.unique


def test_populated_upgrade_backfills_nothing_and_reruns_as_verify(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'l.db'}")
    try:
        with engine.begin() as connection:
            _base(connection)
            before = _rows(connection)
            migration = _load(MIGRATION, "l_subject")
            _run(connection, migration.upgrade)
            assert _rows(connection) == before                       # objection/notice untouched
            assert [tuple(r) for r in connection.execute(sa.text(
                f"SELECT subject, subject_issued_at, vendor_exposed_at, generation FROM {TABLE}"
            ))] == [(None, None, None, 0), (None, None, None, 0)]   # no subject minted
            _run(connection, migration.upgrade)                       # verify-or-create re-run
            _run(connection, _load(PARENT, "l_parent").upgrade)      # parent verifier accepts delta
            connection.execute(sa.text(                               # old-revision insert still works
                f"INSERT INTO user VALUES (3, 'later')"))
            connection.execute(sa.text(
                f"INSERT INTO {TABLE} (user_id, revision, updated_at) VALUES "
                "(3, 1, '2027-01-05 09:00:00')"))
            assert connection.execute(sa.text(
                f"SELECT generation FROM {TABLE} WHERE user_id = 3")).scalar_one() == 0
    finally:
        engine.dispose()


def test_partial_or_drifted_subject_schema_is_refused(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'drift.db'}")
    try:
        with engine.begin() as connection:
            _base(connection)
            connection.execute(sa.text(f"ALTER TABLE {TABLE} ADD COLUMN subject VARCHAR(36)"))
            with pytest.raises(RuntimeError, match="subject lifecycle schema mismatch"):
                _run(connection, _load(MIGRATION, "l_subject").upgrade)
    finally:
        engine.dispose()


def test_downgrade_refuses_to_lose_subject_state_and_round_trips_when_empty(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'down.db'}")
    try:
        with engine.begin() as connection:
            _base(connection)
            migration = _load(MIGRATION, "l_subject")
            _run(connection, migration.upgrade)
            for column, value in (("subject", "'s-1'"), ("subject_issued_at", "'2027-01-04'"),
                                  ("vendor_exposed_at", "'2027-01-04'"), ("generation", "1")):
                connection.execute(sa.text(f"UPDATE {TABLE} SET {column} = {value} WHERE user_id = 1"))
                with pytest.raises(RuntimeError, match="would lose Model L subject lifecycle"):
                    _run(connection, migration.downgrade)
                connection.execute(sa.text(
                    f"UPDATE {TABLE} SET subject = NULL, subject_issued_at = NULL, "
                    "vendor_exposed_at = NULL, generation = 0"))
            before = _rows(connection)
            _run(connection, migration.downgrade)
            assert _rows(connection) == before
            assert not {"subject", "generation"} & {
                c["name"] for c in sa.inspect(connection).get_columns(TABLE)}
            _run(connection, migration.upgrade)
            assert _rows(connection) == before
    finally:
        engine.dispose()


# ── closed source: nothing read, staged, sent or routed ──────────────────────


def test_closed_source_binds_nothing(app):
    assert L.MODEL_L_AVAILABLE is False and L.MODEL_L_NOTICE_VERSION is None
    assert L.MODEL_L_EVENTS == frozenset() and dict(L.ORDINARY) == {}
    assert dict(L.MODEL_L_VARIANTS) == {}
    assert not app.config.get(FLAG)


def test_closed_emitter_never_reads_the_preference(app, owner, monkeypatch):
    app.config[FLAG] = True
    try:
        reads = []      # recorded, not raised: the emitter swallows its own errors
        monkeypatch.setattr(P, "current", lambda *a, **k: reads.append(a))
        monkeypatch.setattr(P, "state_of", lambda *a, **k: reads.append(a))
        for event in L.SERVER_EVENTS:
            emit.emit_authoritative(owner.id, event, "ref", {})
        assert reads == []
        assert ProductAnalyticsOutbox.query.count() == 0
        assert ProductAnalyticsPreference.query.count() == 0
    finally:
        app.config[FLAG] = False


def test_closed_dispatch_issues_no_preference_sql(app, client, owner):
    app.config[FLAG] = True
    try:
        _grant(client, owner)                                         # Model C row to dispatch
        statements = []
        listener = lambda *args: statements.append(str(args[2]))     # noqa: E731
        sa.event.listen(db.engine, "before_cursor_execute", listener)
        try:
            stats = dispatch.dispatch_once(SyntheticTransport())
        finally:
            sa.event.remove(db.engine, "before_cursor_execute", listener)
        assert stats["sent"] == 1                                     # Model C unchanged
        assert not any(TABLE in sql for sql in statements)
    finally:
        app.config[FLAG] = False


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/v1/settings/product-analytics"),
    ("PUT", "/api/v1/settings/product-analytics/objection"),
    ("POST", "/api/v1/settings/product-analytics/notice-displayed"),
])
def test_closed_settings_routes_answer_404_before_authentication(client, owner, method, path):
    assert client.open(path, method=method).status_code == 404
    assert client.open(path, method=method, headers=owner.headers(),
                       json={"objected": True, "expected_revision": 0}).status_code == 404
    assert ProductAnalyticsPreference.query.count() == 0


# ── S5 emit: notice first, exact variant, decide before staging ──────────────


def test_no_event_before_the_notice_and_no_subject_without_eligibility(l_open, owner):
    _emit(owner.id)
    assert ProductAnalyticsOutbox.query.count() == 0
    assert ProductAnalyticsPreference.query.count() == 0             # reading creates nothing
    P.record_notice(owner.id, NOTICE)
    assert _pref(owner.id).subject is None                           # a notice never mints
    _emit(owner.id, {"path": "general"})                             # not an allowlisted variant
    assert ProductAnalyticsOutbox.query.count() == 0 and _pref(owner.id).subject is None
    _emit(owner.id)
    pref = _pref(owner.id)
    rows = ProductAnalyticsOutbox.query.all()
    assert P.subject_live(pref) and len(rows) == 1
    assert (rows[0].subject, rows[0].generation, rows[0].name) == (pref.subject, 0, EVENT)
    assert ProductAnalyticsConsent.query.count() == 0                # never a Model C grant
    _emit(owner.id)                                                  # same transition: deduplicated
    assert ProductAnalyticsOutbox.query.count() == 1


def test_unbounded_retention_refuses_capture(l_open, owner):
    l_open.config.pop(settings.ERASURE_OVERDUE)
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    assert ProductAnalyticsOutbox.query.count() == 0


def test_emitter_failure_never_raises_into_the_writer(l_open, owner, monkeypatch):
    P.record_notice(owner.id, NOTICE)
    monkeypatch.setattr(P, "state_of", lambda *_a, **_k: 1 / 0)
    _emit(owner.id)                                                   # swallowed, logged
    assert ProductAnalyticsOutbox.query.count() == 0


def test_a_valid_model_c_grant_excludes_model_l_and_its_subject_is_never_c(l_open, client,
                                                                           owner):
    """Review P2-2: one canonical action never appears under two pseudonyms."""
    import uuid
    _grant(client, owner)
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    c_subject = ProductAnalyticsConsent.query.filter_by(user_id=owner.id).one().subject
    assert {r.subject for r in ProductAnalyticsOutbox.query.filter_by(name=EVENT).all()} == {
        c_subject}                                              # Model C unchanged, L skipped
    assert _pref(owner.id).subject is None                     # no L subject minted
    client.put("/api/v1/analytics/consent", headers=owner.headers(),
               json={"decision": "withdraw"})
    _emit(owner.id, ref="plan:2")
    l_subject = _pref(owner.id).subject
    assert l_subject is not None and l_subject != c_subject and uuid.UUID(l_subject).version == 4
    assert [r.subject for r in ProductAnalyticsOutbox.query.filter_by(name=EVENT).all()] == [
        l_subject]


def test_dispatch_fences_an_l_row_once_a_model_c_grant_is_valid(l_open, client, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    l_subject = _pref(owner.id).subject
    _grant(client, owner)                                   # opted in after the L stage
    stats, sent = _send()
    assert l_subject not in {item["distinct_id"] for item in sent}
    assert stats["fenced"] >= 1
    assert not [r for r in ProductAnalyticsOutbox.query.all() if r.subject == l_subject]


def test_dispatch_recheck_uses_the_rows_authority(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    row = ProductAnalyticsOutbox.query.one()
    row.authority = "client"                                 # cannot happen; defence in depth
    db.session.commit()
    stats, sent = _send()
    assert (stats["fenced"], sent) == (1, [])


def test_one_sixty_day_l_rotation_constant():
    assert P.L_SUBJECT_MAX_AGE is settings.L_SUBJECT_CEILING == timedelta(days=60)


# ── S3 objection / erasure / lift ──────────────────────────────────────────────


def test_objection_purges_unsent_rows_retires_the_subject_and_settles_never_exposed(
        l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    subject = _pref(owner.id).subject
    revision = _pref(owner.id).revision
    P.object_to_analytics(owner.id, expected_revision=revision)
    pref = _pref(owner.id)
    assert ProductAnalyticsOutbox.query.count() == 0                  # unsent L rows purged
    assert (pref.subject, pref.subject_issued_at, pref.generation) == (subject, None, 1)
    job = _job(subject)
    assert (job.reason, job.status, job.last_outcome) == ("withdrawn", "not_required",
                                                          "never_exposed")
    _emit(owner.id, ref="plan:2")
    assert ProductAnalyticsOutbox.query.count() == 0                  # objection outranks
    assert P.owner_state(owner.id).objected is True
    assert ProductAnalyticsConsent.query.count() == 0


def test_exposed_subject_objection_queues_a_pending_vendor_erasure(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    subject = _pref(owner.id).subject
    stats, sent = _send()
    assert stats["sent"] == 1 and [item["distinct_id"] for item in sent] == [subject]
    assert sent[0]["event"] == EVENT and sent[0]["properties"]["path"] == "ai_direct"
    assert _pref(owner.id).vendor_exposed_at is not None
    P.object_to_analytics(owner.id)
    job = _job(subject)
    assert (job.reason, job.status) == ("withdrawn", "pending")
    assert P.owner_state(owner.id).erasure_pending is True


def test_lift_is_forward_only_and_mints_a_fresh_subject_only_after_erasure_settles(
        l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    first = _pref(owner.id).subject
    _send()
    P.object_to_analytics(owner.id)
    lifted_at = datetime.utcnow()
    P.clear_objection(owner.id, now=lifted_at)
    assert _pref(owner.id).subject == first                           # lift never mints
    state = P.owner_state(owner.id)
    assert L.decide(EVENT, state, occurred_at=lifted_at + timedelta(seconds=1), source="server",
                    raw_retention_days=L_DAYS, properties=VARIANT) == L.ERASURE_PENDING
    _emit(owner.id, ref="plan:2")
    assert ProductAnalyticsOutbox.query.count() == 0 and _pref(owner.id).subject == first
    job = _job(first)
    job.status, job.completed_at = "verified", datetime.utcnow()
    db.session.commit()
    before_lift = L.decide(EVENT, P.owner_state(owner.id), occurred_at=lifted_at - timedelta(
        seconds=1), source="server", raw_retention_days=L_DAYS, properties=VARIANT)
    assert before_lift == L.RETROACTIVE                               # no retroactive capture
    _emit(owner.id, ref="plan:3")
    second = _pref(owner.id).subject
    assert second not in (None, first) and P.subject_live(_pref(owner.id))
    assert [r.subject for r in ProductAnalyticsOutbox.query.all()] == [second]


def test_mint_itself_refuses_while_a_previous_erasure_is_pending(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    _send()
    P.object_to_analytics(owner.id)                 # exposed -> pending job
    row = P.current(owner.id, lock=True)
    retired = row.subject
    assert P.mint_subject(row, datetime.utcnow()) is False
    assert row.subject == retired and row.subject_issued_at is None
    db.session.rollback()
    job = _job(retired)
    job.status, job.completed_at = "not_required", datetime.utcnow()
    db.session.commit()
    row = P.current(owner.id, lock=True)
    assert P.mint_subject(row, datetime.utcnow()) is True and row.subject != retired
    db.session.rollback()


def test_a_retired_subject_without_a_findable_job_is_uncertain_and_refuses(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    subject = _pref(owner.id).subject
    P.object_to_analytics(owner.id)
    P.clear_objection(owner.id)
    db.session.delete(_job(subject))
    db.session.commit()
    assert P.owner_state(owner.id).erasure_pending is True
    _emit(owner.id, ref="plan:2")
    assert ProductAnalyticsOutbox.query.count() == 0 and _pref(owner.id).subject == subject


def test_unreadable_erasure_state_fails_closed(l_open, owner, monkeypatch):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    P.object_to_analytics(owner.id)

    def broken(*_a, **_k):
        raise sa.exc.OperationalError("SELECT", {}, Exception("down"))
    monkeypatch.setattr(P, "subject_erasure_pending", broken)
    assert P.owner_state(owner.id) is None


def test_account_deletion_queues_erasure_before_the_owner_row_goes(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    subject = _pref(owner.id).subject
    _send()
    from app.cli import _purge_user
    _purge_user(db.session.get(User, owner.id))
    db.session.commit()
    assert ProductAnalyticsPreference.query.count() == 0 and ProductAnalyticsOutbox.query.count() == 0
    job = _job(subject)
    assert (job.reason, job.status) == ("account_deleted", "pending")   # survives the account


def test_rotation_at_sixty_days_retires_and_pauses_until_erasure_settles(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    pref = _pref(owner.id)
    subject = pref.subject
    pref.subject_issued_at = datetime.utcnow() - timedelta(days=61)
    db.session.commit()
    policy = settings.retention_policy({settings.SUBJECT_MAX_AGE: "400",
                                        settings.ERASURE_OVERDUE: "14",
                                        settings.RECEIPT_RETENTION: "1"})
    stats = retention.cleanup(policy)
    assert stats["l_subjects_rotated"] == 1                   # 60 d ceiling beats a 400 d setting
    assert (_job(subject).reason, P.subject_retired(_pref(owner.id))) == ("rotated", True)
    assert ProductAnalyticsOutbox.query.count() == 0
    # A terminal, old receipt whose subject the owner row still holds is kept.
    job = _job(subject)
    job.completed_at = datetime.utcnow() - timedelta(days=30)
    db.session.commit()
    assert retention.cleanup(policy)["receipts_purged"] == 0 and _job(subject) is not None
    _emit(owner.id, ref="plan:2")                             # settled -> fresh subject
    assert _pref(owner.id).subject != subject
    assert retention.cleanup(policy)["receipts_purged"] == 1  # now unreferenced


def test_rotation_runs_even_while_model_l_is_closed_again(l_open, owner, monkeypatch):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    pref = _pref(owner.id)
    pref.subject_issued_at = datetime.utcnow() - timedelta(days=61)
    db.session.commit()
    monkeypatch.setattr(L, "MODEL_L_AVAILABLE", False)        # rollback after activation
    stats = retention.cleanup(settings.retention_policy({}))
    assert stats["l_subjects_rotated"] == 1


# ── S5 dispatch recheck ───────────────────────────────────────────────────────────


def test_dispatch_rechecks_the_rule_and_never_sends_around_a_change(l_open, owner, monkeypatch):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    monkeypatch.setattr(L, "ORDINARY", MappingProxyType({}))        # classification withdrawn
    stats, sent = _send()
    assert (stats["fenced"], sent) == (1, [])
    assert ProductAnalyticsOutbox.query.count() == 0


def test_dispatch_fences_a_generation_mismatch_and_an_unbounded_retention(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    pref = _pref(owner.id)
    pref.generation += 1                                   # e.g. a retirement raced the stage
    db.session.commit()
    stats, sent = _send()
    assert (stats["fenced"], sent) == (1, [])
    _emit(owner.id, ref="plan:2")
    transport = SyntheticTransport()
    stats = dispatch.dispatch_once(transport, now=datetime.utcnow() + timedelta(seconds=1),
                                   l_raw_retention_days=None)
    assert stats["fenced"] == 1 and transport.sent == []


def test_a_notice_change_before_exposure_never_marks_the_subject_exposed(l_open, owner,
                                                                         monkeypatch):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    subject = _pref(owner.id).subject
    monkeypatch.setattr(L, "MODEL_L_NOTICE_VERSION", "model-l-synthetic-notice-v2")
    stats, sent = _send()
    assert (stats["fenced"], sent) == (1, [])
    assert _pref(owner.id).vendor_exposed_at is None         # nothing reached the vendor
    P.object_to_analytics(owner.id)
    assert _job(subject).status == "not_required"            # no profile marker owed


def test_dispatch_skips_an_l_row_until_its_exposure_is_committed(l_open, owner, monkeypatch):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    monkeypatch.setattr(dispatch, "_mark_l_exposure", lambda owners, now: None)
    stats, sent = _send()
    assert (stats["skipped"], sent) == (1, [])
    assert ProductAnalyticsOutbox.query.count() == 1


def test_objection_after_stage_means_nothing_is_ever_dispatched(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    P.object_to_analytics(owner.id)
    stats, sent = _send()
    assert sent == [] and stats["sent"] == 0


# ── S4 owner Settings API (synthetic open) ───────────────────────────────────────


def _settings(client, owner, method="GET", path="", **kwargs):
    return client.open(f"/api/v1/settings/product-analytics{path}", method=method,
                       headers=owner.headers(), **kwargs)


def test_settings_view_notice_receipt_and_compare_and_set(l_open, client, owner):
    assert client.get("/api/v1/settings/product-analytics").status_code == 401
    view = _settings(client, owner).get_json()
    assert view == {"contract_version": 1, "objected": False, "revision": 0,
                    "notice": {"version": NOTICE, "displayed": False}}
    for body in ({}, {"notice_version": 1}, {"notice_version": NOTICE, "x": 1}):
        assert _settings(client, owner, "POST", "/notice-displayed", json=body).status_code == 400
    wrong = _settings(client, owner, "POST", "/notice-displayed", json={"notice_version": "v0"})
    assert (wrong.status_code, wrong.get_json()["error"]["code"]) == (
        422, "ANALYTICS_NOTICE_VERSION_UNKNOWN")
    shown = _settings(client, owner, "POST", "/notice-displayed", json={"notice_version": NOTICE})
    assert shown.status_code == 200 and shown.get_json()["notice"]["displayed"] is True
    assert shown.get_json()["objected"] is False                    # display never grants/lifts
    revision = shown.get_json()["revision"]
    for body in ({"objected": True}, {"objected": "yes", "expected_revision": revision},
                 {"objected": True, "expected_revision": -1},
                 {"objected": True, "expected_revision": True}):
        assert _settings(client, owner, "PUT", "/objection", json=body).status_code == 400
    stale = _settings(client, owner, "PUT", "/objection",
                      json={"objected": True, "expected_revision": revision + 5})
    assert stale.status_code == 409
    assert stale.get_json()["error"]["code"] == "ANALYTICS_PREFERENCE_CONFLICT"
    assert stale.get_json()["error"]["current_revision"] == revision
    turned_off = _settings(client, owner, "PUT", "/objection",
                           json={"objected": True, "expected_revision": revision})
    assert turned_off.status_code == 200 and turned_off.get_json()["objected"] is True
    assert set(turned_off.get_json()) == {"contract_version", "objected", "revision", "notice"}
    assert "subject" not in json.dumps(turned_off.get_json())


def test_settings_are_owner_scoped(l_open, client, owner, make_user, principal):  # noqa: F811
    other = make_user("model-l-other-owner", email="other@example.test")
    _settings(client, owner, "PUT", "/objection", json={"objected": True, "expected_revision": 0})
    headers = principal(db.session.get(User, other.id))
    view = client.get("/api/v1/settings/product-analytics", headers=headers).get_json()
    assert view["objected"] is False and view["revision"] == 0


def test_settings_endpoints_are_health_boundary_safe():
    from app import health_boundary
    from app.blueprints.mobile_analytics_preference import ENDPOINTS
    source = Path(health_boundary.__file__).read_text(encoding="utf-8")
    for endpoint in ENDPOINTS:
        assert f'"{endpoint}"' in source
