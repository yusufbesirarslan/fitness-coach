"""Unbound custody contract for the rollback-independent recovery controller."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.services.product_analytics.fence import JournalHead

RESTORE_TAIL = timedelta(days=27)
COMPACT_AFTER = timedelta(days=28)
REFERENCE_CEILING = timedelta(days=30)
QUARANTINE_LIMIT = timedelta(hours=24)
MAX_EVIDENCE_AGE = timedelta(minutes=5)


def utcnow():
    return datetime.utcnow()


@dataclass(frozen=True)
class Evidence:
    head: "JournalHead"
    observed_at: datetime
    # Earliest content timestamp permitted across all managed recovery routes.
    recovery_floor: datetime
    # Every restriction through this sequence is independently verified
    # unnecessary for any eligible source, copy or in-flight target.
    covered_through: int
    purge_seq: int = 0
    purged_at: datetime | None = None


@dataclass(frozen=True)
class RecoveryPoint:
    # Exact approved source, target and one-use nonce are included in approval_id's
    # controller-side record. content_at is the oldest recoverable ancestor state.
    approval_id: str
    source: str
    target: str
    content_at: datetime
    inherited_deadline: datetime


class Controller(Protocol):
    """One authenticated, rollback-independent controller for all routes.

    Authenticate responses, verify current all-copy inventory with no unknown
    paths, and fail on missing/stale/revoked evidence. The same serialization
    domain must fence registration, snapshot/copy eligibility, approval
    consumption and target disposition. Calls below run under the journal lock.
    Coverage includes committed source changes (or independently verified safe
    successor state), every dependent recovery point/descendant and physical
    teardown of dependent quarantines. A pre-write timestamp alone is never
    coverage. Protected historical snapshots are excluded from eligible routes.

    A purge receipt covers both the obsolete matching bytes and any ability
    to reconstruct them across the prior journal/head versions, backups, WAL,
    staging, caches and keys. Statutory deletion/hold evidence is separately
    governed and stays outside this protocol.
    """

    def evidence(self, head: "JournalHead") -> Evidence:
        """Bind the authenticated observation to the exact journal/head and scope."""
        ...

    def consume(self, point: RecoveryPoint, *, epoch: int, until: datetime) -> bool:
        """Durably consume an exact registered approval and pin it active.

        Verify current eligibility, immutable source/target, ancestry and the
        inherited deadline, closed epoch, prerequisites and one-use nonce.
        Keep dependent recovery blocking coverage until verified disposition,
        including on an ambiguous restore or after an elapsed deadline.
        """
        ...

    def target_safe(self, target: str, *, floor: datetime, now: datetime, opening: bool) -> bool:
        """Attest the approved live target or the exact guarded recovery target.

        For recovery, verify immutable route provenance, floor and active
        inherited deadline and isolation (or separately authorized promotion).
        Verify required independent account re-deletion and hold disposition
        when opening=True. Compare the immutable connected resource or generation
        even when the endpoint is unchanged. Unresolved approvals block opening
        any affected target. Controller calls must never acquire database locks.
        """
        ...
