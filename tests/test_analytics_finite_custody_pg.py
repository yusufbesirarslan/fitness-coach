"""Focused correction-06 tests with disposable PostgreSQL and operation sinks."""

import json
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.cli import register_cli
from app.extensions import db
from app.models import ProductAnalyticsFence, ProductAnalyticsPreference, User
from app.services.product_analytics import FLAG, custody, fence, preference
from tests.test_first_party_analytics_phase2_pg import POLICY, background, join, pg_app

pytestmark = pytest.mark.pg_concurrency
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
START = datetime(2027, 1, 4, 12)


class RecoverySink:
    """Controlled clock, complete synthetic inventory and one-use approval sink."""

    def __init__(self, target):
        self.target = target
        self.now = START
        self.coverage = 0
        self.edges = {}
        self.approvals = {}
        self.used = set()
        self.active = {}
        self.calls = []
        self.purge_seq = 0
        self.purged_at = None
        self.current = True
        self.target_valid = True
        self.redeletion_verified = True
        self.age = timedelta()
        self.floor_offset = timedelta()
        self.foreign_head = None

    def evidence(self, head):
        if not self.current:
            raise OSError("synthetic unavailable")
        # A missing teardown is still a dependency even after its stop deadline.
        limits = [self.coverage, *(seq - 1 for seq in self.edges.values()),
                  *(seq - 1 for _, seq in self.active.values())]
        return custody.Evidence(self.foreign_head or head, self.now - self.age, self.now - 27 * DAY + self.floor_offset,
                                min(limits), self.purge_seq, self.purged_at)

    def consume(self, point, *, epoch, until):
        approval, seq = self.approvals.get(point.approval_id, (None, None))
        if point != approval or point.approval_id in self.used or not point.source.startswith("eligible-"):
            return False
        self.used.add(point.approval_id)
        self.active[point.target] = (until, seq)
        self.calls.append((point, epoch, until))
        return True

    def target_safe(self, target, *, floor, now, opening):
        if not self.target_valid or target != self.target:
            return False
        if target in self.active:
            until, _ = self.active[target]
            point = self.calls[-1][0]
            return now < until and point.content_at >= floor and (
                not opening or self.redeletion_verified)
        return True

    def attest_purge(self, result):
        self.purge_seq = result["checkpoint_seq"]
        self.purged_at = self.now


@pytest.fixture
def rig(pg_app, monkeypatch):
    with pg_app.app_context():
        sink = RecoverySink(fence.target_ref())
    monkeypatch.setattr(fence, "_custody_bound", lambda: fence.CUSTODY_CONTROLLER is not None)
    monkeypatch.setattr(fence, "CUSTODY_CONTROLLER", sink)
    monkeypatch.setattr(custody, "utcnow", lambda: sink.now)
    return sink


def restriction(bound, kind, user_id, at, **kw):
    return bound.append_restriction(kind, fence.account_ref(user_id), at, **kw)


