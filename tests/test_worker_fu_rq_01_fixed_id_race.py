"""FU-RQ-01: fixed-id worker ticks vs the rq 2.10.0 execution-heartbeat race.

Records 62U (KeyError, executions.py:65) and 71E (ValueError, executions.py:64).
The worker's parent heartbeat can recreate a run's execution record after the
work horse deleted it. The next run of the SAME job id then crashed the worker
when its success path deleted the job (result_ttl=0). These tests enqueue
through the real worker ticks, drive rq's own success path on fakeredis, and
recreate both observed record states. The control test proves the scenario
reaches the crash when result_ttl is 0, so the fix test cannot pass vacuously.

    python -m pytest tests/test_worker_fu_rq_01_fixed_id_race.py -v
"""
import fakeredis
import pytest
from rq import Queue, Worker
from rq.utils import now

import worker
from app import jobs

TICKS = {
    "axisai-product-analytics-pass-v2": worker._product_analytics_tick,
    "axisai-weekly-review-scan-v1": worker._weekly_review_tick,
}
# Record states a racing heartbeat leaves behind for the next same-id run.
PARTIAL_HASH = "partial_hash"          # 0-90 s: hash holds only last_heartbeat -> KeyError
EXPIRED_HASH = "expired_hash"          # 90-150 s: hash gone, registry entry live -> ValueError
CRASH = {PARTIAL_HASH: KeyError, EXPIRED_HASH: ValueError}


@pytest.fixture
def rq_env(monkeypatch):
    redis = fakeredis.FakeStrictRedis()
    queue = Queue(jobs.QUEUE_NAME, connection=redis)
    monkeypatch.setattr(jobs, "get_queue", lambda: queue)
    return redis, queue, Worker([queue], connection=redis)


def _tick_and_finish(tick, queue, rq_worker):
    """One real tick enqueue, then rq's success path (the task body is not run)."""
    tick(-1000.0, 0.0)
    job, _ = rq_worker.dequeue_job_and_maintain_ttl(1)
    rq_worker.prepare_execution(job)
    rq_worker.prepare_job_execution(job)
    job.started_at = job.ended_at = now()
    execution = rq_worker.execution
    rq_worker.handle_job_success(job, queue, queue.started_job_registry)
    return job, execution


def _second_run_after_race(redis, queue, rq_worker, job_id, state):
    tick = TICKS[job_id]
    job, execution = _tick_and_finish(tick, queue, rq_worker)
    # The parent's monitoring heartbeat lands just after the horse's delete.
    rq_worker.execution = execution
    rq_worker.maintain_heartbeats(job)
    rq_worker.execution = None
    assert redis.hkeys(execution.key) == [b"last_heartbeat"]
    if state == EXPIRED_HASH:
        redis.delete(execution.key)                     # its ~90 s TTL elapsed
        assert redis.zscore(f"rq:executions:{job_id}", execution.id) is not None
    redis.delete(f"rq:job:{job_id}")                    # result_ttl elapsed (no-op at 0)
    return _tick_and_finish(tick, queue, rq_worker)


@pytest.mark.parametrize("state", [PARTIAL_HASH, EXPIRED_HASH])
@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_same_id_run_after_racing_heartbeat_does_not_crash(rq_env, job_id, state):
    redis, queue, rq_worker = rq_env
    job, _ = _second_run_after_race(redis, queue, rq_worker, job_id, state)
    assert job.id == job_id and job.get_status() == "finished"
    assert 0 < redis.ttl(f"rq:job:{job_id}") <= worker.FIXED_ID_JOB_RESULT_TTL_SECONDS


@pytest.mark.parametrize("state", [PARTIAL_HASH, EXPIRED_HASH])
@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_control_result_ttl_zero_reproduces_the_crash(rq_env, monkeypatch, job_id, state):
    redis, queue, rq_worker = rq_env
    monkeypatch.setattr(worker, "FIXED_ID_JOB_RESULT_TTL_SECONDS", 0)
    with pytest.raises(CRASH[state]):
        _second_run_after_race(redis, queue, rq_worker, job_id, state)


@pytest.mark.parametrize("job_id", sorted(TICKS))
def test_fixed_id_ticks_keep_dedup_and_failure_semantics(rq_env, job_id):
    redis, queue, rq_worker = rq_env
    TICKS[job_id](-1000.0, 0.0)
    TICKS[job_id](-1000.0, 0.0)                         # duplicate wakeup collapses
    assert queue.job_ids == [job_id]
    job = queue.fetch_job(job_id)
    assert job.result_ttl == worker.FIXED_ID_JOB_RESULT_TTL_SECONDS
    assert job.failure_ttl == 0                         # R6 FailedJobRegistry inputs unchanged
    assert 0 < worker.FIXED_ID_JOB_RESULT_TTL_SECONDS < min(
        worker.WEEKLY_REVIEW_INTERVAL_SECONDS, worker.PRODUCT_ANALYTICS_INTERVAL_SECONDS)
