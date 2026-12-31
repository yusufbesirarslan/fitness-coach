"""AI spend guard (Phase 2 P2-C): finite provider-call ceilings.

The per-route rate limits (`AI_RATELIMIT`, `BEDROCK_RATELIMIT`,
`AI_BURST_RATELIMIT`) are counted PER ROUTE and PER HOUR, and premium accounts
have no weekly quota at all. Summed across every AI route and multiplied by the
coach tool loop, one account could still drive an effectively unbounded number
of paid provider calls, and nothing bounded the aggregate across accounts.

This module is the emergency boundary, not a product quota:

- The unit is ONE PHYSICAL PROVIDER ATTEMPT. It is known before the attempt
  is made; cost in tokens is only known afterwards. The SDK clients do not
  retry (max_retries=0): the provider door (`ai_provider_call`) retries
  transient failures itself and charges each retry here first. Each attempt's
  input and output are capped per feature by `ai_input_budget`, so calls x
  the per-attempt maximum is a real dollar bound; docs/RATE_LIMITING.md has
  the figures.
- `charge()` runs BEFORE the provider is invoked. Every provider call goes
  through `ai_provider_call.admit()` and so enters
  `ai_gate.model_concurrency_slot()` (menu OCR: charged without the permit),
  so a rejected call never reaches the provider — including tool-loop rounds,
  recovery retries, provider-attempt retries and fan-out batches.
- Two classes: `heavy` (Sonnet) and `light` (legacy: OpenAI gpt-4o-mini;
  claude55: Bedrock Haiku 5.5). Under claude55 the class comes from the exact
  model id (`ai_model_policy`, via `class_scope`), not from the gate label.
  Per-account daily ceilings bound one account; global hourly/daily ceilings
  bound the sum over all accounts (multi-account abuse, runaway loops, bugs).
- Admission is race-safe across threads, processes and hosts: the Redis
  counters are incremented in one MULTI/EXEC transaction and a call is admitted
  only if every post-increment value is within its limit. A rejected call
  decrements what it added. Two concurrent callers can never both be admitted
  past a limit; at the boundary the error is always a spurious rejection, never
  an over-admission.
- Redis configured but unavailable -> refuse provider attempts. Process-local
  counters are used only when Redis is intentionally unconfigured (local/test).

A rejection raises `AISpendLimitExceeded`, a `BlockingConcurrencyLimit`, so
every existing capacity handler already turns it into a deterministic
localized "busy" response (503 + Retry-After / mobile retryable envelope /
coach soft error) without another provider call. The message never states
which ceiling or threshold was hit.
"""
import logging
import math
import os
import threading
import time
from contextlib import contextmanager
from functools import wraps

from app.services import ai_capacity_policy
from app.services.ai_gate import BlockingConcurrencyLimit

_log = logging.getLogger(__name__)

HEAVY_PROVIDERS = frozenset({"bedrock", "bedrock-stream"})

_KEY_PREFIX = "ai:spend:v1"
_WINDOW_SECONDS = {"m": 60, "h": 3600, "d": 86400}
# Keys outlive their window so a late EXPIRE never truncates a live bucket.
_KEY_TTL_GRACE_SECONDS = 300


def _env_limit(name, default, allow_zero=True):
    """Parse a ceiling strictly at startup; heavy isolation is mandatory."""
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a positive integer") from None
    if value < 0 or (value == 0 and not allow_zero):
        raise ValueError(f"{name} must be a positive integer")
    return value


ENABLED = os.getenv("AI_SPEND_GUARD_ENABLED", "1") != "0"

# (scope, class, window) -> maximum admitted provider calls per window.
# Defaults sit far above observed production use (30 days to 2026-09-23: 197
# Bedrock calls in total, busiest hour 40, busiest single account 30 coach
# turns in a day) so no normal account, free or premium, meets them.
# Light (direct OpenAI gpt-4o-mini) is held at a tighter launch-bridge ceiling,
# 100/account/day and 500/day in total, while it stays the light provider.
LIMITS = {
    ("user", "heavy", "d"): _env_limit("AI_SPEND_USER_HEAVY_PER_DAY", 200, False),
    ("user", "heavy", "h"): _env_limit("AI_SPEND_USER_HEAVY_PER_HOUR", 20, False),
    # #547 F-RB-06: 10 (was 5). With the 3-attempt turn reserve, three
    # three-attempt turns fit one clock minute; at 5 a second turn did not.
    ("user", "heavy", "m"): _env_limit("AI_SPEND_USER_HEAVY_PER_MINUTE", 10, False),
    ("user", "light", "d"): _env_limit("AI_SPEND_USER_LIGHT_PER_DAY", 100),
    ("global", "heavy", "h"): _env_limit("AI_SPEND_GLOBAL_HEAVY_PER_HOUR", 300, False),
    ("global", "heavy", "d"): _env_limit("AI_SPEND_GLOBAL_HEAVY_PER_DAY", 1500, False),
    ("global", "light", "d"): _env_limit("AI_SPEND_GLOBAL_LIGHT_PER_DAY", 500),
}

