"""FitX RQ worker entrypoint (Sprint 4 WS8).

Docker compose 'worker' servisi bunu koşar: `python worker.py`. Redis'e bağlanır,
AI iş kuyruğunu (fitx:ai) tüketir ve periyodik canlılık heartbeat'i yazar
(/health?deep=1 bilgilendirici alanı).

- Linux/prod (konteyner): fork'lu `rq.Worker`.
- Windows/dev: fork yok → `rq.SimpleWorker` (RQ_SIMPLE_WORKER=1 ya da win32).

REDIS_URL yoksa ya da rq kurulu değilse hızlı ve GÖRÜNÜR biçimde çıkar (exit 1);
compose restart backoff'u yönetir. Prod'da REDIS_URL zaten zorunludur.
"""
import logging
import os
import sys
import threading
import time
import uuid

logging.basicConfig(level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(),
                                  logging.INFO))
_log = logging.getLogger("fitx.worker")


PROXY_SAMPLE_INTERVAL_SECONDS = 600
# FatSecret 24h retention pass (app/services/provider_retention.py). Values are
# removed at 22h (EXPIRY_MARGIN = 2h, many times this interval), so a value is
# gone before its deadline even when an enqueue waits behind other jobs.
RETENTION_INTERVAL_SECONDS = 300
# F01 withdrawal erasure retry (app/services/health_erasure.py, A1 = O2-B). The
# withdrawal request erases at once; this only finishes ones that failed, so an
# hourly pass keeps the 30-day bound with no dependence on user traffic.
HEALTH_ERASURE_INTERVAL_SECONDS = 3600
WEEKLY_REVIEW_INTERVAL_SECONDS = 15
# Product analytics v2 (app/services/product_analytics/pipeline.py): retention
# cleanup (rotation + synchronous local erasure, outbox expiry, event-age
# backstop), then first-party capture only while the flag is ON. Enqueued every
# interval, flag ON or OFF (first-party pivot, #547 c7284587020 F3).
PRODUCT_ANALYTICS_INTERVAL_SECONDS = 60
# FU-RQ-01 (rq 2.10.0, records 62U/71E): the parent's 30 s heartbeat can land
# just after the work horse deletes its execution record and recreate a partial
# one (TTL ~90 s, registry entry +60 s). A later run of the SAME fixed job id
# whose success path deletes the job (result_ttl=0) then reads that record and
# raises KeyError (partial hash) or ValueError (expired hash, live registry
# entry), and the worker process exits. A small positive result_ttl makes the
# success path expire the job instead of deleting it, so that read never
# happens. 5 s is below both tick intervals: duplicate wakeups still collapse
# on the job id, and a tick landing within 5 s of a run's end waits one more
# interval. failure_ttl stays 0 (R6 FailedJobRegistry inputs unchanged).
FIXED_ID_JOB_RESULT_TTL_SECONDS = 5
# Record 74 (rq 2.10.0): ``ttl`` bounds only how long a tick may WAIT in the
# queue (``Job.perform`` persists the hash once it runs). A tick whose hash
# expires while its id is still listed is either never run and FAILED (the
# worker reaches the dead id first: ``dequeue_any`` moves it to the
# intermediate queue and skips it, and a later maintenance pass fails the next
# same-id tick; failure_ttl 0, DEBUG log only, one Queue-Failed-Jobs episode)
# or run TWICE (the next wakeup enqueues a replacement first, so the id is
# listed twice). Supported envelope: a wait of up to 2100 s, the documented
# 1800 s backlog (erasure retry and daily maintenance, 900 s timeout each,
# offered in the same hourly iteration) plus 300 s margin. A longer wait still
# takes one of those two paths. A tick waiting over 1200 s counts toward the
# unchanged M2 oldest-job-age alarm (>1200 s for 3 min).
# unique=True keeps one queued tick per id; cadence and timeouts unchanged.
FIXED_ID_TICK_QUEUE_TTL_SECONDS = 2100
# Daily maintenance without user traffic (Support founder receipt 10: the
# 12-month Support deadline must not depend on requests). Every hour the
# worker offers the EXISTING daily pass; the job claims the SAME fleet-wide
# daily lock the request path uses (app.hooks._purge_throttle_passed), so it
# still runs at most once a day, whichever trigger comes first.
DAILY_MAINTENANCE_INTERVAL_SECONDS = 3600


