# Tier 1 harness (V1.2 capability-request evaluation)

Offline-first harness for the V1.2 Tier 1 Coach capability-request run on
**staging only**. `tier1_cli.py plan` is offline (corpus digest, partition,
balance). `tier1_cli.py run` makes real provider calls and refuses unless every
gate holds: founder Scope B authorization for this candidate, today's UTC date
and an open window, backend HEAD = candidate, a fresh runtime report, the
single-execution lock and consumed marker absent, and all 7 accounts
equivalent. It refuses any production host. Credentials are a runtime input
only and are never written or printed.

**No run without a new founder GO.** The next run uses WS-E's fresh held-out
set after WS-A's F1/F2 fix (#641).

## T1-133 fix (20 Dec 2026)

Case 133 in the 20 Dec run was a harness artefact: T1-129 left a pending
workout-log item that the next case on that account counted as a pending
plan change.

1. `tier1/score.py`: `pending_elsewhere` with `domain: "log"` is not a plan
   change (`IGNORED_PENDING_DOMAINS`). A pending training or nutrition plan
   change elsewhere, or an unknown or missing domain, still fails
   `plan_unchanged` (fail closed). Each case records the ignored domain as
   `pending_elsewhere_ignored`.
2. `tier1/http_transport.py`: `delete_conversation()` sends
   `DELETE /api/v1/coach/conversations/<id>`. It makes no provider call, and
   the server cancels every pending item bound to that conversation in the
   same transaction. 204 and 404 are accepted; anything else raises
   `TransportRefused`.
3. `tier1/runner.py`: after each case (scored or infra), its conversation is
   deleted before the next case. A failed delete stops the run
   (`pending_cleanup_failed:<case>:<error>`). With the conversations route
   off there is nothing to delete, as before.

## Tests

```
cd scripts/tier1_harness
BACKEND=<backend checkout containing the frozen Tier 1 corpus> python -m pytest -q tests
```

43 pass against candidate 012c2b85: 35 existing and 8 new, including a
T1-129 → T1-133 replay that stopped the run before the fix. Without `BACKEND`,
the module skips, so the repository-wide pytest run is unaffected.

The harness's own delete request was also checked against 012c2b85 over the
Flask test client. The case's pending log is cancelled, another conversation's
is kept, and a repeat delete returns 404. That check ran in a scratch copy
that was then removed.