# Coach turn admission (2026-11-24 real Sonnet 5.5 E2E). A Coach turn is a tool
# loop: one user message costs several physical heavy attempts (observed: 1-3;
# R1 tool_use -> R2 -> Nutrition estimator). Every attempt is still charged to
# every window below; nothing here makes a call cheaper or uncharged. What this
# adds is a TURN-LEVEL admission check on the turn's FIRST attempt only: it is
# admitted only while every ceiling still has room for this many attempts. A
# turn that cannot finish inside a window is refused before any token is
# spent, instead of being refused at round 2/3 after earlier rounds were paid
# for (the observed mid-turn 503). It never admits a call a ceiling would
# refuse: it only lowers the opener's threshold. 1 = per-attempt only (legacy).
# Not a ceiling, so not `_env_limit` (every `_env_limit` call is a LIMITS entry).
_COACH_TURN_RESERVE_MAX = 10


def _env_turn_reserve(name, default):
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer 1..{_COACH_TURN_RESERVE_MAX}") from None
    if not 1 <= value <= _COACH_TURN_RESERVE_MAX:
        raise ValueError(f"{name} must be an integer 1..{_COACH_TURN_RESERVE_MAX}")
    return value


COACH_TURN_RESERVE = _env_turn_reserve("AI_SPEND_COACH_TURN_RESERVE", 3)

# At the verified production ceilings (100/hour, 300/day), a user can spend
# at most 20/hour and 60/day even if the legacy 200/day env override remains.
# Two accounts therefore leave at least 60% of each shared window available.
_MIN_GLOBAL_SHARES = 5
_EXPENSIVE_FEATURES = frozenset({"training_plan", "nutrition_plan", "menu_extract", "vision", "vision_comparison"})


class AISpendLimitExceeded(BlockingConcurrencyLimit):
    """A provider call was refused by a spend ceiling before it was made.

    `scope` ("user" | "global") and `provider_class` are for logs and metrics
    only; the message is deliberately identical for every ceiling.

    `retry_after` (#547 F-CQA-05) is set ONLY for a refusal by one of the
    account's OWN windows: whole seconds until that window's fixed bucket
    rolls over (never a guess). Global, feature, backend and identity
    refusals leave it None: their reopening is not knowable per account.
    """

    def __init__(self, scope, provider_class, retry_after=None):
        super().__init__("AI capacity temporarily unavailable")
        self.scope = scope
        self.provider_class = provider_class
        self.retry_after = retry_after


# ── Subject (whose budget a call spends) ────────────────────────────────────

_tls = threading.local()
_UNSET = object()


@contextmanager
def feature_scope(feature):
    """Carry the normalized provider feature through the existing model gate."""
    previous = getattr(_tls, "feature", _UNSET)
    _tls.feature = feature
    try:
        yield
    finally:
        if previous is _UNSET:
            del _tls.feature
        else:
            _tls.feature = previous


@contextmanager
def class_scope(spend_class):
    """Charge calls in this scope to an explicit class instead of the gate label.

    `ai_model_policy` sets it from the exact model id under claude55 routing,
    where Haiku and Sonnet share the "bedrock" label. None (legacy routing)
    keeps the label-derived class.
    """
    previous = getattr(_tls, "spend_class", _UNSET)
    _tls.spend_class = spend_class
    try:
        yield
    finally:
        if previous is _UNSET:
            del _tls.spend_class
        else:
            _tls.spend_class = previous


@contextmanager
def subject_scope(subject):
    """Attribute calls made on THIS thread to `subject` (user id or None).

    Needed where provider calls run on a thread with no request context: the
    streaming producer thread and fan-out executors.
    """
    previous = getattr(_tls, "subject", _UNSET)
    _tls.subject = subject
    try:
        yield
    finally:
        if previous is _UNSET:
            del _tls.subject
        else:
            _tls.subject = previous


