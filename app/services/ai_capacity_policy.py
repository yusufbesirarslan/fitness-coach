"""Shared AI call ceilings: runtime limits and protected shares.

Two independent, default-OFF extensions of `ai_spend_guard`. With the shipped
defaults this module changes nothing: no Redis read, no extra counter.

1. Runtime limits (`AI_SPEND_RUNTIME_LIMITS_ENABLED=1`). An operator can change
   the global call ceilings and the shares without a restart. The values live in
   ONE Redis document that every web and worker process reads before each charge,
   so all processes follow a change with their next call.
   - Written only by `flask ai-limits` on the server. There is no HTTP route.
   - Checked when written AND when read: closed keys, whole numbers, hard upper
     bounds. A document that fails any check is ignored as a whole.
   - Hard bounds: `AI_SPEND_RUNTIME_MAX_*` from the environment, never above
     `ABSOLUTE_MAX`. Unset means "never above the configured ceiling", so
     raising needs a deployed decision first; lowering never does.
   - A value above the configured ceiling needs an end time, at most
     `MAX_RAISE_HOURS` away. Nothing here ever raises a limit by itself.
   - No document, an expired one or an invalid one -> the configured ceilings.
   - Every change is kept in a bounded history list, and every process logs the
     version it starts to use.

2. Protected shares (`AI_SPEND_PLAN_SHARE_PERCENT`, `AI_SPEND_COACH_SHARE_PERCENT`).
   Part of the global hour and day ceiling is kept for first plans, part for the
   Coach of established accounts, so neither can use up the other's room.
   - Plan share: only as much as the day's sign-ups can need
     (`AI_SPEND_PLAN_CALLS_PER_SIGNUP` each, today's count projected to the whole
     day by the pace so far), at most the share. A day without sign-ups keeps
     nothing back.
   - Coach share: established accounts only (`ESTABLISHED_AFTER`). A new
     account's Coach messages use the flexible rest, like photos and menus.
     The day's share is given back as the usual traffic of the day passes, and
     an hour keeps only what Coach usually needs in it, so calls that Coach
     does not need are not lost.
   - Every lane may use the whole flexible rest; a share is a floor, not a cap.
   The ceilings themselves never move: a share only refuses earlier.
"""
import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

_log = logging.getLogger(__name__)

DOCUMENT_KEY = "ai:limits:v1"
HISTORY_KEY = "ai:limits:v1:history"
VERSION_KEY = "ai:limits:v1:version"
HISTORY_LENGTH = 200

LIMIT_NAMES = ("heavy_day", "heavy_hour", "light_day")
SHARE_NAMES = ("plan_share", "coach_share")
# No configuration can go above these.
ABSOLUTE_MAX = {"heavy_day": 7500, "heavy_hour": 2500, "light_day": 7500}
# At least this part of a ceiling stays flexible.
MAX_SHARE_SUM = 80
MAX_RAISE_HOURS = 48
ESTABLISHED_AFTER = timedelta(hours=24)

PLAN_FEATURES = frozenset({"training_plan", "nutrition_plan"})
_SIGNUP_PREFIX = "ai:spend:v1:signups:d"
# Part of a usual day's AI traffic that is over at the end of each UTC hour.
# ASSUMED curve of the capacity model (peak 19:00-20:00 UTC): replace it with
# measured traffic before the shares are switched on.
USUAL_DAY = (
    0.002, 0.004, 0.009, 0.026, 0.062, 0.104, 0.142, 0.178,
    0.216, 0.265, 0.311, 0.350, 0.388, 0.434, 0.497, 0.582,
    0.732, 0.823, 0.901, 0.953, 0.981, 0.992, 0.997, 1.000,
)
# The Coach share keeps this many times the usual need of the hour / rest of day.
COACH_MARGIN = 1.25
# Early in the day a few sign-ups say little: never project by more than 1/0.15.
MIN_DAY_PASSED = 0.15
_SIGNUP_TTL_SECONDS = 86400 + 300

