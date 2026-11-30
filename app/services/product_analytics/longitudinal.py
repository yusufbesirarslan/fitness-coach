"""Model L longitudinal retention alignment: INACTIVE, closed source preparation.

Founder retention revision #547 c7275400046 and consolidated delta GO
c7277073946 F4: the intended PostHog setting is one year and user-level
longitudinal journeys stay mandatory, so the Model L pseudonymous subject
should be kept for the permitted observation window instead of rotating every
60 days. The exact finite subject age and the effective live/backup/restore
retention budget INCLUDING deletion lag are UNRESOLVED (B-8 revised): the
vendor's one-year setting is founder-reported, not read back, and is not a
deletion guarantee.

This module is the ONE seam through which an accepted budget can ever change
the effective Model L controls, and it holds none:

* ``ACCEPTED`` is a code constant, ``None``. There is no environment, config
  or request channel; changing it is a reviewed source change carrying the
  accepted evidence reference.
* While it is ``None`` every effective control is the frozen one: Model L
  subjects rotate at most ``settings.L_SUBJECT_CEILING`` (60 days) after
  issue and ``model_l.decide`` refuses raw retention above
  ``model_l.MAX_RAW_RETENTION_DAYS`` (90 days). Model C is never read here.
* An accepted budget changes only those two Model L ceilings. It never
  removes the guard: ``settings.l_raw_retention_days`` still composes
  subject age + client backdate + overdue alarm + escalation margin, and
  ``decide`` refuses anything above the accepted raw budget. Erasure on
  objection/account deletion, forward-only fresh subjects after a terminal
  erasure, the 48 h outbox ceiling, no C/L dual emission and the overdue halt
  are untouched: a longer-lived subject never joins a retired generation and
  never resurrects deleted events.

No numerical maximum is defined here on purpose: the only budget that may
ever apply is an accepted, evidence-backed one.
"""
from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class LongitudinalRetention:
    """One candidate Model L budget; meaningful only once accepted.

    ``subject_max_age``: how long ONE pseudonymous subject may stay live (the
    longitudinal observation window). ``raw_retention_budget``: the accepted
    maximum age of raw vendor data INCLUDING live copies, backups/restore and
    deletion lag. ``evidence_ref``: the recorded acceptance (e.g. a #547
    comment id) that establishes both numbers.
    """
    subject_max_age: timedelta
    raw_retention_budget: timedelta
    evidence_ref: str

    def __post_init__(self):
        for value in (self.subject_max_age, self.raw_retention_budget):
            if type(value) is not timedelta or value <= timedelta(0):
                raise ValueError("retention values must be positive timedeltas")
        if self.subject_max_age >= self.raw_retention_budget:
            # Deletion lag, backdated client events and escalation all come
            # on top of the subject's age; a budget not above it is unbounded.
            raise ValueError("raw retention budget must exceed the subject age")
        if not isinstance(self.evidence_ref, str) or not self.evidence_ref.strip():
            raise ValueError("an accepted budget needs its evidence reference")

    @property
    def raw_retention_days(self):
        return -(-self.raw_retention_budget // timedelta(days=1))


#: The founder-accepted, evidence-backed Model L budget. NONE (unresolved):
#: the remaining decision is in docs/product-analytics-v2/RETENTION.md §4b.
ACCEPTED = None


def subject_ceiling(frozen):
    """The effective Model L subject ceiling: ``frozen`` unless accepted."""
    return frozen if ACCEPTED is None else ACCEPTED.subject_max_age


def raw_ceiling_days(frozen):
    """The effective Model L raw-retention ceiling in days: ``frozen`` unless accepted."""
    return frozen if ACCEPTED is None else ACCEPTED.raw_retention_days