@contextmanager
def coach_turn_opener(armed):
    """Arm the turn-level reserve for the NEXT `charge()` on this thread only.

    `ai_provider_call._admit` arms it for a Coach call's first tool round, on
    the thread that makes the call (the streaming producer included). The
    first charge consumes it, so the opener's own transient retries and every
    later round are ordinary per-attempt charges. It is cleared on exit, so a
    capacity refusal before the charge never leaks it to another call. An
    unarmed scope touches nothing; nothing is ever restored, so a consumed
    one-shot can never be re-armed.
    """
    if not armed:
        yield
        return
    token = _TurnReserve(COACH_TURN_RESERVE)
    _tls.turn_reserve = token
    try:
        yield
    finally:
        # Clear only the reserve THIS scope armed (identity), never another's.
        if getattr(_tls, "turn_reserve", None) is token:
            del _tls.turn_reserve


class _TurnReserve:
    __slots__ = ("size",)

    def __init__(self, size):
        self.size = size


def _take_turn_reserve():
    token = getattr(_tls, "turn_reserve", None)
    if token is None:
        return 1
    del _tls.turn_reserve
    return token.size


def current_subject():
    """The account a provider call is attributed to, or None (global only)."""
    override = getattr(_tls, "subject", _UNSET)
    if override is not _UNSET:
        return override
    try:
        from flask import g, has_request_context
        if not has_request_context():
            return None
        mobile_user = getattr(g, "mobile_user", None)
        if mobile_user is not None:
            return getattr(mobile_user, "id", None)
        from flask_login import current_user
        if current_user and current_user.is_authenticated:
            return current_user.id
    except Exception:
        return None
    return None


def bind_subject(fn):
    """Capture the caller's subject now and apply it when `fn` runs elsewhere."""
    subject = current_subject()

    @wraps(fn)
    def wrapper(*args, **kwargs):
        with subject_scope(subject):
            return fn(*args, **kwargs)
    return wrapper


def owner_argument(fn):
    """Bind a server-side function's first user_id across its provider calls.

    Reject disagreement with an already authenticated request owner. This is
    for domain functions whose owner comes from the route/auth or DB, never a
    client-supplied field.
    """
    @wraps(fn)
    def wrapper(user_id, *args, **kwargs):
        subject = current_subject()
        if subject is not None and str(subject) != str(user_id):
            raise AISpendLimitExceeded("identity", "heavy")
        with subject_scope(user_id):
            return fn(user_id, *args, **kwargs)
    return wrapper


# ── Counters ────────────────────────────────────────────────────────────────

def provider_class(provider):
    return "heavy" if str(provider) in HEAVY_PROVIDERS else "light"


