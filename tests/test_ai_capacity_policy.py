"""Runtime AI limits and protected shares (ai_capacity_policy + ai_spend_guard)."""
import json
import logging
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.services import ai_capacity_policy as policy, ai_spend_guard as guard

NOW = 1_798_700_000.0           # fixed clock: 2026-12-31, middle of an hour


class FakeRedis:
    """The commands used here, each pipeline atomic like MULTI/EXEC."""

    def __init__(self):
        self.data, self.lists, self.fail, self._lock = {}, {}, False, threading.Lock()

    def _do(self, op, *args, **kwargs):
        if op == "incr":
            self.data[args[0]] = int(self.data.get(args[0], 0)) + 1
            return self.data[args[0]]
        if op == "decr":
            self.data[args[0]] = int(self.data.get(args[0], 0)) - 1
            return self.data[args[0]]
        if op == "get":
            value = self.data.get(args[0])
            return None if value is None else str(value)
        if op == "set":
            self.data[args[0]] = args[1]
        if op == "delete":
            self.data.pop(args[0], None)
        if op == "lpush":
            self.lists.setdefault(args[0], []).insert(0, args[1])
        if op == "ltrim":
            self.lists[args[0]] = self.lists.get(args[0], [])[args[1]:args[2] + 1]
        if op == "lrange":
            return self.lists.get(args[0], [])[args[1]:args[2] + 1]
        return True

    def __getattr__(self, op):
        if op not in {"incr", "get", "lrange"}:
            raise AttributeError(op)

        def run(*args, **kwargs):
            if self.fail:
                raise ConnectionError("redis down")
            with self._lock:
                return self._do(op, *args, **kwargs)
        return run

    def pipeline(self, transaction=True):
        assert transaction is True
        redis, ops = self, []

        class Pipe:
            def __getattr__(self, op):
                return lambda *a, **k: ops.append((op, a, k))

            def execute(self):
                if redis.fail:
                    raise ConnectionError("redis down")
                with redis._lock:
                    return [redis._do(op, *a, **k) for op, a, k in ops]
        return Pipe()


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    guard._reset_local_for_tests()
    monkeypatch.setattr(guard, "ENABLED", True)
    monkeypatch.setattr(guard, "_get_redis", lambda: fake)
    monkeypatch.setattr(guard.time, "time", lambda: NOW)
    monkeypatch.setattr(guard, "LIMITS", {
        ("user", "heavy", "d"): 10_000, ("user", "heavy", "h"): 10_000,
        ("user", "heavy", "m"): 10_000, ("user", "light", "d"): 10_000,
        ("global", "heavy", "h"): 50, ("global", "heavy", "d"): 100,
        ("global", "light", "d"): 40})
    # The ceilings of ONE account are not the subject here.
    monkeypatch.setattr(guard, "_MIN_GLOBAL_SHARES", 1)
    monkeypatch.setattr(guard, "_EXPENSIVE_FEATURES", frozenset())
    monkeypatch.setattr(policy, "_seen_version", None)
    monkeypatch.setattr(policy, "_invalid_warned_at", 0.0)
    yield fake
    guard._reset_local_for_tests()


@pytest.fixture
def runtime(monkeypatch, redis):
    monkeypatch.setattr(policy, "RUNTIME_ENABLED", True)
    monkeypatch.setattr(policy, "RUNTIME_MAX",
                        {"heavy_day": 200, "heavy_hour": 90, "light_day": 0})
    return redis


@pytest.fixture
def shares(monkeypatch, redis):
    monkeypatch.setattr(policy, "PLAN_SHARE", 30)
    monkeypatch.setattr(policy, "COACH_SHARE", 50)
    # Lane mechanics with the full share of the hour; the curve has its own tests.
    monkeypatch.setattr(policy, "hour_part", lambda now: 1.0)
    monkeypatch.setattr(guard, "_account_created_at",
                        lambda subject: None if subject == "new" else datetime(2026, 1, 1))
    return redis