_BY = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}")
_REASON = re.compile(r"[^\x00-\x1f\x7f]{3,120}")


class InvalidLimits(ValueError):
    """A runtime document or a setting is outside the closed contract."""


def _env_int(name, default, low, high):
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer {low}..{high}") from None
    if not low <= value <= high:
        raise ValueError(f"{name} must be an integer {low}..{high}")
    return value


RUNTIME_ENABLED = os.getenv("AI_SPEND_RUNTIME_LIMITS_ENABLED", "0") == "1"
# 0 = not set: a runtime value may only lower the configured ceiling.
RUNTIME_MAX = {
    "heavy_day": _env_int("AI_SPEND_RUNTIME_MAX_HEAVY_PER_DAY", 0, 0, ABSOLUTE_MAX["heavy_day"]),
    "heavy_hour": _env_int("AI_SPEND_RUNTIME_MAX_HEAVY_PER_HOUR", 0, 0, ABSOLUTE_MAX["heavy_hour"]),
    "light_day": _env_int("AI_SPEND_RUNTIME_MAX_LIGHT_PER_DAY", 0, 0, ABSOLUTE_MAX["light_day"]),
}
PLAN_SHARE = _env_int("AI_SPEND_PLAN_SHARE_PERCENT", 0, 0, MAX_SHARE_SUM)
COACH_SHARE = _env_int("AI_SPEND_COACH_SHARE_PERCENT", 0, 0, MAX_SHARE_SUM)
CALLS_PER_SIGNUP = _env_int("AI_SPEND_PLAN_CALLS_PER_SIGNUP", 3, 1, 20)
if PLAN_SHARE + COACH_SHARE > MAX_SHARE_SUM:
    raise ValueError("AI_SPEND_PLAN_SHARE_PERCENT + AI_SPEND_COACH_SHARE_PERCENT "
                     f"must not exceed {MAX_SHARE_SUM}")


@dataclass(frozen=True)
class Effective:
    """The ceilings and shares one charge is decided with."""
    heavy_day: int
    heavy_hour: int
    light_day: int
    plan_share: int
    coach_share: int
    version: int = 0            # 0 = configured values
    expires_at: int | None = None

    @property
    def shares_active(self):
        return self.plan_share > 0 or self.coach_share > 0


def configured():
    """The deployed ceilings and shares (read at call time: tests patch them)."""
    from app.services import ai_spend_guard as guard
    return Effective(
        heavy_day=guard.LIMITS.get(("global", "heavy", "d"), 0),
        heavy_hour=guard.LIMITS.get(("global", "heavy", "h"), 0),
        light_day=guard.LIMITS.get(("global", "light", "d"), 0),
        plan_share=PLAN_SHARE, coach_share=COACH_SHARE)


# ── Runtime document ────────────────────────────────────────────────────────

_KEYS = frozenset(LIMIT_NAMES + SHARE_NAMES + (
    "version", "set_at", "set_by", "reason", "expires_at"))


def upper_bound(name, base):
    """Highest runtime value for one ceiling; the configured one if no maximum is set."""
    ceiling = getattr(base, name)
    if ceiling == 0:                    # configured as "off": any real value is lower
        return ABSOLUTE_MAX[name]
    return max(ceiling, RUNTIME_MAX[name])


