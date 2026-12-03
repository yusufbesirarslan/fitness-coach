"""Policy-derived custody controller for the analytics fence (INACTIVE).

Launch MVP (#547 IMPLEMENTATION-02 FD-1/FD-4/FD-5). Implements
``custody.Controller`` without a separate verifier service:

* Evidence comes from the copy-inventory receipt that the backup-lifecycle job
  (``scripts/analytics_backup_inventory.py``, GitHub OIDC role) writes to one
  SSM parameter. The receipt lists every RDS recovery route it found for the
  bound instances; ANY unknown route (export, share, cross-region copy, AWS
  Backup, unclassified snapshot) or a receipt older than ``RECEIPT_MAX_AGE``
  refuses evidence, which closes capture/grants/reports (fail closed;
  withdrawal and erasure keep working).
* ``recovery_floor`` = the content time of the oldest ANALYTICS-BEARING copy:
  a copy whose content time is at or after ``capture_epoch`` (the bound
  activation instant); a PITR route bears content from max(earliest
  restorable, epoch); a copy's content time is its ORIGINAL snapshot time.
  Any export after the epoch and any copy in another region is an unknown
  route (the lifecycle job reads every region). Copies whose content predates it (the eight protected
  historical snapshots, every pre-activation predeploy snapshot) are excluded
  by evidence: the fence was never open before that instant, so they hold no
  analytics rows. A floor older than ``custody.RESTORE_TAIL`` is rejected by
  the fence (``custody_evidence_invalid``): the backup bound is enforced live.
* ``covered_through`` = the longest journal prefix whose restrictions were
  all recorded before the floor (every restorable copy already contains them).
  Computed from the independently held head-store records, never the journal
  file, so it can run under the journal lock.
* Purge: after a compaction, the superseded head-store records are deleted and
  attested (``purge_seq`` / ``purged_at``).
* ``consume`` approves NO isolated recovery: analytics never gets a recovery
  shortcut; the production restore runbook is unchanged and every restore
  closes the fence and reopens only through quarantine + replay.
* ``target_safe`` attests only the bound live target reference.
"""
import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.services.product_analytics import custody

RECEIPT_MAX_AGE = timedelta(hours=36)
#: The receipt changes at most a few times a day; re-read it at most this
#: often (status() runs on every capture decision). Validation is per call.
RECEIPT_CACHE = timedelta(seconds=60)
RECEIPT_KEYS = {"schema", "observed_at", "capture_epoch", "account", "region", "instances",
                "routes", "unknown_routes", "protected_excluded"}
ROUTE_KEYS = {"kind", "id", "content_at"}
ROUTE_KINDS = frozenset({"automated_pitr", "automated_snapshot", "manual_snapshot"})


class EvidenceRefused(RuntimeError):
    pass


@dataclass(frozen=True)
class Receipt:
    observed_at: datetime
    oldest_bearing: datetime | None
    bearing: int


def parse_receipt(raw, *, account, region, instances, capture_epoch, protected):
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise EvidenceRefused("receipt_unreadable") from None
    if type(data) is not dict or set(data) != RECEIPT_KEYS or data["schema"] != 1:
        raise EvidenceRefused("receipt_shape")
    if (data["account"] != account or data["region"] != region
            or sorted(data["instances"]) != sorted(instances)):
        raise EvidenceRefused("receipt_scope")
    if type(data["unknown_routes"]) is not int or data["unknown_routes"] != 0:
        raise EvidenceRefused("receipt_unknown_routes")
    # One epoch only: the lifecycle job's epoch must be the bound one, or a
    # drifted variable could hide routes or make rollback points deletable.
    if _naive(data["capture_epoch"]) != capture_epoch.replace(microsecond=0):
        raise EvidenceRefused("receipt_epoch_mismatch")
    if sorted(data["protected_excluded"]) != sorted(protected):
        raise EvidenceRefused("receipt_protected_mismatch")
    observed = _naive(data["observed_at"])
    oldest, bearing = None, 0
    for route in data["routes"]:
        if type(route) is not dict or set(route) != ROUTE_KEYS or route["kind"] not in ROUTE_KINDS:
            raise EvidenceRefused("receipt_route")
        if route["id"] in protected:
            raise EvidenceRefused("receipt_protected_listed")
        content = _naive(route["content_at"])
        if content > observed:
            raise EvidenceRefused("receipt_route_time")
        if route["kind"] == "automated_pitr":
            # A PITR route restores ANY point from its earliest restorable time
            # to now: it bears analytics content from the epoch on.
            content = max(content, capture_epoch)
        if content >= capture_epoch:
            bearing += 1
            oldest = content if oldest is None else min(oldest, content)
    return Receipt(observed, oldest, bearing)