def test_compaction_replaces_exact_head_and_preserves_pending_and_statutory(
        pg_app, rig, monkeypatch):
    register_cli(pg_app)
    cli = pg_app.test_cli_runner()
    with pg_app.app_context():
        bound = fence.authority()
        path = Path(fence.EXTERNAL_AUTHORITY_PATH)
        user = db.session.get(User, 1)
        user.cognito_sub = "separate-statutory-synthetic"
        db.session.commit()
        old_ref = fence.account_ref(1).encode()
        journal_restriction = fence.journal_restriction
        with monkeypatch.context() as clocks:
            clocks.setattr(fence, "journal_restriction", lambda kind, user_id, at:
                           journal_restriction(kind, user_id, START))
            done = cli.invoke(args=["cleanup-test-users", "--username", "phase2-1", "--yes"])
        assert done.exit_code == 0, done.exception
        exported = cli.invoke(args=["account-deletion-audit-export"])
        assert exported.exit_code == 0 and '"completed_at"' in exported.output
        old = restriction(bound, "account_deleted", 1, START,
                          grant=fence.grant_ref("retired-grant"))
        assert fence.advance(now=START)["advanced"]
        rig.coverage = old
        rig.now = START + 28 * DAY - timedelta(microseconds=1)
        assert bound.compact() == {"retired": 0}
        assert any(item.seq == old for item in bound.read().restrictions)
        rig.now += timedelta(microseconds=1)
        rotation = restriction(bound, "rotated", 2, rig.now,
                               subject=fence.retired_subject_ref("live-subject"))
        before = bound.read()
        old_image = path.read_bytes()
        old_head = fence.HEAD_STORE.read()
        result = json.loads(cli.invoke(args=["product-analytics-fence", "compact-custody"]).output)
        assert result["retired"] == 2 and result["checkpoint_seq"] == old_head.seq + 1
        image = path.read_bytes()
        independent = json.loads(fence.HEAD_STORE.path.read_text())
        assert independent["record"].encode() == image
        anchor = json.loads(image)
        assert anchor["prev"] == old_head.mac
        assert old_ref not in image and fence.grant_ref("retired-grant").encode() not in image
        assert old_ref not in fence.HEAD_STORE.path.read_bytes()
        assert fence.status() == "authority_unavailable"
        rig.attest_purge(result)
        recovered = bound.read()
        assert recovered.checkpoint == before.checkpoint
        assert [item.seq for item in recovered.restrictions] == [rotation]
        assert fence.status() == "restrictions_pending"
        assert not fence.account_denied(1)
        assert cli.invoke(args=["account-deletion-audit-export"]).output == exported.output
        for altered in (old_image, b"", image.replace(b'"compacted_at"', b'"tampered_at"')):
            path.write_bytes(altered)
            assert fence.status() == "authority_unavailable"
        path.write_bytes(image)
        assert fence.advance(now=rig.now)["advanced"]
        suffix = path.read_bytes()
        path.write_bytes(image)
        assert fence.status() == "authority_unavailable"
        path.write_bytes(suffix)
        assert fence.status() == fence.OPEN


def test_uncovered_and_unapplied_retention_and_deadline(pg_app, rig):
    with pg_app.app_context():
        bound = fence.authority()
        seq = restriction(bound, "objected", 1, START)
        rig.now += 28 * DAY
        rig.coverage = seq
        assert bound.compact() == {"retired": 0}
        assert fence.advance(now=rig.now)["objections_applied"] == 1
        rig.edges["descendant-not-yet-verified-absent"] = seq
        assert bound.compact() == {"retired": 0}
        assert bound.read().restrictions[0].seq == seq
        rig.now = START + 30 * DAY
        assert fence.status() == "authority_unavailable"
        rig.edges.clear()
        result = bound.compact()
        assert result["retired"] == 1 and result["deadline_breached"]
        rig.now += timedelta(microseconds=1)
        rig.attest_purge(result)
        assert fence.status() == "authority_unavailable"
        assert fence.close(now=rig.now)["state"] == fence.CLOSED


def test_uncertain_evidence_and_overdue_or_forged_purge(pg_app, rig, monkeypatch):
    with pg_app.app_context():
        bound = fence.authority()
        seq = restriction(bound, "objected", 1, START)
        assert fence.advance(now=START)["advanced"]
        rig.now += 28 * DAY
        rig.coverage = seq
        rig.age = timedelta(minutes=5, microseconds=1)
        with pytest.raises(fence.AuthorityUnavailable, match="custody_evidence_invalid"):
            bound.compact()
        rig.age = timedelta()
        rig.foreign_head = replace(fence.HEAD_STORE.read(), inode=123)
        assert fence.status() == "authority_unavailable"
        rig.foreign_head = None
        real_evidence = rig.evidence

        def fresh_during_read(head):
            rig.now += timedelta(microseconds=1)
            return real_evidence(head)

        with monkeypatch.context() as delay:
            delay.setattr(rig, "evidence", fresh_during_read)
            assert fence.status() == fence.OPEN
        rig.current = False
        assert fence.status() == "authority_unavailable"
        rig.current = True
        result = bound.compact()
        for purge_seq, purged_at in (
            (0, None),
            (result["checkpoint_seq"], rig.now - timedelta(microseconds=1)),
            (result["checkpoint_seq"] - 1, rig.now),
            (result["checkpoint_seq"], START + 30 * DAY + timedelta(microseconds=1)),
        ):
            rig.purge_seq, rig.purged_at = purge_seq, purged_at
            assert fence.status() == "authority_unavailable"
        rig.attest_purge(result)
        rig.floor_offset = -timedelta(microseconds=1)
        assert fence.status() == "authority_unavailable"
        rig.floor_offset = timedelta()
        assert fence.status() == fence.OPEN