def spend(count, feature="vision", subject=1, provider="bedrock"):
    """Admitted calls out of `count` tries."""
    done = 0
    for _ in range(count):
        try:
            with guard.subject_scope(subject):
                guard.charge(provider, feature=feature)
            done += 1
        except guard.AISpendLimitExceeded:
            pass
    return done


# ── Default: nothing changes ────────────────────────────────────────────────

def test_shipped_defaults_read_nothing_and_count_nothing_extra(redis):
    redis.__dict__["get"] = lambda *_a: pytest.fail("no document read while off")
    assert (policy.RUNTIME_ENABLED, policy.PLAN_SHARE, policy.COACH_SHARE) == (False, 0, 0)
    policy.note_signup()
    assert spend(60, "coach") == 50                     # the configured hour ceiling
    assert not any("lane" in key or "signups" in key for key in redis.data)


# ── Runtime limits ──────────────────────────────────────────────────────────

def test_a_change_applies_to_the_next_call_and_reset_takes_it_back(runtime):
    assert spend(5) == 5
    policy.write(runtime, by="founder", reason="cost brake", heavy_hour=7, now=NOW)
    assert spend(10) == 2
    policy.reset(runtime, by="founder", reason="over", now=NOW)
    assert spend(100) == 43


def test_a_raise_needs_an_end_time_and_ends_by_itself(runtime, monkeypatch):
    with pytest.raises(policy.InvalidLimits, match="end time"):
        policy.write(runtime, by="founder", reason="viral day", heavy_hour=80, now=NOW)
    with pytest.raises(policy.InvalidLimits, match="end time"):
        policy.write(runtime, by="founder", reason="viral day", heavy_hour=80, hours=49, now=NOW)
    policy.write(runtime, by="founder", reason="viral day", heavy_hour=80, hours=1, now=NOW)
    assert policy.effective(runtime, NOW).heavy_hour == 80
    assert policy.effective(runtime, NOW + 3601).heavy_hour == 50


@pytest.mark.parametrize("change", [
    {"heavy_day": 201}, {"heavy_hour": 91}, {"light_day": 41}, {"heavy_day": 0},
    {"heavy_hour": -1}, {"heavy_day": 10.5}, {"heavy_day": True}, {"plan_share": 60, "coach_share": 30},
    {"plan_share": -1}, {"unknown": 1}])
def test_values_outside_the_bounds_are_refused_and_nothing_is_stored(runtime, change):
    with pytest.raises(policy.InvalidLimits):
        policy.write(runtime, by="founder", reason="test", hours=1, now=NOW, **change)
    assert runtime.data == {} and runtime.lists == {}


@pytest.mark.parametrize("by,reason", [
    ("", "good reason"), ("a@b.co", "good reason"), ("founder", "x"), ("founder", "line\nbreak"),
    ("founder", "x" * 121)])
def test_author_and_reason_are_closed(runtime, by, reason):
    for call in (lambda: policy.write(runtime, by=by, reason=reason, heavy_day=5, now=NOW),
                 lambda: policy.reset(runtime, by=by, reason=reason, now=NOW)):
        with pytest.raises(policy.InvalidLimits):
            call()
    assert policy.DOCUMENT_KEY not in runtime.data


def _document(**changes):
    return {"version": 1, "set_at": int(NOW), "set_by": "founder", "reason": "test",
            "expires_at": int(NOW) + 3600, "heavy_day": 100, "heavy_hour": 80,
            "light_day": 40, "plan_share": 0, "coach_share": 0, **changes}


@pytest.mark.parametrize("raw", [
    "", "null", "[]", "{", '"x"', json.dumps(_document(heavy_hour=91)),
    json.dumps(_document(heavy_day=10 ** 9)), json.dumps(_document(heavy_hour=0)),
    json.dumps(_document(expires_at=None)), json.dumps(_document(expires_at=int(NOW) + 49 * 3600)),
    json.dumps(_document(extra=1)), json.dumps(_document(version="1")),
    json.dumps(_document(set_at=int(NOW) + 4000, expires_at=int(NOW) + 5000))])