def _naive(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise EvidenceRefused("receipt_time")
    try:
        return datetime.fromisoformat(value[:-1])
    except ValueError:
        raise EvidenceRefused("receipt_time") from None


def _restriction_times(records):
    """[(seq, at|None)] from raw head-store records; at=None for non-restrictions.
    A custody checkpoint contributes its retained restrictions."""
    out = []
    for seq, raw in records:
        entry = json.loads(raw)
        if entry.get("kind") == "custody_checkpoint":
            out = [(item["seq"], _naive(item["at"])) for item in entry["retained"]]
            out.append((seq, None))
        elif entry.get("kind") == "restriction":
            out.append((seq, _naive(entry["at"])))
        else:
            out.append((seq, None))
    return sorted(out)


class PolicyCustodyController:
    def __init__(self, *, head_store, read_receipt, account, region, instances, capture_epoch,
                 protected, live_target, clock=custody.utcnow):
        self._heads = head_store
        self._read_receipt = read_receipt
        self._scope = dict(account=account, region=region, instances=tuple(instances),
                           capture_epoch=capture_epoch, protected=frozenset(protected))
        self._live_target = live_target
        self._clock = clock
        self._covered = {}
        self._cached_receipt = None
        self._held = {}
        self._held_records = (None, [])

    def _receipt(self, now):
        cached = self._cached_receipt
        if cached is None or not cached[0] <= now < cached[0] + RECEIPT_CACHE:
            cached = (now, parse_receipt(self._read_receipt(), **self._scope))
            self._cached_receipt = cached
        receipt = cached[1]
        if not now - RECEIPT_MAX_AGE <= receipt.observed_at <= now:
            self._cached_receipt = None
            raise EvidenceRefused("receipt_stale")
        return receipt

    def _records(self, head):
        key = (head.seq, head.mac)
        if self._held_records[0] != key:
            self._held_records = (key, self._heads.records(through=head.seq))
        return self._held_records[1]

    def _anchor(self, head):
        """(custody checkpoint seq or None, stale records present, recorded
        purge time) for this exact head; the head store is re-read only when
        the head moved."""
        key = (head.seq, head.mac)
        if key not in self._held:
            held = self._records(head)
            anchor = next((seq for seq, raw in reversed(held)
                           if json.loads(raw).get("kind") == "custody_checkpoint"), None)
            stale = anchor is not None and any(seq < anchor for seq, _ in held)
            purged = self._heads.purge_receipt(anchor) if anchor is not None else None
            self._held = {key: (anchor, stale, purged)}
        return self._held[key]

    def _coverage(self, head, floor):
        key = (head.seq, head.mac, floor)
        if key not in self._covered:
            covered = 0
            for seq, at in _restriction_times(self._records(head)):
                if at is not None and at >= floor:
                    break
                covered = seq
            self._covered = {key: covered}
        return self._covered[key]

    def evidence(self, head):
        now = self._clock()
        receipt = self._receipt(now)
        # The oldest analytics-bearing content any route can restore; with no
        # bearing route nothing older than the observation is recoverable.
        floor = min(receipt.oldest_bearing or receipt.observed_at, now)
        purge_seq, purged_at = 0, None
        anchor, stale, purged_at = self._anchor(head)
        if anchor is not None:
            if purged_at is None or stale:
                purged_at = self._heads.purge_through(anchor, self._clock())
                self._held = {(head.seq, head.mac): (anchor, False, purged_at)}
                self._held_records = (None, [])
            purge_seq = anchor
        return custody.Evidence(head=head, observed_at=now, recovery_floor=floor,
                                covered_through=self._coverage(head, floor),
                                purge_seq=purge_seq, purged_at=purged_at)

    def consume(self, point, *, epoch, until):
        return False        # no isolated analytics recovery route is approved

    def target_safe(self, target, *, floor, now, opening):
        return isinstance(self._live_target, str) and target == self._live_target
