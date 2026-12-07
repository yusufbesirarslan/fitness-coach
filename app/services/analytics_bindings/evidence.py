"""Statutory erasure evidence and hold authority outside the DB rollback boundary.

Launch MVP (#547 IMPLEMENTATION-02 FD-9), INACTIVE until ``SINK`` is bound by
the launch switch. Reuses the existing sealed ``deletion_audit.export`` and
the app's existing encrypted S3 bucket (one dedicated prefix).

* What is exported: terminal analytics erasure receipts (keyed subject
  reference, reason, status, outcome, times; never the pseudonym or an
  account id), the sealed account deletion records exactly as
  ``account-deletion-audit-export`` prints them, and a snapshot of every
  active legal hold (keyed account reference, categories, matter digest,
  review time). Nothing else.
* When: within one worker pass after any new terminal receipt or deletion
  record (post-deletion export), and at least once per day (catch-up, which
  also re-attests continuity and the hold snapshot).
* Continuity: each export object carries ``seq``, the previous object's
  ``digest`` and a completion-time watermark; the next export verifies the
  latest object first and re-reads one day behind the watermark, so late or
  out-of-order commits are never skipped. No database id is a cursor (a
  restore can rewind ids and receipt retention can purge them), so a
  restored or purged database never stalls the export.
* Retention: records keep ``retain_until`` = completion + 3 years (the
  statutory minimum, as ``deletion_audit``). An export object is purged only
  after every record in it expired AND no legal hold is active; a hold
  freezes all purging. Objects are written with ``If-None-Match: *`` (never
  overwritten) and SSE.
"""
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.extensions import db

PREFIX = "statutory-evidence/v1/"
RECORD_YEARS = 3
EMPTY_RETENTION = timedelta(days=30)
DAILY = timedelta(days=1)
#: Re-read window behind the watermark (late / out-of-order commits).
OVERLAP = timedelta(days=1)
#: Bound by ``launch.apply`` (an ``S3EvidenceSink``); None = nothing exported.
SINK = None
_state = {"last_run": None}


class EvidenceRefused(RuntimeError):
    pass


def _iso(value):
    return value.isoformat(timespec="seconds") if value else None


def _retain(completed):
    try:
        return completed.replace(year=completed.year + RECORD_YEARS)
    except ValueError:
        return completed.replace(year=completed.year + RECORD_YEARS, month=3, day=1)