def check_document(document, base, now):
    """The `Effective` a document asks for, or InvalidLimits. Used by writer and reader."""
    if not isinstance(document, dict) or set(document) != _KEYS:
        raise InvalidLimits("unknown or missing keys")
    whole = LIMIT_NAMES + SHARE_NAMES + ("version", "set_at")
    if any(type(document[name]) is not int for name in whole):
        raise InvalidLimits("values must be whole numbers")
    if document["version"] < 1:
        raise InvalidLimits("version must be positive")
    if (not isinstance(document["set_by"], str) or not _BY.fullmatch(document["set_by"])
            or not isinstance(document["reason"], str)
            or not _REASON.fullmatch(document["reason"])):
        raise InvalidLimits("set_by or reason is not acceptable")
    expires = document["expires_at"]
    if expires is not None and (type(expires) is not int or expires <= document["set_at"]):
        raise InvalidLimits("the end time must be after the change")
    raised = False
    for name in LIMIT_NAMES:
        value, ceiling = document[name], getattr(base, name)
        if value == ceiling:
            continue
        # 0 would switch the ceiling off in the guard, never "no calls".
        if not 1 <= value <= upper_bound(name, base):
            raise InvalidLimits(f"{name} must be 1..{upper_bound(name, base)}")
        # A ceiling of 0 is configured as "off": nothing is above it.
        raised = raised or 0 < ceiling < value
    if raised and (expires is None
                   or expires - document["set_at"] > MAX_RAISE_HOURS * 3600):
        raise InvalidLimits(
            f"a raised limit needs an end time within {MAX_RAISE_HOURS} hours")
    if (min(document["plan_share"], document["coach_share"]) < 0
            or document["plan_share"] + document["coach_share"] > MAX_SHARE_SUM):
        raise InvalidLimits(f"shares must be 0..{MAX_SHARE_SUM} together")
    if document["set_at"] > now + 300:
        raise InvalidLimits("the change is dated in the future")
    return Effective(version=document["version"], expires_at=expires,
                     **{name: document[name] for name in LIMIT_NAMES + SHARE_NAMES})


_seen_version = None
_invalid_warned_at = 0.0


def _note_version(effective):
    """One log line per process and version: the durable trace of every change."""
    global _seen_version
    if effective.version == _seen_version:
        return
    first, _seen_version = _seen_version is None, effective.version
    if first and effective.version == 0:
        return
    _log.warning(
        "[AI-LIMITS] event=applied version=%s heavy_day=%s heavy_hour=%s light_day=%s "
        "plan_share=%s coach_share=%s expires_at=%s", effective.version,
        effective.heavy_day, effective.heavy_hour, effective.light_day,
        effective.plan_share, effective.coach_share, effective.expires_at)


def effective(client, now):
    """The values in force. Raises only what the Redis client raises."""
    global _invalid_warned_at
    base = configured()
    if not RUNTIME_ENABLED or client is None:
        return base
    raw = client.get(DOCUMENT_KEY)
    result = base
    if raw is not None:
        try:
            candidate = check_document(json.loads(raw), base, now)
            if candidate.expires_at is None or candidate.expires_at > now:
                result = candidate
        except (InvalidLimits, ValueError, TypeError, RecursionError) as error:
            if time.monotonic() - _invalid_warned_at >= 60 or not _invalid_warned_at:
                _invalid_warned_at = time.monotonic()
                _log.error("[AI-LIMITS] event=ignored error_type=%s; configured limits stay",
                           type(error).__name__)
    _note_version(result)
    return result


def write(client, *, by, reason, hours=None, now=None, **values):
    """Validate, store and record one change. Returns the stored document.

    ``values`` may name any ceiling or share; the others keep the value in force.
    """
    if not RUNTIME_ENABLED:
        raise InvalidLimits("AI_SPEND_RUNTIME_LIMITS_ENABLED is off")
    unknown = set(values) - set(LIMIT_NAMES + SHARE_NAMES)
    if unknown:
        raise InvalidLimits(f"unknown values: {sorted(unknown)}")
    now = int(time.time() if now is None else now)
    base, current = configured(), effective(client, now)
    document = {name: getattr(current, name) for name in LIMIT_NAMES + SHARE_NAMES}
    document.update({name: value for name, value in values.items() if value is not None})
    document.update(set_at=now, set_by=by, reason=reason,
                    expires_at=None if hours is None else now + int(hours * 3600))
    check_document({**document, "version": 1}, base, now)      # before a number is used up
    document["version"] = int(client.incr(VERSION_KEY))
    check_document(document, base, now)
    _store(client, document, {"action": "set", **document})
    return document


