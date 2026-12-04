"""Durable, fail-closed analytics restore fence (Phase 2, INACTIVE).

Founder F4 (#547 c7351386168) / packet FD-6: analytics capture, grants and
reporting may run only on the target that was explicitly reconciled and
reopened. Operators move the external epoch before restoring or promoting a
target, including when its connection identity will stay the same.

Two records must AGREE (``status``):

1. ``product_analytics_fence`` (``ProductAnalyticsFence``, one row): the
   database half, restored WITH the database.
2. The external authority: an append-only, HMAC-chained journal OUTSIDE the
   database's rollback domain (``FileAuthority``). It holds the checkpoints
   (target, epoch, state, notice digest, watermark) AND every restrictive
   analytics decision (withdrawal, Model L objection, account deletion and
   rotation) under keyed references. A database restore never rolls it back.

Open = both exist, the DB row's keyed MAC verifies, the target reference
derived from the CONNECTED database equals both, the epochs are equal, both
say ``open`` and both carry the approved notice digest. Every transition
writes the external record FIRST, then the database row, so a crash between
the two leaves them disagreeing and closed. A pass advances the epoch when
replaying restrictions. Pending restrictions close even a same-target copy
whose epoch still matches.

Binding: ``EXTERNAL_AUTHORITY_PATH``, ``HEAD_STORE`` and ``APPROVED_NOTICE`` are
code constants. There is no env, config or request channel. ``APPROVED_NOTICE``
is bound (notice v2, operational binding overlay); the other two stay ``None``
until ``analytics_bindings.launch.apply`` binds them under the activation GO.
While any is None the fence is CLOSED everywhere (capture, grants, reports). Account withdrawals, objections and
deletions proceed even when the external journal is unavailable. A rotation
requires a durable entry when the journal is bound.

States: ``closed`` -> (``reconcile``: quarantine + replay) -> ``reconciled`` ->
(``open``: separate GO, activation constants bound) -> ``open``. Any ``close``
(and every restore) returns to ``closed``; reopening therefore always starts
from an empty, quarantined history.

Lock order: fence row -> preference -> consent -> outbox -> event. Retention
serializes rotations with replay on the control row before taking owner locks.
User restrictions only try a NOWAIT fence write after a journal failure.
"""
import fcntl
import hashlib
import hmac
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol

from flask import current_app
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db
from app.models import (ProductAnalyticsConsent, ProductAnalyticsFence,
                        ProductAnalyticsPreference, User)
from app.services import product_analytics
from app.services.product_analytics import custody
from app.services.product_analytics.catalog import NOTICE_VERSION

#: Path of the external authority journal (outside the RDS rollback domain).
#: NONE: the fence is closed everywhere. Binding is an activation decision.
EXTERNAL_AUTHORITY_PATH = None
#: Independent authority outside the journal, database and host rollback domains.
HEAD_STORE = None
#: Independent all-route recovery/expiry controller. Bound only by separate GO.
CUSTODY_CONTROLLER = None

#: The approved, immutable Model C notice: ``{"version": str, "digest": 64 hex,
#: "evidence_ref": str}`` where ``digest`` is the SHA-256 of the exact EN+TR
#: bytes the app displays. NONE: no grant, capture or report can open.
#: L-3 (founder legal disposition, #547 c7404592187): notice v2, canonical
#: digest of ``AXISAI-ANALYTICS-NOTICE-V2-CANONICAL.json`` (SHA-256 of the
#: compact sorted-key JSON plus "\n"). Bound by the operational binding overlay;
#: the fence stays closed until its authority is bound and it is opened.
APPROVED_NOTICE = {
    "version": "analytics-first-party-optin-v2",
    "digest": "612d54136f4744f642fc1da45b5b60ed2115ca30c1e332bb57a7225c9e449d14",
    "evidence_ref": "#547 c7404592187",
}

CLOSED = "closed"
RECONCILED = "reconciled"
OPEN = "open"
STATES = (CLOSED, RECONCILED, OPEN)
ROTATIONS = frozenset({"rotated", "l_rotated"})
RESTRICTIONS = frozenset({"withdrawn", "objected", "account_deleted"}) | ROTATIONS
SINGLETON = 1

_CONTROL_LABEL = b"axisai/product-analytics/fence-control/v1"
_JOURNAL_LABEL = b"axisai/product-analytics/fence-journal/v1"
_ACCOUNT_LABEL = b"axisai/product-analytics/account-ref/v1"
_TARGET_LABEL = b"axisai/product-analytics/target-ref/v1"
_HEX64 = frozenset("0123456789abcdef")


class FenceRefused(RuntimeError):
    """A transition did not run (nothing changed). ``str()`` is a fixed code."""


class AuthorityUnavailable(RuntimeError):
    """The external authority could not be read or written."""


# ── keys and references ─────────────────────────────────────────────────────


def _key(label):
    secret = current_app.config.get("SECRET_KEY")
    if not secret:
        raise AuthorityUnavailable("secret_key")
    raw = secret.encode("utf-8") if isinstance(secret, str) else secret
    return hmac.new(raw, label, hashlib.sha256).digest()


def account_ref(user_id):
    """Keyed reference to an account for the external journal (never the id)."""
    return hmac.new(_key(_ACCOUNT_LABEL), f"account:{int(user_id)}".encode(),
                    hashlib.sha256).hexdigest()


