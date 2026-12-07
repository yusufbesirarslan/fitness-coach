"""One worker-side analytics pass: retention cleanup, then first-party capture.

Scheduled by the worker heartbeat (``worker.py``) as a single unique RQ job,
also runnable as ``flask product-analytics-run``. Never runs in a request.

ACTIVE destination: ``settings.DESTINATION`` = ``first_party`` (#547
c7284587020 F1), a code constant. ``run_pass()`` without an injected
transport (the worker and the CLI) runs ``_first_party_pass`` ONLY:

* Cleanup always runs (rotation + synchronous local erasure, outbox expiry,
  receipt purge, event-age backstop), also while the flag is OFF.
* Capture (dispatch into the first-party event store) runs only while
  ``FITX_PRODUCT_ANALYTICS_ENABLED`` is ON AND no pre-pivot vendor erasure is
  still owed (``store.owed_vendor_erasures``; preserved, never settled here)
  AND ``settings.first_party_bounded`` (rotation + backdate + cleanup margin +
  VERIFIED backup expiry <= 90 d; ``BACKUP_EXPIRY`` is None, so capture is
  halted). Model L rows are re-decided with
  ``settings.l_raw_retention_days_first_party`` (None today: refused).
* Phase 2 (#547 c7351386168): capture also needs the durable restore fence
  OPEN (``fence.capture_refusal``; closed in this source, so
  ``capture=halted_restore_fence``) and no retention backlog after cleanup
  (``capture=halted_retention_backlog``). Every pass (flag ON or OFF) first
  replays restrictions journaled after the watermark (``fence.advance``),
  which is what reopens a fence closed by ``restrictions_pending``.
* Nothing here builds a vendor transport or opens a socket: the PostHog
  configuration is never read.

INACTIVE vendor adapter (kept, unreachable at runtime): only an explicitly
injected ``transport`` (tests) runs the original vendor pass below, which is
otherwise unchanged:

* Cleanup always runs (AxisAI-side retention only; no vendor call).
* Dispatch runs only while ``FITX_PRODUCT_ANALYTICS_ENABLED`` is ON and a
  complete vendor configuration exists, including erasure credentials
  (nothing is captured that could not be erased), AND the retention
  configuration fits the 90-day raw ceiling (``settings.retention_bounded``),
  AND no erasure job is overdue. Otherwise capture halts (fail closed) while
  erasure keeps running.
* Vendor erasure runs whenever erasure configuration exists, also while the
  flag is OFF (a rollback must not strand deletions owed for data already sent).
* Missing configuration: no vendor call at all (fail closed).

Logs carry counts and fixed outcome codes only.
"""
import os
from collections import ChainMap
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy.exc import OperationalError

from app.services import product_analytics
from app.services.product_analytics import (dispatch, fence, posthog_transport, retention,
                                            settings, store)

import time

MAX_DISPATCH_BATCHES = 20
#: Wall-clock budget for the dispatch loop. With the 60 s erasure budget run
#: first, one pass stays well inside the 300 s RQ job timeout (review B-2).
DISPATCH_BUDGET_SECONDS = 150.0


def configured_transport(config):
    return posthog_transport.build(settings.vendor_settings(config))


#: Counts that are progress (the batch consumed outbox rows); a batch with
#: none of them ends the loop.
_PROGRESS = ("sent", "fenced", "dropped", "duplicate", "conflict", "refused_retired", "rejected")


def _dispatch(transport, now, policy, clock, l_raw_retention_days):
    totals = {"sent": 0, "fenced": 0, "retry": 0, "dropped": 0, "skipped": 0}
    stop_at = clock() + DISPATCH_BUDGET_SECONDS
    for _ in range(MAX_DISPATCH_BATCHES):
        if clock() >= stop_at:
            break
        try:
            step = dispatch.dispatch_once(
                transport, now=now, max_age=policy.outbox_max_age,
                l_raw_retention_days=l_raw_retention_days)
        except dispatch.DispatchAborted as aborted:
            # Typically the lock-hold cap ended a send that outlived it (B-3):
            # locks released, nothing committed. Count the attempt anyway so
            # backoff and MAX_ATTEMPTS bound re-sends (review P2-1).
            totals["aborted_after_send"] = totals.get("aborted_after_send", 0) + 1
            try:
                step = dispatch.record_aborted_attempt(aborted.row_ids, now=now)
                totals["retry"] += step["retry"]
                totals["dropped"] += step["dropped"]
            except OperationalError:
                totals["attempt_unrecorded"] = totals.get("attempt_unrecorded", 0) + 1
            break
        except OperationalError:
            # A database fault before any send (unavailable, deadlock, timeout).
            totals["aborted_before_send"] = totals.get("aborted_before_send", 0) + 1
            break
        for key in step:
            totals[key] = totals.get(key, 0) + step[key]
        if sum(step.get(key, 0) for key in _PROGRESS) == 0:
            break
    return totals


#: Launch MVP (#547 IMPLEMENTATION-02): covered journal references are retired
#: automatically (at most hourly) so no reference outlives the custody ceiling;
#: the CLI ``compact-custody`` stays available to the operator.
COMPACT_INTERVAL = timedelta(hours=1)
#: Extra per-pass hooks ``(now, stats, logger)`` bound by the launch switch
#: (statutory evidence export). Empty in source; a hook never raises here.
PASS_HOOKS = []
_last_compaction = {"at": None}