def reset(client, *, by, reason, now=None):
    """Back to the configured values, at once."""
    if not _BY.fullmatch(by) or not _REASON.fullmatch(reason):
        raise InvalidLimits("by or reason is not acceptable")
    now = int(time.time() if now is None else now)
    _store(client, None, {"action": "reset", "version": int(client.incr(VERSION_KEY)),
                          "set_at": now, "set_by": by, "reason": reason})


def _store(client, document, entry):
    pipe = client.pipeline(transaction=True)
    if document is None:
        pipe.delete(DOCUMENT_KEY)
    else:
        # No TTL: an expired document is ignored by its own end time, and stays
        # readable for `flask ai-limits show`.
        pipe.set(DOCUMENT_KEY, json.dumps(document, sort_keys=True))
    pipe.lpush(HISTORY_KEY, json.dumps(entry, sort_keys=True))
    pipe.ltrim(HISTORY_KEY, 0, HISTORY_LENGTH - 1)
    pipe.execute()


def history(client, count=20):
    out = []
    for raw in client.lrange(HISTORY_KEY, 0, max(0, count - 1)):
        try:
            out.append(json.loads(raw))
        except ValueError:
            continue
    return out


# ── Protected shares ────────────────────────────────────────────────────────

def lane(cls, feature, established):
    """"plan" | "coach" | None (flexible). Only the expensive class has lanes."""
    if cls != "heavy":
        return None
    if feature in PLAN_FEATURES:
        return "plan"
    if feature == "coach" and established:
        return "coach"
    return None


def is_established(created_at, now):
    """Unknown -> False: an account without a known age draws on the flexible rest."""
    if not isinstance(created_at, datetime):
        return False
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return datetime.fromtimestamp(now, timezone.utc) - created_at >= ESTABLISHED_AFTER


def signup_key(now):
    return f"{_SIGNUP_PREFIX}:{int(now // 86400)}"


def note_signup(client=None, now=None):
    """Count one completed sign-up. Best effort: never fails a registration."""
    if PLAN_SHARE <= 0 and not RUNTIME_ENABLED:
        return
    try:
        if client is None:
            from app.services import ai_spend_guard
            client = ai_spend_guard._get_redis()
        if client is None:
            return
        key = signup_key(time.time() if now is None else now)
        pipe = client.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, _SIGNUP_TTL_SECONDS, nx=True)
        pipe.execute()
    except Exception as error:
        _log.warning("[AI-LIMITS] event=signup_not_counted error_type=%s",
                     type(error).__name__)


def day_left(now):
    """Part of a usual day's traffic that comes after the current UTC hour."""
    return max(0.0, 1.0 - USUAL_DAY[int(now % 86400 // 3600)])


def hour_part(now):
    """Part of a usual day's traffic that falls into the current UTC hour."""
    hour = int(now % 86400 // 3600)
    return USUAL_DAY[hour] - (USUAL_DAY[hour - 1] if hour else 0.0)


def held_back(own_lane, limits, signups, used, now):
    """{window: calls this lane must leave to the other lanes}.

    ``used[(lane, window)]`` = calls that lane already made in the window.
    """
    held = {"d": 0, "h": 0}
    totals = {"d": limits.heavy_day, "h": limits.heavy_hour}
    if own_lane != "plan" and limits.plan_share:
        # What the day's sign-ups may still need; never more than the share.
        expected = CALLS_PER_SIGNUP * signups / max(MIN_DAY_PASSED, 1.0 - day_left(now))
        need = max(0, math.ceil(expected) - used["plan", "d"])
        for window, total in totals.items():
            room = max(0, total * limits.plan_share // 100 - used["plan", window])
            held[window] += min(room, need)
    if own_lane != "coach" and limits.coach_share:
        day = totals["d"] * limits.coach_share // 100
        hour = totals["h"] * limits.coach_share // 100
        held["d"] += min(max(0, day - used["coach", "d"]),
                         math.ceil(day * min(1.0, COACH_MARGIN * day_left(now))))
        held["h"] += max(0, min(hour, math.ceil(COACH_MARGIN * day * hour_part(now)))
                         - used["coach", "h"])
    return held
