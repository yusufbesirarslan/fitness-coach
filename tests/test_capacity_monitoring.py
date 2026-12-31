"""Capacity signals (app/services/capacity_monitoring.py) and their alarm template."""
import threading
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.services import ai_gate, ai_spend_guard as guard, capacity_monitoring as cm, runtime_metrics

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def metrics(monkeypatch):
    """Everything that would be sent, without a client or a thread."""
    monkeypatch.setattr(runtime_metrics, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime_metrics, "_ensure_flusher", lambda: None)
    runtime_metrics._drain()
    cm._peak.update(requests=0, db=0)
    cm._level.update(requests=0)
    ai_gate.take_place_peaks()                          # earlier test files leave a peak behind

    def read():
        counters, _timings, gauges = runtime_metrics._drain()
        return {(name, *(value for _key, value in dims)): number
                for source in (counters, gauges) for (name, dims), number in source.items()}
    yield read
    runtime_metrics._drain()


@pytest.mark.parametrize("status,expected", [
    (200, "served"), (201, "served"), (302, "served"), (429, "refused"), (503, "refused"),
    (500, "failed"), (502, "failed"), (400, "declined"), (401, "declined"), (409, "declined")])
def test_an_answer_has_one_meaning(status, expected):
    assert cm.outcome(status) == expected


def test_only_the_named_steps_are_counted_with_the_final_status(app, metrics):
    client = app.test_client()
    client.post("/api/v1/auth/login", json={})
    client.get("/health")
    client.post("/api/v1/unknown", json={})
    steps = {key: value for key, value in metrics().items() if key[0] == "JourneySteps"}
    assert len(steps) == 1 and sum(steps.values()) == 1
    assert next(iter(steps))[2] == "login"


def test_every_step_is_a_real_route(app):
    rules = {(method, rule.rule) for rule in app.url_map.iter_rules() for method in rule.methods}
    assert set(cm.STEPS) <= rules


def test_a_short_overload_between_two_samples_is_still_seen(metrics):
    with ai_gate.blocking_concurrency_slot(0), ai_gate.blocking_concurrency_slot(0):
        pass
    cm.sample()
    assert metrics()["PlacesPeak", "ai"] == 2
    cm.sample()
    assert metrics()["PlacesPeak", "ai"] == 0


def test_a_refusal_at_the_shared_places_is_counted(metrics, monkeypatch):
    full = threading.BoundedSemaphore(1)
    full.acquire()
    monkeypatch.setattr(ai_gate, "_ai_slots", full)
    with pytest.raises(ai_gate.BlockingConcurrencyLimit):
        with ai_gate.blocking_concurrency_slot(0):
            pytest.fail("must not enter")
    assert metrics()["GateRejections", "SHARED-GATE"] == 1


def test_a_request_counts_until_its_answer_is_closed(metrics):
    closed = []

    class Answer(list):
        def close(self):
            closed.append(1)
    body = cm.InFlight(lambda environ, start: Answer([b"x"]))({}, None)
    assert cm._level["requests"] == 1 and list(body) == [b"x"]
    body.close()
    body.close()
    assert cm._level["requests"] == 0 and closed

    def broken(environ, start):
        raise RuntimeError("boom")
    with pytest.raises(RuntimeError):
        cm.InFlight(broken)({}, None)
    assert cm._level["requests"] == 0
    cm.sample()
    assert metrics()["RequestsPeak",] == 1


def test_a_full_database_pool_is_counted_and_still_raises(metrics, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path/'x.db'}", poolclass=cm.CountingQueuePool,
                           pool_size=1, max_overflow=1, pool_timeout=0.05)
    with engine.connect(), engine.connect():
        assert cm.take_peak("db") == 2
        with pytest.raises(PoolTimeout):
            engine.connect()
    assert metrics()["DbPoolTimeouts",] == 1
    assert isinstance(engine.pool.recreate(), cm.CountingQueuePool)
    engine.dispose()


def test_the_shared_limit_reports_how_full_it_is(metrics, monkeypatch):
    from tests.test_ai_capacity_policy import FakeRedis
    fake = FakeRedis()
    monkeypatch.setattr(guard, "ENABLED", True)
    monkeypatch.setattr(guard, "_get_redis", lambda: fake)
    monkeypatch.setattr(guard, "LIMITS", {("global", "heavy", "d"): 40, ("global", "heavy", "h"): 20})
    for _ in range(5):
        guard.charge("bedrock", feature="vision")
    seen = metrics()
    assert seen["AiLimitUsedPercent", "day"] == 12.5 and seen["AiLimitUsedPercent", "hour"] == 25


def test_a_broken_signal_never_breaks_a_request(app, monkeypatch):
    monkeypatch.setattr(runtime_metrics, "increment",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("metrics down")))
    assert app.test_client().post("/api/v1/auth/login", json={}).status_code < 500


# ── Alarm template ──────────────────────────────────────────────────────────

class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: {suffix: (
    loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode)
    else loader.construct_sequence(node, deep=True))})


def _alarms():
    text = (ROOT / "infra/capacity-monitoring/template.yaml").read_text(encoding="utf-8")
    return yaml.load(text, _Loader)["Resources"]


def test_every_alarm_reads_a_signal_the_code_sends():
    dimensions = {
        "JourneySteps": {(("Outcome", o), ("Step", s)) for o in cm.OUTCOMES for s in cm.STEPS.values()},
        "AiLimitUsedPercent": {(("Window", w),) for w in ("day", "hour")},
        "PlacesPeak": {(("Kind", k),) for k in ("ai", "scrape", "auth")},
        "RequestsPeak": {()}, "DbPoolTimeouts": {()}}
    seen = 0
    for resource in _alarms().values():
        p = resource["Properties"]
        parts = [m["MetricStat"]["Metric"] for m in p["Metrics"] if "MetricStat" in m] if "Metrics" in p else [p]
        for part in parts:
            key = tuple(sorted((d["Name"], d["Value"]) for d in part.get("Dimensions", [])))
            assert key in dimensions[part["MetricName"]]
            seen += 1
    assert seen == 11


def test_alarms_are_alarms_only_and_start_silent():
    text = (ROOT / "infra/capacity-monitoring/template.yaml").read_text(encoding="utf-8")
    alarms = _alarms()
    assert {r["Type"] for r in alarms.values()} == {"AWS::CloudWatch::Alarm"} and len(alarms) == 7
    assert yaml.load(text, _Loader)["Parameters"]["ActionsEnabled"]["Default"] == "false"