def test_a_document_written_past_the_command_is_ignored_as_a_whole(runtime, raw, caplog):
    runtime.data[policy.DOCUMENT_KEY] = raw
    with caplog.at_level(logging.ERROR):
        assert policy.effective(runtime, NOW) == policy.configured()
    assert "event=ignored" in caplog.text
    runtime.data[policy.DOCUMENT_KEY] = json.dumps(_document())
    assert policy.effective(runtime, NOW).heavy_hour == 80


def test_without_a_deployed_maximum_a_value_can_only_go_down(runtime, monkeypatch):
    monkeypatch.setattr(policy, "RUNTIME_MAX", dict.fromkeys(policy.LIMIT_NAMES, 0))
    with pytest.raises(policy.InvalidLimits):
        policy.write(runtime, by="founder", reason="more", heavy_day=101, hours=1, now=NOW)
    assert policy.write(runtime, by="founder", reason="less", heavy_day=99, now=NOW)["version"] == 1


def test_an_unreadable_document_refuses_instead_of_guessing(runtime):
    runtime.fail = True
    with pytest.raises(guard.AISpendLimitExceeded) as refused:
        guard.charge("bedrock", feature="coach")
    assert refused.value.scope == "backend"


def test_every_change_is_recorded_and_logged_once_per_process(runtime, caplog):
    with caplog.at_level(logging.WARNING):
        policy.write(runtime, by="founder", reason="first", heavy_day=90, now=NOW)
        spend(3)
        policy.reset(runtime, by="founder", reason="second", now=NOW)
        spend(3)
    assert [(e["action"], e["reason"], e["version"]) for e in policy.history(runtime)] == [
        ("reset", "second", 2), ("set", "first", 1)]
    applied = [r.getMessage() for r in caplog.records if "event=applied" in r.getMessage()]
    assert len(applied) == 2 and "heavy_day=90" in applied[0] and "version=0" in applied[1]
    assert "founder" not in " ".join(applied)


def test_history_is_bounded(runtime, monkeypatch):
    monkeypatch.setattr(policy, "HISTORY_LENGTH", 3)
    for n in range(5):
        policy.write(runtime, by="founder", reason=f"no {n}", heavy_day=90 - n, now=NOW)
    assert [e["reason"] for e in policy.history(runtime)] == ["no 4", "no 3", "no 2"]


def test_the_small_model_has_its_own_ceiling(runtime):
    policy.write(runtime, by="founder", reason="brake", light_day=3, now=NOW)
    assert spend(5, "nutrition", provider="openai") == 3
    assert spend(5) == 5


# ── Protected shares ────────────────────────────────────────────────────────

def signups(redis, count):
    for _ in range(count):
        policy.note_signup(redis, NOW)


def test_without_signups_only_the_coach_share_is_kept(shares):
    # Hour 50: Coach keeps 25, so photos may use 25; the rest stays for Coach.
    assert spend(60, "vision") == 25
    assert spend(60, "coach") == 25


def test_plans_and_coach_cannot_use_up_each_other(shares):
    signups(shares, 20)
    assert spend(60, "coach") == 35                     # 15 (30% of 50) stay for plans
    assert spend(60, "training_plan", subject=2) + spend(60, "nutrition_plan", subject=3) == 15
    assert spend(60, "vision") == 0


def test_plans_cannot_use_up_the_coach_share(shares):
    signups(shares, 20)
    assert sum(spend(8, "training_plan", subject=s) for s in range(100, 130)) == 25
    assert spend(60, "coach") == 25


def test_new_accounts_coach_uses_the_flexible_rest_only(shares):
    signups(shares, 20)
    assert spend(60, "coach", subject="new") == 10      # 50 - 25 Coach - 15 plans
    assert spend(60, "coach") == 25
    assert spend(60, "training_plan", subject=2) == 15


def at_hour(hour):
    return NOW - NOW % 86400 + hour * 3600 + 60


def test_the_plan_share_follows_what_todays_signups_can_still_need(shares, monkeypatch):
    evening = at_hour(20)
    monkeypatch.setattr(guard.time, "time", lambda: evening)
    policy.note_signup(shares, evening)                 # 3 calls / 98% of the day -> 4, not 15
    assert spend(60, "coach") == 46
    assert spend(60, "training_plan", subject=2) == 4


