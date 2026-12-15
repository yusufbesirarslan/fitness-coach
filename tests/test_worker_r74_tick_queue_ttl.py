"""Record 74: a fixed-id tick that expires while queued becomes a silent rq failure.

Production (12-14/12-15, T2 host read): one-entry Queue-Failed-Jobs episodes
about once an hour, with zero failed runs in the worker log. rq 2.10.0 cause:

1. a fixed-id tick waits in the queue with ``ttl`` 60 s;
2. the single worker stays busy with another job for over 60 s, the job hash
   expires, and the id stays in the list;
3. ``Queue.dequeue_any`` (LMOVE path, Redis >= 6.2) moves the dead id to the
   intermediate queue, gets ``NoSuchJobError`` and skips it;
4. the next tick with the same id is enqueued (``unique`` passes: no hash);
5. two maintenance passes later ``IntermediateQueue.cleanup`` FAILS that new,
   never-run tick (DEBUG log only) and ``failure_ttl=0`` deletes it.

If the next wakeup lands BEFORE the worker reaches the dead id, the id is
listed twice and the replacement tick runs twice instead.

These tests run both orderings through the real worker ticks and rq's own
worker loop (``SimpleWorker.work``) on fakeredis, with rq's version probe
forced to the production LMOVE path. Fakeredis cannot move a clock, so the
worker's busy span is modelled by shortening the queued job's remaining TTL.
The fix is checked at the documented 1800 s backlog (erasure retry and daily
maintenance, 900 s each, offered in the same hourly iteration). Controls at
ttl 60 (production, record 74) and ttl 1200 (the reviewed 08eb0ad9 value)
reproduce the failure for both orderings, so the fix tests cannot pass
vacuously. No ttl makes an unbounded backlog safe; a wait over the ttl still
takes one of the two failure paths.

    python -m pytest tests/test_worker_r74_tick_queue_ttl.py -v
"""
import logging
from datetime import timedelta

import fakeredis
import pytest
import rq.queue
from rq import Queue, SimpleWorker
from rq.exceptions import DuplicateJobError
from rq.job import Job
from rq.registry import FailedJobRegistry
from rq.utils import now

import worker
from app import jobs
from app.jobs import tasks

TICKS = {
    "axisai-product-analytics-pass-v2": (worker._product_analytics_tick, "run_product_analytics_pass", 300,
                                         worker.PRODUCT_ANALYTICS_INTERVAL_SECONDS),
    "axisai-weekly-review-scan-v1": (worker._weekly_review_tick, "process_weekly_checkin_reviews", 240,
                                     worker.WEEKLY_REVIEW_INTERVAL_SECONDS),
}
ALL_TICKS = ("_retention_tick", "_health_erasure_tick", "_weekly_review_tick",
             "_product_analytics_tick", "_daily_maintenance_tick")
LONGEST_JOB_SECONDS = 900          # erasure retry and daily maintenance timeouts
DOCUMENTED_BACKLOG_SECONDS = 2 * LONGEST_JOB_SECONDS   # both, offered in one hourly iteration
RECORD_74_TTL = 60                 # the production value before this fix
REVIEWED_TTL = 1200                # 08eb0ad9, held by the independent review (P2)
ORDERINGS = ("replacement_before_dequeue", "dequeue_before_replacement")


@pytest.fixture
def rq_env(monkeypatch):
    redis = fakeredis.FakeStrictRedis()
    queue = Queue(jobs.QUEUE_NAME, connection=redis)
    monkeypatch.setattr(jobs, "get_queue", lambda: queue)
    # Production Redis takes the LMOVE + intermediate-queue path; fakeredis
    # reports 5.0.9 and would take the LPOP path that never shows the bug.
    monkeypatch.setattr(rq.queue, "get_version", lambda connection: (7, 2, 0))
    # rq's real perform path runs; only the task body is replaced by a record
    # of which job ran (the bodies need PostgreSQL and are not under test).
    runs = []
    monkeypatch.setattr(Job, "_execute", lambda job: runs.append(job.id))
    return redis, queue, runs


def _elapse(redis, job_id, seconds):
    """Model ``seconds`` of wall time on the job hash's remaining TTL."""
    key = Job.key_for(job_id)
    left = redis.ttl(key)
    if left < 0:
        return
    if left <= seconds:
        redis.delete(key)
    else:
        redis.expire(key, left - seconds)


