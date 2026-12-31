"""Capacity signals: are people served, and if not, which limit stopped them?

Everything here writes into the `runtime_metrics` buffer (no network on the
request path; no-op while RUNTIME_METRICS_ENABLED=0) and never raises.

- `JourneySteps{Step, Outcome}`: sign-up, sign-in, plans and Coach, counted from
  the answer the client received. `refused` = 429/503, `failed` = every other
  error of ours (5xx) and a plan that could not be made; a client mistake
  (wrong code, wrong password) is `declined`, never a capacity problem.
- `…Peak` gauges: the highest value SINCE THE LAST sample. A plain sample every
  60 s misses a 10-second overload almost always.
- `DbPoolTimeouts`: a thread waited the full pool wait and got no connection.
- `AiLimitUsedPercent{Window}`: the shared large-model limit, from the counts
  every attempt already has in hand. No AI traffic, no value.

No user, address, text or path in any dimension.
"""
import threading

from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.pool import QueuePool

from app.services import runtime_metrics

# (method, rule) -> step. Closed list: a new route adds no series by itself.
STEPS = {
    ("POST", "/api/v1/auth/register"): "register",
    ("POST", "/api/v1/auth/verify"): "verify",
    ("POST", "/api/v1/auth/login"): "login",
    ("POST", "/api/v1/training/plans"): "training_plan",
    ("POST", "/api/v1/nutrition/plan/generate"): "nutrition_plan",
    ("POST", "/api/v1/coach/messages"): "coach",
}
OUTCOMES = ("served", "refused", "failed", "declined")

_lock = threading.Lock()
_level = {"requests": 0}
_peak = {"requests": 0, "db": 0}


def outcome(status):
    if status < 400:
        return "served"
    if status in (429, 503):
        return "refused"
    return "failed" if status >= 500 else "declined"


def _count_step(response):
    try:
        from flask import request
        rule = request.url_rule.rule if request.url_rule is not None else None
        step = STEPS.get((request.method, rule))
        if step is not None:
            runtime_metrics.increment("JourneySteps", dimensions={
                "Step": step, "Outcome": outcome(response.status_code)})
    except Exception:
        pass
    return response


def _raise_peak(kind, value):
    with _lock:
        if value > _peak[kind]:
            _peak[kind] = value


def take_peak(kind, now_value=0):
    """Highest value since the last call, then start again from the current one."""
    with _lock:
        value, _peak[kind] = max(_peak[kind], now_value), now_value
    return value


class InFlight:
    """Requests that hold a thread, until the server has sent the whole answer."""

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        with _lock:
            _level["requests"] += 1
            _peak["requests"] = max(_peak["requests"], _level["requests"])
        done = threading.Event()

        def leave():
            if not done.is_set():
                done.set()
                with _lock:
                    _level["requests"] -= 1
        try:
            body = self.app(environ, start_response)
        except BaseException:
            leave()
            raise
        return _Body(body, leave)


class _Body:
    def __init__(self, body, leave):
        self._body, self._leave = body, leave

    def __iter__(self):
        return iter(self._body)

    def close(self):
        try:
            if hasattr(self._body, "close"):
                self._body.close()
        finally:
            self._leave()


class CountingQueuePool(QueuePool):
    """The unchanged SQLAlchemy pool that also counts full waits and its peak."""

    def connect(self):
        try:
            connection = super().connect()
        except PoolTimeout:
            runtime_metrics.increment("DbPoolTimeouts")
            raise
        _raise_peak("db", self.checkedout())
        return connection


def note_limit_use(window, count, limit):
    """Called for every large-model attempt; `window` is "day" or "hour"."""
    try:
        if limit > 0:
            runtime_metrics.set_gauge("AiLimitUsedPercent", round(100 * count / limit, 1),
                                      dimensions={"Window": window})
    except Exception:
        pass


def sample():
    """Runs on the metrics thread before each flush; reads process memory only."""
    from app.services import ai_gate
    for kind, value in ai_gate.take_place_peaks().items():
        runtime_metrics.set_gauge("PlacesPeak", value, dimensions={"Kind": kind})
    with _lock:
        running = _level["requests"]
    runtime_metrics.set_gauge("RequestsPeak", take_peak("requests", running))


def install(app):
    """Flask runs response hooks in reverse order, so index 0 sees the status last.

    A WSGI layer outside Flask (consent publication) can still replace an answer;
    that rare case is counted with the status it had here.
    """
    app.after_request_funcs.setdefault(None, []).insert(0, _count_step)
    app.wsgi_app = InFlight(app.wsgi_app)