LIMITS = policy.Effective(heavy_day=1000, heavy_hour=1000, light_day=10,
                          plan_share=30, coach_share=50)


def held(lane, *, hour, signups=0, plan=0, coach=0):
    used = {("plan", "d"): plan, ("plan", "h"): 0, ("coach", "d"): coach, ("coach", "h"): 0}
    return policy.held_back(lane, LIMITS, signups, used, at_hour(hour))["d"]


def test_the_usual_day_is_a_complete_rising_curve():
    assert len(policy.USUAL_DAY) == 24 and policy.USUAL_DAY[-1] == 1.0
    assert list(policy.USUAL_DAY) == sorted(policy.USUAL_DAY)
    assert policy.day_left(at_hour(23)) == 0.0 and policy.day_left(at_hour(0)) > 0.99


def test_the_unused_coach_share_is_given_back_during_the_day():
    kept = [held(None, hour=h) for h in range(24)]
    assert kept[0] == 500 and kept == sorted(kept, reverse=True) and kept[23] == 0
    assert 0 < kept[17] < 150                           # after the peak hour most of it is free
    assert held(None, hour=0, coach=450) == 50          # already used calls are never kept twice
    assert held("coach", hour=0) == 0


def test_an_hour_keeps_only_what_coach_usually_needs_in_it():
    def hourly(hour, used_coach=0, **limits):
        effective = policy.Effective(**{**dict(heavy_day=2000, heavy_hour=900, light_day=10,
                                              plan_share=30, coach_share=50), **limits})
        used = {("plan", "d"): 0, ("plan", "h"): 0, ("coach", "d"): 0, ("coach", "h"): used_coach}
        return policy.held_back("plan", effective, 0, used, at_hour(hour))["h"]
    assert hourly(16) == 188                            # peak hour: 15% of 1,000, plus a quarter
    assert hourly(0) == 3 and hourly(16, used_coach=100) == 88 and hourly(16, used_coach=500) == 0
    assert hourly(16, heavy_hour=200) == 100            # never above the share of the hour


def test_signups_are_projected_by_the_pace_so_far():
    assert held("coach", hour=0, signups=10) == 200     # 30 calls / at least 15% of the day
    assert held("coach", hour=16, signups=10) == 41     # 30 / 73%
    assert held("coach", hour=23, signups=10) == 30
    assert held("coach", hour=23, signups=10, plan=30) == 0
    assert held("coach", hour=16, signups=1000) == 300  # never above the share
    assert held("coach", hour=0) == 0


def test_a_share_never_raises_a_ceiling(shares, monkeypatch):
    signups(shares, 100)
    total = sum(spend(20, feature, subject) for _ in range(5) for feature, subject in (
        ("coach", 1), ("training_plan", 2), ("vision", 3), ("coach", "new"), ("nutrition_plan", 4)))
    assert total <= 50
    assert int(shares.data[f"ai:spend:v1:global:heavy:h:{int(NOW // 3600)}"]) == total


def test_a_refused_call_leaves_no_trace_in_any_counter(shares):
    spend(25, "vision")
    before = dict(shares.data)
    assert spend(10, "vision") == 0
    assert shares.data == before


def test_a_coach_turn_is_only_started_with_room_for_all_its_calls(shares):
    signups(shares, 20)
    assert spend(33, "coach") == 33                     # 35 are open to Coach
    with guard.subject_scope(1), guard.coach_turn_opener(True):
        with pytest.raises(guard.AISpendLimitExceeded):
            guard.charge("bedrock", feature="coach")
    assert spend(2, "coach") == 2


def test_the_small_model_has_no_shares(shares):
    assert spend(60, "coach", provider="openai") == 40