def _canonical(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest_of(body):
    return hashlib.sha256(_canonical(body)).hexdigest()


@dataclass(frozen=True)
class Latest:
    key: str
    seq: int
    digest: str
    cursor: dict
    keys: dict = None


class S3EvidenceSink:
    def __init__(self, bucket, client, prefix=PREFIX):
        self.bucket, self.prefix, self._s3 = bucket, prefix, client

    def keys(self):
        keys, token = [], None
        while True:
            kwargs = {"Bucket": self.bucket, "Prefix": self.prefix}
            if token:
                kwargs["ContinuationToken"] = token
            page = self._s3.list_objects_v2(**kwargs)
            keys += [item["Key"] for item in page.get("Contents", [])]
            if not page.get("IsTruncated"):
                return sorted(keys)
            token = page["NextContinuationToken"]

    def get(self, key):
        return json.loads(self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read())

    def put(self, key, body):
        self._s3.put_object(Bucket=self.bucket, Key=key, Body=_canonical(body),
                            ContentType="application/json", ServerSideEncryption="AES256",
                            IfNoneMatch="*")

    def delete(self, key):
        self._s3.delete_object(Bucket=self.bucket, Key=key)


def latest(sink):
    keys = sink.keys()
    if not keys:
        return None
    body = sink.get(keys[-1])
    claimed = body.pop("digest", None)
    if claimed != digest_of(body) or not keys[-1].endswith(f"-{claimed[:16]}.json"):
        raise EvidenceRefused("evidence_chain_broken")
    return Latest(keys[-1], body["seq"], claimed, body["cursor"], dict(body.get("keys") or {}))


def _key(record):
    if record["kind"] == "analytics_erasure":
        return f"a:{record['subject_ref']}"
    return f"d:{record['operation_ref']}"


def _analytics_records(since):
    """Terminal receipts completed at or after ``since`` (a time watermark,
    never a database id: ids can be rewound by a restore and receipts can be
    purged by retention). Ordered by completion time, bounded per export."""
    from app.models import ProductAnalyticsErasure
    from app.services.product_analytics import fence
    completed = db.func.coalesce(ProductAnalyticsErasure.completed_at,
                                 ProductAnalyticsErasure.requested_at)
    query = ProductAnalyticsErasure.query.filter(
        ProductAnalyticsErasure.status.in_(("verified", "not_required")))
    if since is not None:
        query = query.filter(completed >= since)
    # No page limit: a bounded page plus the overlap re-read could stall on
    # more than one page of receipts per day (review NEW-P2-1).
    rows = query.order_by(completed, ProductAnalyticsErasure.id).all()
    return [{"kind": "analytics_erasure",
             "subject_ref": fence.retired_subject_ref(row.subject),
             "reason": row.reason, "status": row.status, "outcome": row.last_outcome,
             "requested_at": _iso(row.requested_at),
             "completed_at": _iso(row.completed_at or row.requested_at),
             "retain_until": _iso(_retain(row.completed_at or row.requested_at))}
            for row in rows]


def _deletion_records(since):
    from app.services import deletion_audit
    floor = _iso(since) if since is not None else None
    return [{"kind": "account_deletion", **values}
            for values in deletion_audit.export(since)
            if floor is None or values["completed_at"] >= floor]


def _holds():
    from app.health_consent_models import HealthLegalHold
    from app.services.product_analytics import fence
    rows = (HealthLegalHold.query.filter(HealthLegalHold.released_at.is_(None))
            .order_by(HealthLegalHold.id).all())
    return [{"account_ref": fence.account_ref(row.owner_id),
             "matter_digest": hashlib.sha256(row.matter_ref.encode()).hexdigest()[:16],
             "categories": sorted(row.categories or []), "created_at": _iso(row.created_at),
             "review_at": _iso(row.review_at)} for row in rows]


def _window_keys(seen, records, newest):
    keys = {**seen, **{_key(r): r["completed_at"] for r in records}}
    if newest is None:
        return keys
    floor = _iso(datetime.fromisoformat(newest) - OVERLAP)
    return dict(sorted((k, at) for k, at in keys.items() if at >= floor))


def export_once(sink, now, *, force=False):
    """Write one export object if anything is new (or ``force``). Returns a
    summary dict. Read-only against the database.

    Continuity: the off-database watermark is the newest completion time
    already exported; every pass re-reads from ``watermark - OVERLAP`` so a
    record committed late or out of order inside that window is still
    exported. Records already in the latest export object are not repeated;
    any other repeat is harmless (keys are unique per subject / operation)."""
    try:
        previous = latest(sink)
        watermark = (datetime.fromisoformat(previous.cursor["watermark"])
                     if previous and previous.cursor.get("watermark") else None)
        since = watermark - OVERLAP if watermark is not None else None
        seen = dict(previous.keys) if previous else {}
        candidates = _analytics_records(since) + _deletion_records(since)
        records = [r for r in candidates if _key(r) not in seen]
        holds = _holds()
        if not (records or force):
            return {"written": False}
        newest = max([r["completed_at"] for r in candidates]
                     + ([_iso(watermark)] if watermark else []), default=None)
        body = {"schema": 2, "seq": (previous.seq if previous else 0) + 1,
                "prev": previous.digest if previous else "", "created_at": _iso(now),
                "cursor": {"watermark": newest, "overlap_seconds": int(OVERLAP.total_seconds())},
                # Keys inside the overlap window only: enough to de-duplicate
                # the next re-read, bounded by the window, not by history.
                "keys": _window_keys(seen, records, newest),
                "records": records, "holds": holds,
                "retain_until": max((r["retain_until"] for r in records),
                                    default=_iso(now + EMPTY_RETENTION))}
        digest = digest_of(body)
        sink.put(f"{sink.prefix}{body['seq']:010d}-{digest[:16]}.json", {**body, "digest": digest})
        return {"written": True, "seq": body["seq"], "records": len(records), "holds": len(holds)}
    finally:
        db.session.rollback()


def purge_expired(sink, now):
    """Delete export objects whose every record expired, never the latest and
    never while any legal hold is active."""
    if _holds():
        db.session.rollback()
        return 0
    db.session.rollback()
    keys = sink.keys()
    purged = 0
    for key in keys[:-1]:
        body = sink.get(key)
        if body.get("retain_until") and body["retain_until"] < _iso(now):
            sink.delete(key)
            purged += 1
    return purged


def run_if_due(now, *, logger):
    """Worker-pass hook: export new evidence each pass, catch up daily."""
    sink = SINK
    if sink is None:
        return None
    last = _state["last_run"]
    force = last is None or now - last >= DAILY
    try:
        result = export_once(sink, now, force=force)
        if force:
            result["purged"] = purge_expired(sink, now)
            _state["last_run"] = now
        return result
    except Exception as error:
        code = str(error) if isinstance(error, EvidenceRefused) else type(error).__name__
        logger.error("product_analytics event=evidence_export_failed code=%s", code[:40])
        return {"failed": code[:40]}