def test_recovery_replays_restrictions_and_cannot_pass_inherited_end(pg_app, rig):
    with pg_app.app_context():
        pg_app.config[FLAG] = False
        bound = fence.authority()
        old_control = db.session.get(ProductAnalyticsFence, 1)
        old_values = {key: getattr(old_control, key) for key in (
            "target_ref", "epoch", "state", "notice_digest", "watermark", "reason", "mac")}
        seq = restriction(bound, "objected", 1, START)
        assert fence.advance(now=START)["advanced"]
        rig.coverage = seq
        rig.now = START + 26 * DAY
        point = custody.RecoveryPoint("one-use", "eligible-pitr", fence.target_ref(),
                                      START, rig.now + 2 * HOUR)
        rig.approvals[point.approval_id] = (point, seq)
        with pytest.raises(fence.FenceRefused, match="recovery_not_closed"):
            bound.reserve_recovery(point)
        fence.close(now=rig.now)
        for invalid in (replace(point, source="protected-historical"),
                        replace(point, content_at=START - 2 * DAY),
                        replace(point, target="other")):
            with pytest.raises(fence.FenceRefused):
                bound.reserve_recovery(invalid)
        assert bound.reserve_recovery(point) == point.inherited_deadline
        with pytest.raises(fence.FenceRefused, match="recovery_approval_refused"):
            bound.reserve_recovery(point)
        # Same-identity rollback undoes the database half and replayed objection.
        row = db.session.get(ProductAnalyticsFence, 1)
        for key, value in old_values.items():
            setattr(row, key, value)
        db.session.delete(preference.current(1))
        db.session.commit()
        assert fence.status() != fence.OPEN
        result = fence.reconcile(confirm="restored-database", now=rig.now)
        assert result["objections_applied"] == 1
        assert preference.current(1).objected_at is not None
        rig.redeletion_verified = False
        with pytest.raises(fence.FenceRefused, match="authority_unavailable"):
            fence.open_target(evidence_ref="fixture", policy=POLICY, now=rig.now)
        rig.now = START + 28 * DAY
        with pytest.raises(fence.FenceRefused, match="authority_unavailable"):
            fence.reconcile(confirm="restored-database", now=rig.now)
        # The overdue target blocks retirement until independent disposition.
        assert bound.compact() == {"retired": 0}
        del rig.active[point.target]
        retired = bound.compact()
        rig.attest_purge(retired)
        with pytest.raises(fence.FenceRefused, match="recovery_point_ineligible"):
            bound.reserve_recovery(point)
        assert len(rig.calls) == 1


def test_append_and_duplicate_compaction_serialize(pg_app, rig, monkeypatch):
    with pg_app.app_context():
        seq = restriction(fence.authority(), "objected", 1, START)
        assert fence.advance(now=START)["advanced"]
        rig.now += 28 * DAY
        rig.coverage = seq
    entered, release = threading.Event(), threading.Event()
    original = fence.HEAD_STORE.reserve

    def reserve(expected, replacement, record):
        if json.loads(record)["kind"] == "custody_checkpoint":
            entered.set()
            assert release.wait(5)
        return original(expected, replacement, record)

    monkeypatch.setattr(fence.HEAD_STORE, "reserve", reserve)
    first = background(pg_app, lambda: fence.authority().compact())
    assert entered.wait(5)
    append = background(pg_app, lambda: restriction(fence.authority(), "objected", 2, rig.now))
    duplicate = background(pg_app, lambda: fence.authority().compact())
    try:
        assert not append["done"].wait(0.15)
        assert not duplicate["done"].is_set()
    finally:
        release.set()
    result = join(first)
    appended = join(append)
    with pytest.raises(fence.AuthorityUnavailable, match="custody_purge_unverified"):
        join(duplicate)
    rig.attest_purge(result)
    with pg_app.app_context():
        state = fence.authority().read()
        assert appended == result["checkpoint_seq"] + 1
        assert [item.seq for item in state.restrictions] == [appended]
        assert fence.authority().compact() == {"retired": 0}