def _compact_custody(now, stats):
    bound = fence.authority()
    if bound is None or not fence._custody_bound():
        return
    last = _last_compaction["at"]
    if last is not None and now - last < COMPACT_INTERVAL:
        return
    try:
        result = bound.compact()
        _last_compaction["at"] = now
        stats["custody_retired"] = result.get("retired", 0)
        if result.get("deadline_breached"):
            current_app.logger.error("product_analytics event=custody_deadline_breached")
    except fence.FenceRefused as refused:
        if str(refused) != "no_external_checkpoint":
            current_app.logger.error("product_analytics event=custody_compact_failed "
                                     "error_type=FenceRefused code=%s", str(refused)[:40])
    except Exception as error:      # the fence itself closes on overdue references
        current_app.logger.error("product_analytics event=custody_compact_failed "
                                 "error_type=%s code=%s", type(error).__name__,
                                 str(error)[:40] if isinstance(
                                     error, (fence.FenceRefused, fence.AuthorityUnavailable))
                                 else "-")


def _first_party_pass(policy, now, checked_at, clock, stats):
    """Capture into the AxisAI-owned store (cleanup already ran)."""
    backlog = retention.deadline_backlog(policy, checked_at)
    stats.update(backlog)
    owed = store.owed_vendor_erasures()
    stats["vendor_erasure_owed"] = owed
    advance_failed = False
    if fence.authority() is not None:
        # Replay journaled restrictions into this database every pass, flag ON
        # or OFF: until replayed the fence stays closed (restrictions_pending).
        try:
            stats["fence_epoch_advanced"] = fence.advance(now=now).get("advanced", False)
        except Exception as error:   # fail closed: no capture this pass
            advance_failed = True
            current_app.logger.error("product_analytics event=fence_advance_failed "
                                     "error_type=%s", type(error).__name__)
    if not advance_failed:
        _compact_custody(now, stats)
    for hook in tuple(PASS_HOOKS):
        try:
            hook(now, stats, current_app.logger)
        except Exception as error:
            current_app.logger.error("product_analytics event=pass_hook_failed error_type=%s",
                                     type(error).__name__)
    if product_analytics.enabled():
        if advance_failed:
            stats["capture"] = "halted_restore_fence"
            stats["fence"] = "advance_failed"
            return stats
        refusal = fence.capture_refusal()
        if owed:
            stats["capture"] = "halted_vendor_erasure_owed"
        elif not settings.first_party_bounded(policy):
            stats["capture"] = "halted_retention_unbounded"
        elif refusal is not None:
            # Phase 2 restore fence (closed in this source: authority unbound).
            stats["capture"] = "halted_restore_fence"
            stats["fence"] = refusal
        elif any(backlog.values()):
            # A missed deletion deadline holds new capture (packet FD-5).
            stats["capture"] = "halted_retention_backlog"
        else:
            stats["capture"] = "running"
            stats.update(_dispatch(store.FirstPartySink(), now, policy, clock,
                                   settings.l_raw_retention_days_first_party(policy)))
    return stats


def run_pass(*, transport=None, now=None, config=None, clock=time.monotonic):
    # App config wins; deployment secrets otherwise arrive as environment.
    config = config if config is not None else ChainMap(current_app.config, os.environ)
    fixed_now = now
    now = now or datetime.utcnow()
    policy = settings.retention_policy(config)
    if transport is None and settings.DESTINATION == settings.FIRST_PARTY:
        # Check before cleanup too: catch-up must not hide a missed deadline.
        try:
            _log_deadlines("before_cleanup", retention.deadline_backlog(policy, now))
        except Exception as error:
            current_app.logger.error("product_analytics event=cleanup_check_failed error_type=%s",
                                     type(error).__name__)
        stats = {"destination": settings.FIRST_PARTY, **retention.cleanup(policy, now=now)}
        stats = _first_party_pass(policy, now, fixed_now or datetime.utcnow(), clock, stats)
        _log_deadlines("after_cleanup", stats)
        return _log(stats)
    stats = {"vendor": "unconfigured", **retention.cleanup(policy, now=now)}
    transport = transport if transport is not None else configured_transport(config)
    if transport is not None:
        stats["vendor"] = "configured"
        # Owed deletions first: a slow vendor can never starve erasure.
        if transport.can_erase:
            erasure = dispatch.process_erasures_once(transport, now=now,
                                                     overdue=policy.erasure_overdue)
            stats.update({f"erasure_{key}": value for key, value in erasure.items()})
        if product_analytics.enabled() and transport.can_capture and transport.can_erase:
            if not settings.retention_bounded(policy):
                stats["capture"] = "halted_retention_unbounded"
            elif stats.get("erasure_overdue"):
                stats["capture"] = "halted_erasure_overdue"
            else:
                stats["capture"] = "running"
                stats.update(_dispatch(transport, now, policy, clock,
                                       settings.l_raw_retention_days(policy)))
    return _log(stats)


def _log_deadlines(stage, stats):
    for key in ("subjects_overdue", "l_subjects_overdue", "events_overdue",
                "outbox_overdue", "access_audit_overdue"):
        if stats.get(key):
            current_app.logger.error("product_analytics event=cleanup_overdue stage=%s path=%s count=%d",
                                     stage, key, stats[key])


def _log(stats):
    current_app.logger.info(
        "product_analytics event=pass %s",
        " ".join(f"{key}={stats[key]}" for key in sorted(stats)))
    if stats.get("erasure_overdue"):
        current_app.logger.error("product_analytics event=erasure_overdue count=%d",
                                 stats["erasure_overdue"])
    for stage in ("before_send", "after_send"):
        if stats.get(f"aborted_{stage}"):
            current_app.logger.error("product_analytics event=dispatch_aborted stage=%s count=%d",
                                     stage, stats[f"aborted_{stage}"])
    if stats.get("vendor_erasure_owed"):
        current_app.logger.error("product_analytics event=vendor_erasure_owed count=%d",
                                 stats["vendor_erasure_owed"])
    if stats.get("capture") == "halted_retention_unbounded":
        current_app.logger.error("product_analytics event=capture_halted reason=retention_unbounded")
    return stats
