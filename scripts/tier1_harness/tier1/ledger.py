"""Client-side provider-attempt ledger with a hard ceiling (layer 1 of 2).

Layer 2 is the server spend guard (Redis-backed global per-day ceilings).
Every unit here is one physical provider attempt as the server records it in
`[AI-USAGE]` (success / provider_error / timeout / client_disconnect),
including tool-loop continuations, the light-model fallback, setup calls and
deep-health probes. Before a turn the worst case is reserved; the turn may only
start if committed + reserved + worst <= ceiling. After the turn the reservation
is replaced by the reconciled actual count (or kept whole if reconciliation
failed: conservative).
"""
import json
import os
import time


class CeilingReached(Exception):
    pass


class LedgerBreach(Exception):
    """Actual attempts exceeded the reservation: the worst-case model is wrong."""


class Ledger:
    def __init__(self, ceiling, journal_path):
        if not isinstance(ceiling, int) or ceiling <= 0:
            raise ValueError("ceiling must be a positive int")
        self.ceiling = ceiling
        self.committed = 0
        self.reserved = 0
        self.by_kind = {}
        self._journal_path = journal_path
        self._seq = 0

    def _journal(self, record):
        self._seq += 1
        record = dict(record, seq=self._seq, ts=round(time.time(), 3),
                      committed=self.committed, reserved=self.reserved, ceiling=self.ceiling)
        with open(self._journal_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def remaining(self):
        return self.ceiling - self.committed - self.reserved

    def can_reserve(self, n):
        return n <= self.remaining()

    def reserve(self, n, label):
        if n < 0:
            raise ValueError("negative reservation")
        if not self.can_reserve(n):
            self._journal({"op": "refuse", "label": label, "n": n})
            raise CeilingReached(label)
        self.reserved += n
        self._journal({"op": "reserve", "label": label, "n": n})
        return n

    def settle(self, reservation, actual, label, kinds=None, reconciled=True):
        """Replace a reservation by the actual count. Unreconciled: charge it all."""
        self.reserved -= reservation
        charge = actual if reconciled else max(actual, reservation)
        self.committed += charge
        for kind, count in (kinds or {}).items():
            self.by_kind[kind] = self.by_kind.get(kind, 0) + count
        self._journal({"op": "settle", "label": label, "reservation": reservation,
                       "actual": actual, "charged": charge, "reconciled": reconciled,
                       "kinds": kinds or {}})
        if actual > reservation:
            raise LedgerBreach(f"{label}: {actual} attempts > reserved {reservation}")
        if self.committed > self.ceiling:
            raise LedgerBreach(f"committed {self.committed} > ceiling {self.ceiling}")
        return charge

    def charge_observed(self, actual, label, kinds=None):
        """Attempts seen outside a reserved turn (e.g. a stray health probe)."""
        self.committed += actual
        for kind, count in (kinds or {}).items():
            self.by_kind[kind] = self.by_kind.get(kind, 0) + count
        self._journal({"op": "observed", "label": label, "actual": actual, "kinds": kinds or {}})
        if self.committed > self.ceiling:
            raise LedgerBreach(f"committed {self.committed} > ceiling {self.ceiling}")