def test_interrupted_replace_requires_independent_image(pg_app, rig, monkeypatch):
    with pg_app.app_context():
        bound = fence.authority()
        seq = restriction(bound, "objected", 1, START)
        assert fence.advance(now=START)["advanced"]
        rig.now += 28 * DAY
        rig.coverage = seq
        original = fence.HEAD_STORE.reserve

        def ambiguous(expected, replacement, record):
            assert original(expected, replacement, record)
            raise OSError("synthetic lost CAS response")

        with monkeypatch.context() as incident:
            incident.setattr(fence.HEAD_STORE, "reserve", ambiguous)
            with pytest.raises(fence.AuthorityUnavailable, match="journal_head_unavailable"):
                bound.compact()
        assert fence.status() == "authority_unavailable"
        with pytest.raises(fence.AuthorityUnavailable, match="journal_head_mismatch"):
            bound.compact()
        payload = json.loads(fence.HEAD_STORE.path.read_text())
        # Only the independently reserved full image repairs a torn replace.
        Path(fence.EXTERNAL_AUTHORITY_PATH).write_text(payload["record"])
        assert fence.status() == "authority_unavailable"
        rig.attest_purge({"checkpoint_seq": payload["head"]["seq"]})
        assert fence.status() == fence.OPEN
        monkeypatch.setattr(fence, "CUSTODY_CONTROLLER", None)
        assert fence.status() == "custody_unbound"
        with pytest.raises(fence.AuthorityUnavailable, match="custody_unbound"):
            fence.authority().read()


def test_closed_compaction_requires_independent_committed_state(pg_app, rig, monkeypatch):
    with pg_app.app_context():
        pg_app.config[FLAG] = False
        bound = fence.authority()
        fence.close(now=START)
        seq = restriction(bound, "objected", 1, START)
        rig.now += 28 * DAY
        assert bound.compact() == {"retired": 0}
        # Independently prove the restriction committed without advancing
        # the analytics watermark or reopening.
        db.session.add(ProductAnalyticsPreference(user_id=1, revision=1, generation=0,
                                                   objected_at=START, updated_at=START))
        db.session.commit()
        rig.coverage = seq

        with monkeypatch.context() as unbound:
            unbound.setattr(fence, "CUSTODY_CONTROLLER", None)
            assert fence.status() == "custody_unbound"
            with pytest.raises(fence.FenceRefused, match="custody_unbound"):
                fence.open_target(evidence_ref="fixture", policy=POLICY, now=rig.now)

        result = bound.compact()
        rig.attest_purge(result)
        assert result["retired"] == 1
        assert preference.current(1).objected_at is not None


def test_elapsed_during_approval_keeps_recovery_blocking(pg_app, rig, monkeypatch):
    with pg_app.app_context():
        bound = fence.authority()
        fence.close(now=rig.now)
        point = custody.RecoveryPoint("slow", "eligible-manual", fence.target_ref(),
                                      rig.now, rig.now + timedelta(seconds=1))
        rig.approvals[point.approval_id] = (point, 1)
        consume = rig.consume

        def slow_consume(point, *, epoch, until):
            accepted = consume(point, epoch=epoch, until=until)
            rig.now = until
            return accepted

        monkeypatch.setattr(rig, "consume", slow_consume)
        with pytest.raises(fence.FenceRefused, match="recovery_deadline_elapsed"):
            bound.reserve_recovery(point)
        assert rig.used == {point.approval_id}
        assert rig.active == {point.target: (rig.now, 1)}
        assert rig.evidence(fence.HEAD_STORE.read()).covered_through == 0