def _sample_fatsecret_safely():
    """Run the optional proxy sample so nothing can propagate to the caller.

    The heartbeat daemon owns the #251 worker-liveness contract. It is a bare
    `while` loop in a thread: an exception escaping here does not skip ONE
    sample, it ends the thread, and every FUTURE heartbeat write is lost. The
    worker then reads dead in /health?deep=1 while it is still consuming jobs.
    FatSecret is an OPTIONAL dependency and must never have that power.
    """
    from app.jobs.tasks import sample_fatsecret_proxy
    try:
        sample_fatsecret_proxy()
    except Exception:
        _log.warning("FatSecret ornegi basarisiz — heartbeat devam ediyor",
                     exc_info=True)


def _heartbeat_tick(last_proxy_sample, now):
    """One heartbeat iteration; returns the next ``last_proxy_sample``.

    The heartbeat write comes FIRST and is independent of the optional sample.
    The timestamp advances even when the sample fails, so a persistently broken
    proxy is probed on its own interval instead of on every tick."""
    from app.jobs import record_worker_heartbeat
    record_worker_heartbeat()
    if now - last_proxy_sample < PROXY_SAMPLE_INTERVAL_SECONDS:
        return last_proxy_sample
    _sample_fatsecret_safely()
    return now


def _retention_tick(last_retention, now):
    """Enqueue the retention pass on its own interval; never raise.

    Only an ENQUEUE happens on this thread: the pass itself runs as an ordinary
    job in the forked work horse (fresh app/DB per job, as every job does), so
    no database connection is opened in the long-lived parent process. If the
    queue cannot be reached nothing runs inline here; the next tick retries.
    Returns the next ``last_retention``.
    """
    if now - last_retention < RETENTION_INTERVAL_SECONDS:
        return last_retention
    try:
        from app.jobs import get_queue
        from app.jobs.tasks import expire_provider_nutrition
        queue = get_queue()
        if queue is not None:
            queue.enqueue_call(expire_provider_nutrition,
                               timeout=240, ttl=RETENTION_INTERVAL_SECONDS,
                               result_ttl=0, failure_ttl=86400)
    except Exception:
        _log.warning("Saklama gecisi kuyruga atilamadi — sonraki tikte denenecek",
                     exc_info=True)
    return now