def _work(queue):
    """rq's real worker loop until the queue is empty; no startup maintenance
    (a long-running worker is mid-interval when the tick lands)."""
    rq_worker = SimpleWorker([queue], connection=queue.connection)
    rq_worker.last_cleaned_at = now()
    rq_worker.work(burst=True, logging_level="INFO")    # production LOG_LEVEL
    return rq_worker


def _maintenance_twice(redis, queue, rq_worker, job_id):
    """Two maintenance passes over one minute apart, as in production (10 min)."""
    rq_worker.clean_registries()
    first_seen = queue.intermediate_queue.get_first_seen_key(job_id)
    if redis.exists(first_seen):
        redis.set(first_seen, (now() - timedelta(minutes=10)).timestamp())
    rq_worker.clean_registries()


def _backlog_sequence(redis, queue, job_id, busy_seconds, ordering):
    """Returns the queued ids the worker meets when it frees."""
    tick, _, _, interval = TICKS[job_id]
    tick(-1000.0, 0.0)                                  # 1. tick queued
    if ordering == "replacement_before_dequeue":        # 2. worker busy elsewhere;
        for _ in range(busy_seconds // interval):       #    every wakeup lands first
            _elapse(redis, job_id, interval)
            tick(-1000.0, 0.0)
    else:                                               #    no wakeup between expiry
        _elapse(redis, job_id, busy_seconds)            #    and dequeue
    ids_at_dequeue = queue.job_ids
    rq_worker = _work(queue)                            # 3. worker frees, dequeues
    _elapse(redis, job_id, 15)                          #    result_ttl (5 s) passes
    tick(-1000.0, 0.0)                                  # 4. next same-id tick
    _maintenance_twice(redis, queue, rq_worker, job_id) # 5. maintenance
    return ids_at_dequeue


@pytest.mark.parametrize("ordering", ORDERINGS)
@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_tick_survives_the_documented_backlog_and_runs_once(rq_env, job_id, ordering):
    redis, queue, runs = rq_env
    ids_at_dequeue = _backlog_sequence(redis, queue, job_id, DOCUMENTED_BACKLOG_SECONDS, ordering)
    assert ids_at_dequeue == [job_id]                   # listed once: no duplicate run
    assert runs == [job_id]                             # the delayed tick ran exactly once
    assert FailedJobRegistry(queue=queue).get_job_count(cleanup=False) == 0
    assert redis.lrange(queue.intermediate_queue_key, 0, -1) == []
    assert queue.job_ids == [job_id]                    # the next tick is still queued
    _work(queue)
    assert runs == [job_id, job_id]


@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_control_record_74_ttl_reproduces_the_silent_failed_job(rq_env, monkeypatch, caplog, job_id):
    redis, queue, runs = rq_env
    monkeypatch.setattr(worker, "FIXED_ID_TICK_QUEUE_TTL_SECONDS", RECORD_74_TTL)
    caplog.set_level(logging.INFO)
    _backlog_sequence(redis, queue, job_id, RECORD_74_TTL + 1, "dequeue_before_replacement")
    assert runs == []                                   # neither tick ever ran
    assert FailedJobRegistry(queue=queue).get_job_count(cleanup=False) == 1
    assert queue.job_ids == [] and not redis.exists(Job.key_for(job_id))
    # Silent at production log level: rq's INFO lines are captured (the
    # maintenance passes), yet nothing at WARNING or above and no failure line.
    rq_lines = [r for r in caplog.records if r.name.startswith("rq")]
    assert any("cleaning registries" in r.getMessage() for r in rq_lines)
    assert not [r for r in rq_lines if r.levelno >= logging.WARNING]
    assert not [r for r in rq_lines if "fail" in r.getMessage().lower()]


@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_control_reviewed_ttl_dequeue_first_fails_a_never_run_tick(rq_env, monkeypatch, job_id):
    redis, queue, runs = rq_env
    monkeypatch.setattr(worker, "FIXED_ID_TICK_QUEUE_TTL_SECONDS", REVIEWED_TTL)
    _backlog_sequence(redis, queue, job_id, DOCUMENTED_BACKLOG_SECONDS, "dequeue_before_replacement")
    assert runs == []                                   # neither tick ever ran
    assert FailedJobRegistry(queue=queue).get_job_count(cleanup=False) == 1
    assert queue.job_ids == [] and not redis.exists(Job.key_for(job_id))


@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_control_reviewed_ttl_replacement_first_runs_the_tick_twice(rq_env, monkeypatch, job_id):
    redis, queue, runs = rq_env
    monkeypatch.setattr(worker, "FIXED_ID_TICK_QUEUE_TTL_SECONDS", REVIEWED_TTL)
    ids_at_dequeue = _backlog_sequence(redis, queue, job_id, DOCUMENTED_BACKLOG_SECONDS, "replacement_before_dequeue")
    assert ids_at_dequeue == [job_id, job_id]           # dead id + replacement
    assert runs == [job_id, job_id]                     # duplicate execution
    assert FailedJobRegistry(queue=queue).get_job_count(cleanup=False) == 0


@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_wakeups_while_the_tick_waits_collapse_to_one_run(rq_env, job_id):
    redis, queue, runs = rq_env
    tick, _, _, interval = TICKS[job_id]
    tick(-1000.0, 0.0)
    for _ in range(DOCUMENTED_BACKLOG_SECONDS // interval):
        _elapse(redis, job_id, interval)
        tick(-1000.0, 0.0)                              # DuplicateJobError, swallowed
    assert queue.job_ids == [job_id]
    with pytest.raises(DuplicateJobError):              # the hash is what dedups
        queue.enqueue_call(tasks.process_weekly_checkin_reviews, job_id=job_id, unique=True)
    _work(queue)
    assert runs == [job_id]


@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_queue_ttl_only_bounds_the_wait_and_keeps_tick_semantics(rq_env, job_id):
    redis, queue, runs = rq_env
    tick, task_name, timeout, _ = TICKS[job_id]
    tick(-1000.0, 0.0)
    job = queue.fetch_job(job_id)
    assert job.ttl == worker.FIXED_ID_TICK_QUEUE_TTL_SECONDS
    assert job.timeout == timeout                       # execution timeout unchanged
    assert job.result_ttl == worker.FIXED_ID_JOB_RESULT_TTL_SECONDS   # FU-RQ-01 kept
    assert job.failure_ttl == 0                         # R6 FailedJobRegistry inputs kept
    assert job.func_name == f"app.jobs.tasks.{task_name}"
    assert job.args == () and job.kwargs == {}          # no payload that could go stale
    assert 0 < redis.ttl(Job.key_for(job_id)) <= worker.FIXED_ID_TICK_QUEUE_TTL_SECONDS
    _work(queue)
    assert runs == [job_id]
    # Once it ran, the queue ttl is gone; only the 5 s result_ttl applies.
    assert 0 < redis.ttl(Job.key_for(job_id)) <= worker.FIXED_ID_JOB_RESULT_TTL_SECONDS


def test_queue_ttl_outlasts_the_documented_backlog(monkeypatch):
    calls = []

    class RecordingQueue:
        def enqueue_call(self, func, **kwargs):
            calls.append((func.__name__, kwargs))

    monkeypatch.setattr(jobs, "get_queue", lambda: RecordingQueue())
    for name in ALL_TICKS:
        getattr(worker, name)(-1e9, 0.0)
    assert len(calls) == len(ALL_TICKS)
    longest = max(kwargs["timeout"] for _, kwargs in calls)
    assert longest == LONGEST_JOB_SECONDS
    # The documented backlog: the two longest jobs (erasure retry, daily
    # maintenance) are offered in the same iteration and run back to back.
    hourly = [name for name, kwargs in calls if kwargs["timeout"] == longest]
    assert len(hourly) == 2 and DOCUMENTED_BACKLOG_SECONDS == 2 * longest
    assert worker.FIXED_ID_TICK_QUEUE_TTL_SECONDS > DOCUMENTED_BACKLOG_SECONDS
    fixed = {kwargs["job_id"]: kwargs for _, kwargs in calls if kwargs.get("unique")}
    assert set(fixed) == set(TICKS)
    assert all(kwargs["ttl"] == worker.FIXED_ID_TICK_QUEUE_TTL_SECONDS for kwargs in fixed.values())
    # Cadence unchanged.
    assert (worker.WEEKLY_REVIEW_INTERVAL_SECONDS, worker.PRODUCT_ANALYTICS_INTERVAL_SECONDS) == (15, 60)