def grant_ref(grant_id):
    """Keyed reference to one Model C grant for the journal (never the id)."""
    return hmac.new(_key(_ACCOUNT_LABEL), f"grant:{grant_id}".encode(),
                    hashlib.sha256).hexdigest()


def retired_subject_ref(subject):
    """Keyed reference to one retired analytics subject."""
    return hmac.new(_key(_ACCOUNT_LABEL), f"subject:{subject}".encode(),
                    hashlib.sha256).hexdigest()


def target_ref():
    """Keyed reference to the CONNECTED database target, derived from the live
    engine (dialect, host, port, database), never from a stored row."""
    url = db.engine.url
    identity = f"{url.get_backend_name()}|{url.host or ''}|{url.port or ''}|{url.database or ''}"
    return hmac.new(_key(_TARGET_LABEL), identity.encode("utf-8"), hashlib.sha256).hexdigest()


def notice_digest():
    """The approved notice digest, or None (unbound / malformed / not current)."""
    notice = APPROVED_NOTICE
    if not isinstance(notice, dict) or set(notice) != {"version", "digest", "evidence_ref"}:
        return None
    digest = notice["digest"]
    if (notice["version"] != NOTICE_VERSION or not isinstance(digest, str) or len(digest) != 64
            or not set(digest) <= _HEX64 or not isinstance(notice["evidence_ref"], str)
            or not notice["evidence_ref"].strip()):
        return None
    return digest


def approved_notice_version():
    return APPROVED_NOTICE["version"] if notice_digest() is not None else None


# ── external authority ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Checkpoint:
    seq: int
    target: str
    epoch: int
    state: str
    notice: str | None
    watermark: int


@dataclass(frozen=True)
class Restriction:
    seq: int
    kind: str
    account: str
    at: str
    grant: str | None = None
    subject: str | None = None


@dataclass(frozen=True)
class CustodyCheckpoint:
    seq: int
    floor: datetime
    compacted_at: datetime
    purge_by: datetime


@dataclass(frozen=True)
class ExternalState:
    checkpoint: Checkpoint | None
    restrictions: tuple
    max_seq: int
    custody_checkpoint: CustodyCheckpoint | None = None


def _canonical(entry):
    return json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class JournalHead:
    device: int
    inode: int
    seq: int
    mac: str


class HeadStore(Protocol):
    """Independent, rollback-protected head for one provisioned journal.

    Read must be current and must refuse a missing record. Compare-and-set
    must durably reserve the new head and its exact record atomically before
    returning True, and must never create a head.
    Provision the empty head with an empty, durable journal before binding.
    Any repair must recover the independently attested bytes and identity
    under operator custody. The application has no repair or reset path.
    """

    def read(self) -> JournalHead: ...

    def reserve(self, expected: JournalHead, replacement: JournalHead, record: bytes) -> bool: ...


# Cache the verified chain only for an unchanged file. The head is always
# fetched again under the journal lock, including after a cache hit.
_VERIFIED = {}