def _health_erasure_tick(last_erasure, now):
    """Enqueue the pending-erasure retry on its own interval; never raise.

    Same contract as ``_retention_tick``: only an enqueue happens here, the
    retry runs as an ordinary job in the work horse, and an unreachable queue
    runs nothing inline (the next tick retries). Returns the next
    ``last_erasure``.
    """
    if now - last_erasure < HEALTH_ERASURE_INTERVAL_SECONDS:
        return last_erasure
    try:
        from app.jobs import get_queue
        from app.jobs.tasks import retry_health_erasures
        queue = get_queue()
        if queue is not None:
            retry_slot = int(time.time() // HEALTH_ERASURE_INTERVAL_SECONDS)
            queue.enqueue_call(retry_health_erasures,
                               kwargs={"retry_slot": retry_slot},
                               job_id=f"f01-erasure-retry-{retry_slot}-{uuid.uuid4().hex}",
                               description="axisai.f01.erasure-retry.v1",
                               timeout=900, ttl=HEALTH_ERASURE_INTERVAL_SECONDS,
                               result_ttl=7200, failure_ttl=86400)
    except Exception:
        _log.warning("Saglik verisi silme yeniden denemesi kuyruga atilamadi — "
                     "sonraki tikte denenecek", exc_info=True)
    return now


def _weekly_review_tick(last_review, now):
    if now - last_review < WEEKLY_REVIEW_INTERVAL_SECONDS:
        return last_review
    try:
        from app.jobs import get_queue
        from app.jobs.tasks import process_weekly_checkin_reviews
        from rq.exceptions import DuplicateJobError
        queue = get_queue()
        if queue is not None:
            try:
                queue.enqueue_call(
                    process_weekly_checkin_reviews, timeout=240,
                    job_id="axisai-weekly-review-scan-v1", unique=True,
                    ttl=FIXED_ID_TICK_QUEUE_TTL_SECONDS,
                    result_ttl=FIXED_ID_JOB_RESULT_TTL_SECONDS, failure_ttl=0,
                    description="axisai.weekly-review.scan.v1",
                )
            except DuplicateJobError:
                pass
    except Exception as error:
        _log.warning("weekly_review event=wakeup_failed type=%s", type(error).__name__)
    return now


def _product_analytics_wanted(environ=os.environ):
    """Always: the first-party store's retention and erasure obligations
    (subject rotation with synchronous local deletion, the 48 h outbox expiry
    and the event-age backstop) must keep running whether capture is ON or OFF
    (#547 c7284587020 F3), so the flag alone never stretches retention. The
    pass is a cheap no-op on empty tables and reads no vendor configuration."""
    del environ
    return True


def _product_analytics_tick(last_pass, now):
    """Enqueue ONE analytics pass; duplicate wakeups collapse on the job id."""
    if now - last_pass < PRODUCT_ANALYTICS_INTERVAL_SECONDS:
        return last_pass
    try:
        if _product_analytics_wanted():
            from app.jobs import get_queue
            from app.jobs.tasks import run_product_analytics_pass
            from rq.exceptions import DuplicateJobError
            queue = get_queue()
            if queue is not None:
                try:
                    queue.enqueue_call(
                        run_product_analytics_pass, timeout=300,
                        job_id="axisai-product-analytics-pass-v2", unique=True,
                        ttl=FIXED_ID_TICK_QUEUE_TTL_SECONDS,
                        result_ttl=FIXED_ID_JOB_RESULT_TTL_SECONDS, failure_ttl=0,
                        description="axisai.product-analytics.pass.v2",
                    )
                except DuplicateJobError:
                    pass
    except Exception as error:
        _log.warning("product_analytics event=wakeup_failed type=%s", type(error).__name__)
    return now


def _daily_maintenance_tick(last_offer, now):
    """Enqueue the traffic-independent daily maintenance offer; never raise.

    Same contract as ``_health_erasure_tick``: only an enqueue happens here.
    A lost or failed offer is retried on the next hourly tick; once the day's
    lock is taken the offer is a no-op until it expires."""
    if now - last_offer < DAILY_MAINTENANCE_INTERVAL_SECONDS:
        return last_offer
    try:
        from app.jobs import get_queue
        from app.jobs.tasks import run_scheduled_daily_maintenance
        queue = get_queue()
        if queue is not None:
            queue.enqueue_call(run_scheduled_daily_maintenance,
                               timeout=900, ttl=DAILY_MAINTENANCE_INTERVAL_SECONDS,
                               result_ttl=0, failure_ttl=86400,
                               description="axisai.daily-maintenance.offer.v1")
    except Exception as error:
        _log.warning("daily_maintenance event=offer_failed type=%s", type(error).__name__)
    return now


def _monitoring_tick(sampler, now):
    """R6 M1/M2: publish worker liveness + queue health; never raise.

    Redis only (no database connection in this long-lived parent). Without
    Redis nothing is published, which the M1 alarm treats as breaching.
    """
    try:
        from app.jobs import _rq_connection, get_queue
        sampler.tick(now, get_queue, _rq_connection)
    except Exception:
        _log.warning("Izleme ornegi basarisiz — heartbeat devam ediyor", exc_info=True)


def _start_heartbeat():
    """Heartbeat'i arka-plan daemon thread'de TTL/2'de bir tazele. Boşta (job yok)
    worker bile canlı görünsün diye — RQ'nun kendi worker-heartbeat'i bizim
    bilgilendirici anahtarımızı yazmaz."""
    from app.jobs import WORKER_HEARTBEAT_TTL
    from app.services.release_monitoring import SAMPLE_INTERVAL_SECONDS, WorkerSampler
    stop = threading.Event()
    sampler = WorkerSampler()

    def _loop():
        last_proxy_sample = 0.0
        last_retention = -float(RETENTION_INTERVAL_SECONDS)
        last_erasure = -float(HEALTH_ERASURE_INTERVAL_SECONDS)
        last_review = -float(WEEKLY_REVIEW_INTERVAL_SECONDS)
        last_analytics = -float(PRODUCT_ANALYTICS_INTERVAL_SECONDS)
        last_maintenance = -float(DAILY_MAINTENANCE_INTERVAL_SECONDS)
        while not stop.is_set():
            last_proxy_sample = _heartbeat_tick(last_proxy_sample,
                                                time.monotonic())
            # Observe existing backlog before this iteration adds scheduled work.
            _monitoring_tick(sampler, time.monotonic())
            last_retention = _retention_tick(last_retention, time.monotonic())
            last_erasure = _health_erasure_tick(last_erasure, time.monotonic())
            last_review = _weekly_review_tick(last_review, time.monotonic())
            last_analytics = _product_analytics_tick(last_analytics, time.monotonic())
            last_maintenance = _daily_maintenance_tick(last_maintenance, time.monotonic())
            # The M1 sample must keep its 60 s cadence even if the heartbeat
            # TTL is raised: wake at least once per sampling interval.
            stop.wait(max(min(WORKER_HEARTBEAT_TTL // 2, SAMPLE_INTERVAL_SECONDS, WEEKLY_REVIEW_INTERVAL_SECONDS), 5))

    t = threading.Thread(target=_loop, name="worker-heartbeat", daemon=True)
    t.start()
    return stop


def main():
    # Worker ŞEMAYI yönetmez (web konteyneri sahibi): create_app'te create_all/
    # migration çalışmasın — hem pahalı hem web ile boot-migration yarışı olurdu.
    # Süreç geneli ayarla ki fork'lu child'lar da miras alsın.
    os.environ.setdefault("FITX_SKIP_DB_INIT", "1")
    from app.jobs import QUEUE_NAME, _rq, _rq_connection
    rq = _rq()
    if rq is None:
        _log.error("rq kurulu degil — worker baslatilamiyor (pip install rq).")
        sys.exit(1)
    conn = _rq_connection()
    if conn is None:
        _log.error("REDIS_URL yok — worker baslatilamiyor. Prod'da REDIS_URL zorunlu.")
        sys.exit(1)

    use_simple = os.getenv("RQ_SIMPLE_WORKER", "0") == "1" or sys.platform == "win32"
    WorkerCls = rq.SimpleWorker if use_simple else rq.Worker
    queue = rq.Queue(QUEUE_NAME, connection=conn)

    if os.environ.get("R6_RUNTIME_ADMISSION") == "required":
        # Use the SAME cached task app/factory as real work horses. Dispose
        # before any fork: parent connections must never cross that boundary.
        import json
        from pathlib import Path
        from app.jobs import tasks
        from app.schema_safety import verify_schema_ready
        from app.services import r6_runtime_admission as admission

        if use_simple:
            raise RuntimeError("R6_COACH_FORK_WORKER_REQUIRED")

        def prove():
            from flask import current_app
            from app.extensions import db
            try:
                app = current_app._get_current_object()
                if not admission.coach_profile_proven():
                    raise RuntimeError("R6_COACH_PROFILE_REQUIRED")
                heads = verify_schema_ready(app)
                return app, heads, {**admission.process_identity(), **admission.database_proof(),
                                    "revision": app.config["BUILD_REVISION"]}
            finally:
                db.session.remove()
                db.engine.dispose()

        try:
            app, heads, proof = tasks._in_app_context(prove)
            admission.start_coach_attestation(
                app, "worker", cached_worker_app=lambda: tasks._worker_app, worker_heads=heads)
        except Exception:
            raise RuntimeError("R6_COACH_WORKER_STARTUP_UNPROVEN") from None
        target = Path(admission.WORKER_RECEIPT)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(proof))
        temporary.replace(target)

    _start_heartbeat()
    _log.info("FitX worker basliyor (queue=%s, worker=%s)", QUEUE_NAME, WorkerCls.__name__)
    worker = WorkerCls([queue], connection=conn)
    worker.work(logging_level=os.getenv("LOG_LEVEL", "INFO"))


if __name__ == "__main__":
    main()