def _bucket(now, window):
    return int(now // _WINDOW_SECONDS[window])


# PD6 global ceiling: 200 physical attempts per UTC day (founder-approved
# PD6 scope, review packet 2026-12-03); every lower guard still applies.
WEEKLY_REVIEW_DAILY_ATTEMPT_LIMIT = 200


def _planned_keys(cls, subject, now, feature=None, limits=None):
    """[(key, limit, ttl_seconds, scope)] for every active ceiling of `cls`.

    ``limits`` = the table in force (runtime limits); default `LIMITS`.
    """
    planned = []
    limits = LIMITS if limits is None else limits
    for (scope, klass, window), configured in limits.items():
        limit = configured
        if klass != cls or limit <= 0:
            continue
        if scope == "user":
            if subject is None:
                continue
            global_limit = limits.get(("global", cls, window), 0)
            if global_limit > 0:
                limit = min(limit, max(1, global_limit // _MIN_GLOBAL_SHARES))
            owner = f"user:{subject}"
        else:
            owner = "global"
        key = f"{_KEY_PREFIX}:{owner}:{cls}:{window}:{_bucket(now, window)}"
        ttl = _WINDOW_SECONDS[window] + _KEY_TTL_GRACE_SECONDS
        planned.append((key, limit, ttl, scope))
    if feature == "vision_goal":
        feature = "vision"
    if cls == "heavy" and subject is not None and feature in _EXPENSIVE_FEATURES:
        daily = next((limit for key, limit, _ttl, scope in planned
                      if scope == "user" and ":heavy:d:" in key), None)
        if daily is not None:
            key = f"{_KEY_PREFIX}:user:{subject}:feature:{feature}:heavy:d:{_bucket(now, 'd')}"
            planned.append((key, max(1, daily // 3),
                            _WINDOW_SECONDS["d"] + _KEY_TTL_GRACE_SECONDS, "feature"))
    if feature in {"coach_weekly_review", "coach_weekly_review_workouts"}:
        cap = WEEKLY_REVIEW_DAILY_ATTEMPT_LIMIT
        if type(cap) is not int or cap <= 0 or subject is None:
            return []
        key = f"{_KEY_PREFIX}:global:feature:coach_weekly_review:d:{_bucket(now, 'd')}"
        planned.append((key, cap, _WINDOW_SECONDS["d"] + _KEY_TTL_GRACE_SECONDS, "global"))
    # Global first: when both are exceeded the operator must see the global one.
    planned.sort(key=lambda item: item[3] != "global")
    return planned


def _get_redis():
    try:
        from app.extensions import redis_client
        return redis_client
    except Exception:
        return None


class _RedisUnavailable(Exception):
    pass


def _note_limit_use(planned, counts):
    """Metrics only: how full the shared large-model hour and day are."""
    try:
        from app.services import capacity_monitoring
        for (key, limit, _ttl, _scope), count in zip(planned, counts):
            for window, label in (("d", "day"), ("h", "hour")):
                if key.startswith(f"{_KEY_PREFIX}:global:heavy:{window}:"):
                    capacity_monitoring.note_limit_use(label, int(count), limit)
    except Exception:
        pass


def _redis_admit(client, planned):
    """None when admitted, else EVERY exceeded planned entry, in planned order.

    The decision is unchanged (any exceeded entry refuses; the first one is the
    reported scope, global first). The full set lets ``charge`` tell whether
    only the account's own windows refused (#547 F-CQA-05).
    """
    try:
        pipe = client.pipeline(transaction=True)
        for key, _limit, ttl, _scope in planned:
            pipe.incr(key)
            pipe.expire(key, ttl, nx=True)
        results = pipe.execute()
    except Exception as exc:
        raise _RedisUnavailable() from exc
    counts = results[0::2]
    _note_limit_use(planned, counts)
    exceeded = tuple(entry for entry, count in zip(planned, counts)
                     if int(count) > entry[1])
    if exceeded:
        try:
            undo = client.pipeline(transaction=True)
            for key, _l, _t, _s in planned:
                undo.decr(key)
            undo.execute()
        except Exception:
            # Left over-counted until the window rolls: only ever stricter.
            _log.warning("[AI-SPEND] compensation failed; counters over-count until window end")
        return exceeded
    return None


# ── Protected shares (ai_capacity_policy, default off) ──────────────────────
# Same admission as above plus one counter per protected lane. All counters and
# the other lanes' use are read in the SAME transaction as this call's own
# increments, so a share is decided on one consistent state. The global ceiling
# itself is still checked by `planned`; a share can only refuse earlier.

def _lane_key(lane, window, now):
    return f"{_KEY_PREFIX}:lane:{lane}:heavy:{window}:{_bucket(now, window)}"


def _redis_admit_shared(client, planned, *, lane, policy, now):
    own = [(_lane_key(lane, w, now), _WINDOW_SECONDS[w] + _KEY_TTL_GRACE_SECONDS)
           for w in ("d", "h")] if lane else []
    others = [(name, w) for name in ("plan", "coach") if name != lane for w in ("d", "h")]
    added = [entry[0] for entry in planned] + [key for key, _ttl in own]
    try:
        pipe = client.pipeline(transaction=True)
        for key, _limit, ttl, _scope in planned:
            pipe.incr(key)
            pipe.expire(key, ttl, nx=True)
        for key, ttl in own:
            pipe.incr(key)
            pipe.expire(key, ttl, nx=True)
        for name, window in others:
            pipe.get(_lane_key(name, window, now))
        pipe.get(ai_capacity_policy.signup_key(now))
        results = pipe.execute()
    except Exception as exc:
        raise _RedisUnavailable() from exc
    counts = [int(value) for value in results[0:2 * len(planned):2]]
    _note_limit_use(planned, counts)
    tail = [int(value or 0) for value in results[2 * len(added):]]
    exceeded = _exceeded_with_shares(
        planned, counts, lane=lane, policy=policy,
        used=dict(zip(others, tail)), signups=tail[-1], now=now)
    if exceeded:
        try:
            undo = client.pipeline(transaction=True)
            for key in added:
                undo.decr(key)
            undo.execute()
        except Exception:
            _log.warning("[AI-SPEND] compensation failed; counters over-count until window end")
        return exceeded
    return None


def _exceeded_with_shares(planned, counts, *, lane, policy, used, signups, now):
    """`planned` limits already leave room for a whole Coach turn (`charge`)."""
    exceeded = [entry for entry, count in zip(planned, counts) if count > entry[1]]
    held = ai_capacity_policy.held_back(lane, policy, signups, used, now)
    for entry, count in zip(planned, counts):
        key, limit, _ttl, scope = entry
        window = next((w for w in ("d", "h") if key.startswith(
            f"{_KEY_PREFIX}:global:heavy:{w}:")), None)
        if scope == "global" and window and entry not in exceeded and count > limit - held[window]:
            _record_share_refusal(lane, window)
            exceeded.append(entry)
    # Global first, as in `_planned_keys`: the operator must see the global one.
    return tuple(sorted(exceeded, key=lambda item: item[3] != "global"))


def _record_share_refusal(lane, window):
    _log.warning("[AI-SPEND] refused to keep a protected share lane=%s window=%s",
                 lane or "flexible", window)
    try:
        from app.services import runtime_metrics
        runtime_metrics.increment("AiShareRefusals", dimensions={
            "Lane": lane or "flexible", "Window": window})
    except Exception:
        pass


def _local_admit_shared(planned, *, lane, policy, now):
    """Without Redis (local/test) sign-ups are not counted: only the Coach share holds."""
    others = [(name, w) for name in ("plan", "coach") if name != lane for w in ("d", "h")]
    with _local_lock:
        counts = [_local_counts.get(entry[0], 0) + 1 for entry in planned]
        exceeded = _exceeded_with_shares(
            planned, counts, lane=lane, policy=policy,
            used={(n, w): _local_counts.get(_lane_key(n, w, now), 0) for n, w in others},
            signups=0, now=now)
        if exceeded:
            return exceeded
        for key in [entry[0] for entry in planned] + (
                [_lane_key(lane, w, now) for w in ("d", "h")] if lane else []):
            _local_counts[key] = _local_counts.get(key, 0) + 1
    return None


def _account_created_at(subject):
    """Creation time of the account making THIS request, without any SQL."""
    try:
        from flask import g, has_request_context
        if not has_request_context() or getattr(g, "mobile_account_id", None) != subject:
            return None
        return getattr(g, "mobile_account_created_at", None)
    except Exception:
        return None


_local_lock = threading.Lock()
_local_counts = {}
_LOCAL_MAX_KEYS = 10000


def _local_admit(planned, now):
    with _local_lock:
        if len(_local_counts) > _LOCAL_MAX_KEYS:
            current = {f"{w}:{_bucket(now, w)}" for w in _WINDOW_SECONDS}
            for key in list(_local_counts):
                if ":".join(key.rsplit(":", 2)[-2:]) not in current:
                    del _local_counts[key]
        exceeded = tuple(entry for entry in planned
                         if _local_counts.get(entry[0], 0) + 1 > entry[1])
        if exceeded:
            return exceeded
        for key, _limit, _ttl, _scope in planned:
            _local_counts[key] = _local_counts.get(key, 0) + 1
    return None


_redis_warned_at = 0.0


def _warn_redis_degraded():
    global _redis_warned_at
    now = time.monotonic()
    if now - _redis_warned_at >= 60:
        _redis_warned_at = now
        _log.error("[AI-SPEND] Redis unavailable; refusing provider attempts")


def _record_rejection(scope, cls, provider, subject):
    _log.warning("[AI-SPEND] provider call refused scope=%s class=%s provider=%s user=%s",
                 scope, cls, provider, subject if subject is not None else "-")
    try:
        from app.services import runtime_metrics
        runtime_metrics.increment(
            "AiSpendGuardRejections", dimensions={"Scope": scope, "Class": cls})
    except Exception:
        pass


def charge(provider, feature=None):
    """Admit one provider call or raise AISpendLimitExceeded. Call BEFORE the call."""
    reserve = _take_turn_reserve()
    if not ENABLED:
        return
    cls = getattr(_tls, "spend_class", None) or provider_class(provider)
    subject = current_subject()
    if feature is None:
        feature = getattr(_tls, "feature", None)
    now = time.time()
    client = _get_redis()
    try:
        policy = ai_capacity_policy.effective(client, now)
    except Exception:
        # The limits in force are unknown: refuse, as for an unreadable counter.
        _warn_redis_degraded()
        _record_rejection("backend", cls, provider, subject)
        _note_user_retry_after(None)
        raise AISpendLimitExceeded("backend", cls) from None
    if policy.version == 0:
        planned = _planned_keys(cls, subject, now, feature)
    else:
        planned = _planned_keys(cls, subject, now, feature, {
            **LIMITS, ("global", "heavy", "d"): policy.heavy_day,
            ("global", "heavy", "h"): policy.heavy_hour,
            ("global", "light", "d"): policy.light_day})
    if not planned:
        if feature in {"coach_weekly_review", "coach_weekly_review_workouts"}:
            _record_rejection("backend", cls, provider, subject)
            raise AISpendLimitExceeded("backend", cls)
        return
    if reserve > 1:
        # Turn opener: this attempt is still counted once; it is only admitted
        # if `reserve - 1` more attempts would also fit. Never below 1, so an
        # empty window always admits a turn.
        planned = [(key, max(1, limit - (reserve - 1)), ttl, scope)
                   for key, limit, ttl, scope in planned]
    entry = None
    shared = None
    if policy.shares_active and cls == "heavy":
        shared = dict(lane=ai_capacity_policy.lane(
            cls, feature, ai_capacity_policy.is_established(
                _account_created_at(subject), now)), policy=policy, now=now)
    if client is not None:
        try:
            entry = (_redis_admit(client, planned) if shared is None
                     else _redis_admit_shared(client, planned, **shared))
        except _RedisUnavailable:
            _warn_redis_degraded()
            entry = _BACKEND_REFUSAL
    elif feature in {"coach_weekly_review", "coach_weekly_review_workouts"}:
        entry = _BACKEND_REFUSAL
    else:
        entry = (_local_admit(planned, now) if shared is None
                 else _local_admit_shared(planned, **shared))
    if entry is not None:
        rejected = entry[0][3]
        retry_after = _own_window_retry_after(entry, now)
        _record_rejection(rejected, cls, provider, subject)
        _note_user_retry_after(retry_after)
        raise AISpendLimitExceeded(rejected, cls, retry_after=retry_after)


# A refusal with no window behind it (Redis unavailable, no physical budget).
_BACKEND_REFUSAL = ((None, 0, None, "backend"),)
# Request-local "a refusal without a knowable reopening happened": poisons the
# header for the rest of the request (a global/backend ceiling may still bind).
_UNKNOWN_REOPENING = -1
_USER_RETRY_AFTER_KEY = "axisai.ai_spend.user_retry_after"


def _own_window_retry_after(exceeded, now):
    """Seconds until EVERY exceeded window has rolled over, else None.

    Known only when all exceeded entries are the account's own windows
    (``scope == "user"``): those keys are fixed buckets (``_bucket``) whose
    length is recoverable from the key's TTL, so the reopening instant is a
    fact, not an estimate; the latest boundary among them decides. Any global,
    feature or backend entry in the set → None (never a guess). The ceiling
    and the count are never exposed.
    """
    boundaries = []
    for _key, _limit, ttl, scope in exceeded:
        if scope != "user" or type(ttl) is not int:
            return None
        window = ttl - _KEY_TTL_GRACE_SECONDS
        if window not in _WINDOW_SECONDS.values():
            return None
        boundaries.append((int(now // window) + 1) * window)
    if not boundaries:
        return None
    return max(1, math.ceil(max(boundaries) - now))


def _note_user_retry_after(retry_after):
    """Expose an own-window refusal to THIS request's transport.

    Stored in the request's own WSGI environ (strictly per request; Flask
    ``g`` belongs to the app context, which can outlive one request). Threads
    without a request context (streaming producer, joined workers) record
    nothing: the transport then sends no Retry-After, which is always safe.
    """
    try:
        from flask import has_request_context, request
        if not has_request_context():
            return
        previous = request.environ.get(_USER_RETRY_AFTER_KEY)
        if retry_after is None or previous == _UNKNOWN_REOPENING:
            # A refusal whose reopening is unknowable makes the whole
            # request's answer unknowable: no header, ever, for this request.
            request.environ[_USER_RETRY_AFTER_KEY] = _UNKNOWN_REOPENING
        else:
            request.environ[_USER_RETRY_AFTER_KEY] = (
                retry_after if previous is None else max(previous, retry_after))
    except Exception:
        pass


def user_retry_after():
    """The largest own-window Retry-After refused in this request, or None."""
    try:
        from flask import has_request_context, request
        if not has_request_context():
            return None
        value = request.environ.get(_USER_RETRY_AFTER_KEY)
        return value if type(value) is int and value > 0 else None
    except Exception:
        return None


def _reset_local_for_tests():
    with _local_lock:
        _local_counts.clear()