class FileAuthority:
    """HMAC-chained JSON-lines journal plus independently attested head.

    A gap, reorder, edit, foreign or torn line fails chain verification.
    Every read and append also requires an exact match with the independent
    head, including journal identity. Reserve the next head durably before
    appending and fsync before acknowledging. An interrupted append leaves
    an explicit mismatch, requiring independently verified recovery.
    Requires one filesystem with working shared flock semantics.
    """

    def __init__(self, path, head_store: HeadStore, controller: custody.Controller | None = None):
        self.path = path
        self._head_store = head_store
        self._controller = controller

    @staticmethod
    def _anchor(raw, key):
        entry = json.loads(raw)
        if not isinstance(entry, dict) or entry.get("kind") != "custody_checkpoint":
            return None
        mac = entry.pop("mac")
        prev = entry["prev"]
        seq = entry["seq"]
        if (not isinstance(prev, str) or len(prev) != 64 or not set(prev) <= _HEX64
                or type(seq) is not int or seq < 2
                or not hmac.compare_digest(mac, hmac.new(key, _canonical(entry),
                                                        hashlib.sha256).hexdigest())):
            raise AuthorityUnavailable("journal_chain_broken")
        checkpoint = Checkpoint(**entry["checkpoint"])
        restrictions = [Restriction(**item) for item in entry["retained"]]
        indexes = [item.seq for item in restrictions]
        floor = datetime.fromisoformat(entry["recovery_floor"])
        compacted_at = datetime.fromisoformat(entry["compacted_at"])
        purge_by = datetime.fromisoformat(entry["purge_by"])
        if (not 0 <= checkpoint.watermark < checkpoint.seq < seq
                or indexes != sorted(set(indexes)) or any(not 0 < idx < seq for idx in indexes)
                or any(at.tzinfo is not None for at in (floor, compacted_at, purge_by))):
            raise AuthorityUnavailable("journal_corrupt")
        return checkpoint, restrictions, mac, seq, CustodyCheckpoint(seq, floor, compacted_at, purge_by)

    @staticmethod
    def _apply(lines, key, checkpoint, restrictions, prev, seq):
        for raw in lines:
            try:
                entry = json.loads(raw)
            except ValueError:
                raise AuthorityUnavailable("journal_corrupt") from None
            if type(entry) is not dict or not isinstance(entry.get("mac"), str):
                raise AuthorityUnavailable("journal_corrupt")
            mac = entry.pop("mac")
            expected = hmac.new(key, _canonical(entry), hashlib.sha256).hexdigest()
            if (not hmac.compare_digest(mac, expected) or entry.get("prev") != prev
                    or entry.get("seq") != seq + 1):
                raise AuthorityUnavailable("journal_chain_broken")
            seq, prev = entry["seq"], mac
            if entry.get("kind") == "checkpoint":
                checkpoint = Checkpoint(seq, entry["target"], entry["epoch"], entry["state"],
                                        entry["notice"], entry["watermark"])
            elif entry.get("kind") == "restriction" and entry.get("type") in RESTRICTIONS:
                subject = entry.get("subject")
                if entry["type"] in ROTATIONS and (
                        not isinstance(subject, str) or len(subject) != 64
                        or not set(subject) <= _HEX64):
                    raise AuthorityUnavailable("journal_corrupt")
                restrictions.append(Restriction(seq, entry["type"], entry["account"],
                                                entry["at"], entry.get("grant"), subject))
            else:
                raise AuthorityUnavailable("journal_corrupt")
        return checkpoint, restrictions, prev, seq

    def _load(self, handle, key):
        """Verify the chain before checking the independent head."""
        info = os.fstat(handle.fileno())
        fingerprint = (info.st_dev, info.st_ino, info.st_size,
                       info.st_mtime_ns, info.st_ctime_ns, hashlib.sha256(key).digest())
        cached = _VERIFIED.get(self.path)
        if self._controller is None and cached is not None and cached[0] == fingerprint:
            tail = cached[3]
            handle.seek(info.st_size - len(tail))
            if handle.read(len(tail) + 1) == tail:
                return cached[1], cached[2]
        handle.seek(0)
        data = handle.read()
        if data and not data.endswith(b"\n"):
            raise AuthorityUnavailable("journal_torn")
        lines = data.decode("utf-8").split("\n")[:-1] if data else []
        if any(not line.strip() for line in lines):
            raise AuthorityUnavailable("journal_corrupt")
        anchor = self._anchor(lines[0], key) if lines else None
        expiry = None
        if anchor is None:
            checkpoint, restrictions, mac, seq = self._apply(lines, key, None, [], "", 0)
        else:
            checkpoint, restrictions, mac, seq, expiry = anchor
            checkpoint, restrictions, mac, seq = self._apply(
                lines[1:], key, checkpoint, restrictions, mac, seq)
        state = ExternalState(checkpoint, tuple(restrictions), seq, expiry)
        head = JournalHead(info.st_dev, info.st_ino, seq, mac)
        tail = (lines[-1] + "\n").encode("utf-8") if lines else b""
        if self._controller is None and expiry is None:
            _VERIFIED[self.path] = (fingerprint, state, head, tail)
        else:
            _VERIFIED.pop(self.path, None)
        return state, head

    def _verified(self, handle, key):
        state, actual = self._load(handle, key)
        try:
            expected = self._head_store.read()
        except Exception:
            raise AuthorityUnavailable("journal_head_unavailable") from None
        info = os.stat(self.path)
        if (not isinstance(expected, JournalHead) or expected != actual
                or (info.st_dev, info.st_ino) != (actual.device, actual.inode)):
            raise AuthorityUnavailable("journal_head_mismatch")
        return state, actual

    @staticmethod
    def _recorded_at(item):
        return datetime.fromisoformat(item.at.removesuffix("Z"))

    def _evidence(self, state, head):
        try:
            evidence = self._controller.evidence(head)
            now = custody.utcnow()
            anchor = state.custody_checkpoint
            if (not isinstance(evidence, custody.Evidence)
                    or evidence.head != head
                    or not now - custody.MAX_EVIDENCE_AGE <= evidence.observed_at <= now
                    or not evidence.observed_at - custody.RESTORE_TAIL
                    <= evidence.recovery_floor <= evidence.observed_at
                    or type(evidence.covered_through) is not int
                    or not 0 <= evidence.covered_through <= state.max_seq
                    or (anchor is not None and evidence.recovery_floor < anchor.floor)):
                raise AuthorityUnavailable("custody_evidence_invalid")
            if anchor is not None:
                if (evidence.purge_seq != anchor.seq or evidence.purged_at is None
                        or not anchor.compacted_at <= evidence.purged_at <= min(now, anchor.purge_by)):
                    raise AuthorityUnavailable("custody_purge_unverified")
            return evidence, now
        except AuthorityUnavailable:
            raise
        except Exception:
            raise AuthorityUnavailable("custody_evidence_unavailable") from None

    def _check_custody(self, state, head):
        if self._controller is None:
            if state.custody_checkpoint is not None:
                raise AuthorityUnavailable("custody_unbound")
            return None, custody.utcnow()
        evidence, now = self._evidence(state, head)
        if any(self._recorded_at(item) + custody.REFERENCE_CEILING <= now
               for item in state.restrictions):
            raise AuthorityUnavailable("custody_reference_overdue")
        return evidence, now

    def _read_for_close(self):
        """Verify only continuity so an external close still works during custody faults."""
        try:
            with open(self.path, "rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_SH)
                state, _head = self._verified(handle, _key(_JOURNAL_LABEL))
                return state
        except (OSError, KeyError, TypeError, ValueError):
            raise AuthorityUnavailable("journal_unreadable") from None

    def read(self, *, target=None, opening=False):
        key = _key(_JOURNAL_LABEL)
        try:
            with open(self.path, "rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_SH)
                state, head = self._verified(handle, key)
                evidence, now = self._check_custody(state, head)
                if target is not None:
                    self._check_target(target, evidence, now, opening)
                return state
        except AuthorityUnavailable:
            _VERIFIED.pop(self.path, None)
            raise
        except (OSError, KeyError, TypeError, ValueError):
            _VERIFIED.pop(self.path, None)
            raise AuthorityUnavailable("journal_unreadable") from None

    def _check_target(self, target, evidence, now, opening):
        if evidence is None:
            return
        try:
            safe = self._controller.target_safe(target, floor=evidence.recovery_floor,
                                                now=now, opening=opening)
        except Exception:
            safe = False
        if safe is not True:
            raise AuthorityUnavailable("recovery_target_unverified")

    def _commit(self, handle, key, head, body, *, replace=False):
        entry = {**body, "seq": head.seq + 1, "prev": head.mac}
        entry["mac"] = hmac.new(key, _canonical(entry), hashlib.sha256).hexdigest()
        next_head = JournalHead(head.device, head.inode, entry["seq"], entry["mac"])
        record = _canonical(entry) + b"\n"
        try:
            reserved = self._head_store.reserve(head, next_head, record)
        except Exception:
            raise AuthorityUnavailable("journal_head_unavailable") from None
        if reserved is not True:
            raise AuthorityUnavailable("journal_head_moved")
        # A replacement is the complete journal image, reserved before writing.
        # Keep the existing inode/flock for both readers and concurrent writers.
        handle.seek(0, os.SEEK_SET if replace else os.SEEK_END)
        handle.write(record)
        if replace:
            handle.truncate()
        handle.flush()
        os.fsync(handle.fileno())
        self._verified(handle, key)
        return entry["seq"]

    def _append(self, body, guard=None):
        key = _key(_JOURNAL_LABEL)
        try:
            with open(self.path, "r+b") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                state, head = self._verified(handle, key)
                now = custody.utcnow()
                if body["kind"] == "restriction":
                    # Restrictions keep recording during a custody incident if
                    # journal/head continuity is still readable. Never persist
                    # against an unreadable or downgraded checkpoint.
                    if self._controller is None and state.custody_checkpoint is not None:
                        raise AuthorityUnavailable("custody_unbound")
                    if self._controller is not None and datetime.fromisoformat(
                            body["at"].removesuffix("Z")) > now:
                        raise AuthorityUnavailable("custody_reference_time_invalid")
                elif self._controller is None and state.custody_checkpoint is not None:
                    raise AuthorityUnavailable("custody_unbound")
                elif body["state"] != CLOSED:
                    evidence, now = self._check_custody(state, head)
                    self._check_target(body["target"], evidence, now, body["state"] == OPEN)
                if guard is not None:
                    guard(state)
                return self._commit(handle, key, head, body)
        except (FenceRefused, AuthorityUnavailable):
            _VERIFIED.pop(self.path, None)
            raise
        except (OSError, KeyError, TypeError, ValueError):
            _VERIFIED.pop(self.path, None)
            raise AuthorityUnavailable("journal_unwritable") from None

    def compact(self):
        """Replace an attested chain; only independently covered decisions may expire.

        An open/reconciled target also requires the analytics replay watermark.
        While closed, the controller's verified committed-state coverage can
        retire references without reopening or quarantining the live database.
        """
        if self._controller is None:
            raise FenceRefused("custody_unbound")
        key = _key(_JOURNAL_LABEL)
        try:
            with open(self.path, "r+b") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                state, head = self._verified(handle, key)
                evidence, now = self._evidence(state, head)
                if state.checkpoint is None:
                    raise FenceRefused("no_external_checkpoint")
                limit = evidence.covered_through
                if state.checkpoint.state != CLOSED:
                    limit = min(limit, state.checkpoint.watermark)
                retired, retained = [], []
                for item in state.restrictions:
                    age = now - self._recorded_at(item)
                    (retired if item.seq <= limit and age >= custody.COMPACT_AFTER
                     else retained).append(item)
                if not retired:
                    return {"retired": 0}
                purge_by = min(self._recorded_at(item) for item in retired) + custody.REFERENCE_CEILING
                seq = self._commit(handle, key, head, {
                    "kind": "custody_checkpoint",
                    "checkpoint": asdict(state.checkpoint),
                    "retained": [asdict(item) for item in retained],
                    "recovery_floor": evidence.recovery_floor.isoformat(),
                    "compacted_at": now.isoformat(),
                    "purge_by": purge_by.isoformat(),
                }, replace=True)
                return {"retired": len(retired), "checkpoint_seq": seq,
                        "purge_by": purge_by.isoformat() + "Z",
                        "deadline_breached": purge_by <= now}
        except (OSError, KeyError, TypeError, ValueError):
            raise AuthorityUnavailable("journal_unwritable") from None

    def reserve_recovery(self, point):
        """Consume one exact approval before issuing its isolated restore."""
        if self._controller is None:
            raise FenceRefused("custody_unbound")
        key = _key(_JOURNAL_LABEL)
        try:
            with open(self.path, "rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                state, head = self._verified(handle, key)
                evidence, now = self._check_custody(state, head)
                checkpoint = state.checkpoint
                if checkpoint is None or checkpoint.state != CLOSED:
                    raise FenceRefused("recovery_not_closed")
                if (not isinstance(point, custody.RecoveryPoint)
                        or not evidence.recovery_floor <= point.content_at <= now):
                    raise FenceRefused("recovery_point_ineligible")
                until = min(point.inherited_deadline, point.content_at + custody.RESTORE_TAIL,
                            now + custody.QUARANTINE_LIMIT)
                if until <= now:
                    raise FenceRefused("recovery_deadline_elapsed")
                try:
                    consumed = self._controller.consume(point, epoch=checkpoint.epoch, until=until)
                except Exception:
                    raise AuthorityUnavailable("recovery_approval_uncertain") from None
                if consumed is not True:
                    raise FenceRefused("recovery_approval_refused")
                if custody.utcnow() >= until:
                    raise FenceRefused("recovery_deadline_elapsed")
                return until
        except (OSError, KeyError, TypeError, ValueError):
            raise AuthorityUnavailable("recovery_authority_unavailable") from None

    def append_restriction(self, kind, account, at, grant=None, *, subject=None):
        """Persist a decision with microsecond precision and keyed references."""
        if kind not in RESTRICTIONS:
            raise ValueError("restriction kind")
        body = {"kind": "restriction", "type": kind, "account": account,
                "at": at.isoformat(timespec="microseconds") + "Z"}
        if grant is not None:
            body["grant"] = grant
        if subject is not None:
            body["subject"] = subject
        return self._append(body)

    def append_checkpoint(self, *, expect_epoch, target, epoch, state, notice, watermark):
        """Compare-and-append: refused unless the latest checkpoint's epoch is
        ``expect_epoch`` (None = no checkpoint yet)."""
        def guard(current):
            have = current.checkpoint.epoch if current.checkpoint is not None else None
            if have != expect_epoch:
                raise FenceRefused("external_epoch_moved")
            if watermark > current.max_seq:
                raise FenceRefused("watermark_ahead")
        return self._append({"kind": "checkpoint", "target": target, "epoch": epoch,
                             "state": state, "notice": notice, "watermark": watermark},
                            guard)


def _custody_bound():
    return CUSTODY_CONTROLLER is not None


def authority():
    """The bound external authority, or None (fence closed everywhere)."""
    path = EXTERNAL_AUTHORITY_PATH
    if HEAD_STORE is None or not isinstance(path, str) or not os.path.isabs(path):
        return None
    return FileAuthority(path, HEAD_STORE, CUSTODY_CONTROLLER)


# ── database control row ────────────────────────────────────────────────────


def _row_mac(row):
    body = {"id": row.id, "target": row.target_ref, "epoch": row.epoch, "state": row.state,
            "notice": row.notice_digest, "watermark": row.watermark, "reason": row.reason}
    return hmac.new(_key(_CONTROL_LABEL), _canonical(body), hashlib.sha256).hexdigest()


def _control(*, lock=None):
    query = ProductAnalyticsFence.query.filter_by(id=SINGLETON).populate_existing()
    if lock == "share":
        query = query.with_for_update(read=True)
    elif lock == "update":
        query = query.with_for_update()
    return query.one_or_none()


def _write_control(row, *, target, epoch, state, notice, watermark, reason, now):
    if row is None:
        row = ProductAnalyticsFence(id=SINGLETON)
        db.session.add(row)
    row.target_ref, row.epoch, row.state = target, epoch, state
    row.notice_digest, row.watermark, row.reason = notice, watermark, reason
    row.updated_at = now
    row.mac = _row_mac(row)
    return row


# ── the decision ────────────────────────────────────────────────────────────


def status(*, lock=False, pending_ok=False, with_open_epoch=False):
    """``OPEN`` or a fixed refusal code. Reads both records every time (the
    journal's verified prefix is reused, never a decision). ``lock`` takes the
    control row FOR SHARE (serialises against transitions for the caller's
    transaction). ``with_open_epoch`` returns the validated epoch instead of
    ``OPEN`` so a report can reject results from an earlier epoch. Never raises.

    Any journaled restriction after the control row's watermark closes the
    fence (``restrictions_pending``) until ``advance`` replays it into THIS
    database and moves both records (review P1-1): a copy restored from before
    a withdrawal, objection, deletion or rotation remains closed until
    replay. Only ``advance`` itself evaluates with ``pending_ok``."""
    bound = authority()
    if bound is None:
        return "authority_unbound"
    if not _custody_bound():
        return "custody_unbound"
    try:
        # The control row (and its lock) FIRST, then the journal: a caller that
        # waited on a transition reads the journal that transition wrote.
        with db.session.begin_nested():
            row = _control(lock="share" if lock else None)
            here = target_ref()
    except (SQLAlchemyError, AuthorityUnavailable):
        return "control_unreadable"
    try:
        external = bound.read(target=here, opening=True)
    except AuthorityUnavailable:
        return "authority_unavailable"
    checkpoint = external.checkpoint
    if checkpoint is None:
        return "no_external_checkpoint"
    if row is None:
        return "no_control_record"
    try:
        if not hmac.compare_digest(row.mac or "", _row_mac(row)):
            return "control_record_invalid"
    except AuthorityUnavailable:
        return "control_unreadable"
    if row.target_ref != here or checkpoint.target != here:
        return "target_mismatch"
    if row.epoch != checkpoint.epoch:
        return "epoch_mismatch"
    if external.max_seq < row.watermark or checkpoint.watermark != row.watermark:
        return "journal_truncated"
    if row.state != OPEN or checkpoint.state != OPEN:
        return "closed"
    approved = notice_digest()
    if approved is None:
        return "notice_unapproved"
    if row.notice_digest != approved or checkpoint.notice != approved:
        return "notice_mismatch"
    if not pending_ok and any(item.seq > row.watermark for item in external.restrictions):
        return "restrictions_pending"
    return row.epoch if with_open_epoch else OPEN


def capture_refusal(*, lock=False):
    """None when capture may run now, else a fixed code (flag first: no read)."""
    if not product_analytics.enabled():
        return "flag_off"
    state = status(lock=lock)
    return None if state == OPEN else state


def grant_current(row, at):
    """A Model C grant may capture an event at ``at`` only under the approved
    notice and never before its subject was issued (no retroactive capture)."""
    version = approved_notice_version()
    return (version is not None and row is not None and row.notice_version == version
            and row.subject_issued_at is not None and isinstance(at, datetime)
            and at >= row.subject_issued_at)


def account_denied(user_id):
    """True when the external journal holds an account deletion for this
    account (a resurrected deleted account stays closed), or the journal is
    unreadable (fail closed). False only when proven absent."""
    bound = authority()
    if bound is None:
        return True
    try:
        ref = account_ref(user_id)
        return any(item.kind == "account_deleted" and item.account == ref
                   for item in bound.read().restrictions)
    except AuthorityUnavailable:
        return True


def grant_refusal(user_id, *, lock=False):
    """None when a NEW Model C grant may be recorded, else a fixed code.
    ``lock`` holds the control row FOR SHARE for the caller's transaction, so
    a close/reconcile/advance cannot interleave with the grant (review P3-2;
    lock order fence -> consent)."""
    state = status(lock=lock)
    if state != OPEN:
        return state
    if account_denied(user_id):
        return "account_denied"
    return None


# ── restrictive decisions: always recorded, never blocked ───────────────────


def journal_restriction(kind, user_id, now, *, grant_id=None):
    """Record a restrictive decision in the external journal BEFORE the
    caller commits it. Never raises and never blocks the restriction.

    Unbound authority: nothing can ever open, so there is nothing to record.
    Bound but failing: the fence is closed locally (NOWAIT savepoint) so the
    target cannot reopen without an operator reconciliation."""
    bound = authority()
    if bound is None:
        return False
    try:
        bound.append_restriction(kind, account_ref(user_id), now,
                                 grant_ref(grant_id) if grant_id else None)
        return True
    except Exception as error:   # never block a restriction
        current_app.logger.error("product_analytics event=fence_journal_failed kind=%s "
                                 "error_type=%s", kind, type(error).__name__)
        _close_locally("journal_unavailable", now)
        return False


def lock_rotations():
    """Serialize bound retention with replay using the existing lock order."""
    if authority() is not None:
        _control(lock="update")


def journal_rotation(kind, row, now):
    """Write ahead of retirement. Failure aborts the rotation transaction."""
    bound = authority()
    if bound is not None:
        bound.append_restriction(kind, account_ref(row.user_id), now,
                                 subject=retired_subject_ref(row.subject))


def _close_locally(reason, now):
    try:
        with db.session.begin_nested():
            query = ProductAnalyticsFence.query.filter_by(id=SINGLETON).populate_existing()
            if db.session.get_bind().dialect.name == "postgresql":
                query = query.with_for_update(nowait=True)
            row = query.one_or_none()
            if row is not None and row.state != CLOSED:
                _write_control(row, target=row.target_ref, epoch=row.epoch, state=CLOSED,
                               notice=None, watermark=row.watermark, reason=reason, now=now)
    except Exception as error:
        current_app.logger.error("product_analytics event=fence_local_close_failed "
                                 "error_type=%s", type(error).__name__)


# ── replay (shared by advance and post-restore reconciliation) ──────────────


def _refs_for(accounts):
    """Map keyed account references back to existing user ids (one bounded
    pass over account ids; only for refs that need replay)."""
    wanted = set(accounts)
    found = {}
    if not wanted:
        return found
    for (user_id,) in db.session.query(User.id).order_by(User.id).yield_per(1000):
        ref = account_ref(user_id)
        if ref in wanted:
            found[ref] = user_id
    return found


def _replay(restrictions, now):
    """Apply restrictive decisions idempotently (caller holds the fence row
    lock and commits). Denial always wins; nothing here can grant."""
    from app.services.product_analytics import consent, preference
    stats = {"withdrawals_applied": 0, "objections_applied": 0,
             "deleted_accounts_objected": 0, "deleted_accounts_withdrawn": 0,
             "rotations_applied": 0, "l_rotations_applied": 0,
             "restrictions_seen": len(restrictions)}
    users = _refs_for(item.account for item in restrictions)
    for item in restrictions:
        user_id = users.get(item.account)
        if user_id is None:
            continue      # account absent here: nothing to restrict
        at = datetime.fromisoformat(item.at.rstrip("Z"))   # microseconds (P2-1)
        if item.kind == "l_rotated":
            pref = preference.current(user_id, lock=True)
            if preference.subject_live(pref) and retired_subject_ref(pref.subject) == item.subject:
                preference.retire_subject(pref, "rotated", now)
                stats["l_rotations_applied"] += 1
        if item.kind == "rotated":
            row = consent.current(user_id, lock=True)
            if (row is not None and row.status == consent.GRANTED and row.subject
                    and retired_subject_ref(row.subject) == item.subject):
                consent.rotate_locked(row, max(now, at))
                stats["rotations_applied"] += 1
        if item.kind in ("objected", "account_deleted"):
            pref = preference.current(user_id, lock=True)
            if pref is None:
                pref = ProductAnalyticsPreference(user_id=user_id, revision=0, updated_at=now,
                                                  generation=0)
                db.session.add(pref)
            if pref.objected_at is None or pref.subject_issued_at is not None:
                if preference._object(pref, now):
                    pref.revision = (pref.revision or 0) + 1
                    pref.updated_at = now
                stats["objections_applied" if item.kind == "objected"
                      else "deleted_accounts_objected"] += 1
        if item.kind in ("withdrawn", "account_deleted"):
            row = (ProductAnalyticsConsent.query.filter_by(user_id=user_id)
                   .populate_existing().with_for_update().one_or_none())
            live = row is not None and (row.status == consent.GRANTED or row.subject is not None)
            # The withdrawn grant is still live if it is the SAME grant (keyed
            # reference) or was given no later than the withdrawal; rotation
            # moves ``subject_issued_at`` but never ``granted_at``/``grant_id``,
            # so it can never hide a lost withdrawal (review P2-1). Only a
            # fresh grant AFTER the withdrawal survives.
            same_grant = (item.grant is not None and row is not None and row.grant_id
                          and grant_ref(row.grant_id) == item.grant)
            if live and (item.kind == "account_deleted" or same_grant
                         or row.granted_at is None or row.granted_at <= at):
                consent.withdraw_locked(row, now)
                stats["withdrawals_applied" if item.kind == "withdrawn"
                      else "deleted_accounts_withdrawn"] += 1
    return stats


# ── transitions (operator CLI and the worker pass) ──────────────────────────


def _require_authority(*, target=None, opening=False, for_close=False):
    bound = authority()
    if bound is None:
        raise FenceRefused("authority_unbound")
    try:
        state = bound._read_for_close() if for_close else bound.read(target=target, opening=opening)
        return bound, state
    except AuthorityUnavailable:
        raise FenceRefused("authority_unavailable") from None


def close(reason="operator_close", *, now=None):
    """Close capture, grants and reports on EVERY process at once: the external
    epoch moves first (any copy, including this database, now disagrees), then
    the control row follows. Idempotent; always allowed."""
    now = now or datetime.utcnow()
    try:
        row = _control(lock="update")       # serialise transitions, THEN read
        try:
            bound, external = _require_authority(for_close=True)
            current = external.checkpoint
            epoch = (current.epoch + 1) if current is not None else 1
            watermark = current.watermark if current is not None else 0
            target = target_ref()
            bound.append_checkpoint(expect_epoch=current.epoch if current else None,
                                    target=target, epoch=epoch, state=CLOSED, notice=None,
                                    watermark=watermark)
        except (FenceRefused, AuthorityUnavailable) as failure:
            # Review P2-3: the external record cannot move, so close THIS
            # database at least (the records then disagree: closed), and tell
            # the operator. Nothing is ever left open by a failed close.
            if row is not None:
                _write_control(row, target=row.target_ref, epoch=row.epoch, state=CLOSED,
                               notice=None, watermark=row.watermark,
                               reason="closed_locally", now=now)
                db.session.commit()
            raise FenceRefused(f"closed_locally_{failure}"[:40]) from None
        _write_control(row, target=target, epoch=epoch, state=CLOSED, notice=None,
                       watermark=watermark, reason=reason[:32], now=now)
        db.session.commit()
        return {"state": CLOSED, "epoch": epoch}
    except FenceRefused:
        raise
    except Exception:
        db.session.rollback()
        raise


def reconcile(*, confirm, now=None):
    """Restored (or any closed) target -> ``reconciled``. Refused while capture
    is ON. Closes first (new epoch), runs the existing quarantine (every stored
    event and outbox row deleted, restored grants withdrawn, restored Model L
    subjects retired and notices cleared), replays EVERY journaled restriction
    (objections and deleted accounts become durable denials here; withdrawals
    are applied), verifies an empty history, then records ``reconciled`` with
    the journal watermark. Never opens anything."""
    from app.services.product_analytics import restore
    now = now or datetime.utcnow()
    if confirm != restore.CONFIRMATION:
        raise FenceRefused("confirmation_missing")
    if product_analytics.enabled():
        raise FenceRefused("capture_enabled")
    close("reconcile_started", now=now)
    _require_authority(target=target_ref())
    stats = restore.quarantine_restored_database(confirm=confirm, now=now)
    try:
        row = _control(lock="update")
        bound, external = _require_authority(target=target_ref())
        if row is None or row.state != CLOSED or external.checkpoint is None \
                or row.epoch != external.checkpoint.epoch:
            raise FenceRefused("fence_moved")
        stats.update(_replay(external.restrictions, now))
        db.session.flush()
        residual = {
            "events": db.session.execute(
                text("SELECT count(*) FROM product_analytics_event")).scalar(),
            "outbox": db.session.execute(
                text("SELECT count(*) FROM product_analytics_outbox")).scalar(),
            "granted": ProductAnalyticsConsent.query.filter(
                ProductAnalyticsConsent.status == "granted").count(),
        }
        if any(residual.values()):
            raise FenceRefused("history_not_empty")
        epoch = row.epoch + 1
        bound.append_checkpoint(expect_epoch=row.epoch, target=row.target_ref, epoch=epoch,
                                state=RECONCILED, notice=None, watermark=external.max_seq)
        _write_control(row, target=row.target_ref, epoch=epoch, state=RECONCILED, notice=None,
                       watermark=external.max_seq, reason="reconciled", now=now)
        db.session.commit()
        return {**stats, "state": RECONCILED, "epoch": epoch, "watermark": external.max_seq,
                "residual": residual}
    except Exception:
        db.session.rollback()
        raise


def open_target(*, evidence_ref, policy, now=None):
    """``reconciled`` -> ``open``. A SEPARATE founder GO. Refused unless the
    authority, the approved notice and a verified finite all-copy retention
    (``settings.first_party_bounded``) are all bound, and the target is
    reconciled at the current epoch with no restriction after its watermark."""
    from app.services.product_analytics import settings
    now = now or datetime.utcnow()
    if not isinstance(evidence_ref, str) or not evidence_ref.strip():
        raise FenceRefused("evidence_missing")
    digest = notice_digest()
    if digest is None:
        raise FenceRefused("notice_unapproved")
    if not settings.first_party_bounded(policy):
        raise FenceRefused("retention_unbounded")
    if not _custody_bound():
        raise FenceRefused("custody_unbound")
    try:
        row = _control(lock="update")
        bound, external = _require_authority(target=target_ref(), opening=True)
        current = external.checkpoint
        if (row is None or current is None or row.state != RECONCILED
                or current.state != RECONCILED or row.epoch != current.epoch
                or row.target_ref != target_ref() or current.target != row.target_ref
                or row.mac != _row_mac(row)):
            raise FenceRefused("not_reconciled")
        if external.max_seq != row.watermark and any(
                item.seq > row.watermark for item in external.restrictions):
            raise FenceRefused("restrictions_unreconciled")
        epoch = row.epoch + 1
        bound.append_checkpoint(expect_epoch=row.epoch, target=row.target_ref, epoch=epoch,
                                state=OPEN, notice=digest, watermark=external.max_seq)
        _write_control(row, target=row.target_ref, epoch=epoch, state=OPEN, notice=digest,
                       watermark=external.max_seq, reason="opened", now=now)
        db.session.commit()
        return {"state": OPEN, "epoch": epoch}
    except Exception:
        db.session.rollback()
        raise


def advance(*, now=None):
    """Worker pass (and the reconcile of an in-place restore): replay every
    restriction journaled after the watermark into THIS database (deny-wins,
    idempotent), then move the epoch and watermark forward on BOTH records.
    Nothing pending: no append (the journal grows with decisions, not time).
    Runs only on an otherwise OPEN fence (target, epoch, MAC, notice all
    agree). Returns stats; never opens a closed fence. A failure after the
    external append leaves the records disagreeing (closed) until an
    operator reconciles: fail closed, never auto-healed."""
    now = now or datetime.utcnow()
    try:
        row = _control(lock="update")
        bound, external = _require_authority()
        if status(pending_ok=True) != OPEN:
            db.session.rollback()
            return {"advanced": False}
        pending = tuple(item for item in external.restrictions if item.seq > row.watermark)
        if not pending:
            db.session.rollback()
            return {"advanced": False, "pending": 0}
        stats = _replay(pending, now)
        epoch = row.epoch + 1
        bound.append_checkpoint(expect_epoch=row.epoch, target=row.target_ref, epoch=epoch,
                                state=OPEN, notice=row.notice_digest, watermark=external.max_seq)
        _write_control(row, target=row.target_ref, epoch=epoch, state=OPEN,
                       notice=row.notice_digest, watermark=external.max_seq, reason="advanced",
                       now=now)
        db.session.commit()
        return {"advanced": True, "epoch": epoch, **stats}
    except Exception:
        db.session.rollback()
        raise


def describe():
    """Operator readback: codes and counters only (no keys, refs or digests)."""
    row = _control()
    bound = authority()
    external = None
    if bound is not None:
        try:
            external = bound.read()
        except AuthorityUnavailable:
            external = None
    return {
        "status": status(),
        "authority": "unbound" if bound is None else ("unavailable" if external is None
                                                      else "bound"),
        "control": None if row is None else {"state": row.state, "epoch": row.epoch,
                                             "watermark": row.watermark, "reason": row.reason},
        "external": None if external is None or external.checkpoint is None else {
            "state": external.checkpoint.state, "epoch": external.checkpoint.epoch,
            "watermark": external.checkpoint.watermark, "restrictions": len(external.restrictions),
            "max_seq": external.max_seq},
        "notice": "approved" if notice_digest() is not None else "unapproved",
    }