def test_parallel_callers_keep_the_ceiling_and_the_shares(shares):
    signups(shares, 20)
    counts, lock = {"vision": 0, "coach": 0, "training_plan": 0}, threading.Lock()

    def worker(feature, subject):
        done = spend(10, feature, subject)
        with lock:
            counts[feature] += done
    threads = [threading.Thread(target=worker, args=(f, s)) for s in range(6)
               for f in counts]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(counts.values()) <= 50
    # A refused neighbour may be counted for an instant: only ever stricter.
    assert counts["vision"] <= 10 and counts["coach"] <= 35 and counts["training_plan"] <= 25


def test_shares_can_be_changed_at_runtime(shares, runtime):
    policy.write(shares, by="founder", reason="no shares", plan_share=0, coach_share=0, now=NOW)
    assert spend(60, "vision") == 50


def test_a_signup_that_cannot_be_counted_never_fails_the_registration(shares, caplog):
    shares.fail = True
    policy.note_signup(shares, NOW)
    assert "signup_not_counted" in caplog.text


@pytest.mark.parametrize("created,expected", [
    (None, False), ("2026-01-01", False), (datetime.fromtimestamp(NOW, timezone.utc), False),
    (datetime.fromtimestamp(NOW, timezone.utc) - timedelta(hours=23, minutes=59), False),
    (datetime.fromtimestamp(NOW, timezone.utc) - timedelta(hours=24), True),
    ((datetime.fromtimestamp(NOW, timezone.utc) - timedelta(days=3)).replace(tzinfo=None), True)])
def test_established_means_a_known_age_of_a_day(created, expected):
    assert policy.is_established(created, NOW) is expected


def test_the_account_age_comes_from_the_authenticated_request_only(app):
    from flask import g
    with app.test_request_context("/"):
        g.mobile_account_id, g.mobile_account_created_at = 7, datetime(2026, 1, 1)
        assert guard._account_created_at(7) == datetime(2026, 1, 1)
        assert guard._account_created_at(8) is None
    assert guard._account_created_at(7) is None


# ── Settings and command ────────────────────────────────────────────────────

@pytest.mark.parametrize("environment", [
    {"AI_SPEND_PLAN_SHARE_PERCENT": "81"}, {"AI_SPEND_COACH_SHARE_PERCENT": "-1"},
    {"AI_SPEND_PLAN_SHARE_PERCENT": "50", "AI_SPEND_COACH_SHARE_PERCENT": "40"},
    {"AI_SPEND_RUNTIME_MAX_HEAVY_PER_DAY": "7501"}, {"AI_SPEND_PLAN_CALLS_PER_SIGNUP": "0"},
    {"AI_SPEND_RUNTIME_MAX_HEAVY_PER_HOUR": "many"}])
def test_invalid_settings_stop_the_start(environment):
    import os
    import subprocess
    import sys
    code = "import app.services.ai_capacity_policy"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            env={**os.environ, **environment})
    assert result.returncode != 0 and "ValueError" in result.stderr


def test_the_command_changes_shows_and_resets(app, runtime):
    run = app.test_cli_runner().invoke
    refused = run(args=["ai-limits", "set", "--day", "500", "--hours", "2", "--by", "founder",
                        "--reason", "too much"])
    assert refused.exit_code != 0 and "REFUSED" in refused.output
    assert run(args=["ai-limits", "set", "--by", "founder", "--reason", "none"]).exit_code != 0
    assert run(args=["ai-limits", "set", "--day", "150", "--hours", "2", "--by", "founder",
                     "--reason", "viral day"]).exit_code == 0
    shown = json.loads(run(args=["ai-limits", "show"]).output)
    assert shown["in_force"]["heavy_day"] == 150 and shown["configured"]["heavy_day"] == 100
    assert shown["highest_allowed"] == {"heavy_day": 200, "heavy_hour": 90, "light_day": 40}
    assert run(args=["ai-limits", "reset", "--by", "founder", "--reason", "over"]).exit_code == 0
    assert json.loads(run(args=["ai-limits", "show"]).output)["in_force"]["version"] == 0
    assert len(run(args=["ai-limits", "history"]).output.splitlines()) == 2


def test_no_http_route_can_change_a_limit(app):
    assert not [rule.rule for rule in app.url_map.iter_rules() if "limit" in rule.rule]
