"""Sprint 4 WS8 — arka-plan iş gövdeleri (RQ task'ları).

Bu fonksiyonlar HEM worker sürecinde (RQ tarafından qualified-name ile çağrılır)
HEM de satır-içi fallback'te (enqueue_or_run, kuyruk yokken) koşabilir. Worker
sürecinde Flask app/DB context'i YOKTUR → gövdeler taze bir `create_app()` app
context'i içinde çalışır. Satır-içi çağrıda zaten bir context olabilir; iç içe
app_context güvenlidir (Flask push/pop).

Not: yalnızca `summarize_conversation` şu an bağlıdır (PR2'nin satır-içi lazy
özetleme yolunun arka-plan hali, ai_pipeline._memory_stage üzerinden). Ek task
tipleri (besin analizi, haftalık içgörü, öneriler) bu desene aynen eklenir:
top-level fonksiyon + `_in_app_context` sarmalayıcı + `enqueue_or_run` çağrısı.
"""
import logging
import os
from datetime import datetime

_log = logging.getLogger(__name__)

# Worker sürecinde app'i TEK KEZ kur ve önbelleğe al. Aksi halde her job yeni bir
# create_app() (→ init_database: create_all + migration) koşardı: hem pahalı hem
# de web konteyneriyle boot-migration yarışı. Worker şemayı YÖNETMEZ (web sahibi);
# bu yüzden create_app'ten önce FITX_SKIP_DB_INIT=1 ayarlanır.
_worker_app = None


def _in_app_context(fn):
    """Task gövdesini bir app context içinde çalıştır.

    - Zaten context varsa (satır-içi/inline — istek yolu ya da test): ONU yeniden
      kullan (yeni app ayrı/boş DB engine'i açardı). Çağıran session'ı yönetir.
    - Worker sürecinde (context yok): önbelleğe alınmış tek app'in context'ini
      push et ve her job sonrası `db.session.remove()` ile session'ı temizle
      (worker uzun ömürlüdür; bayat session sonraki job'a sızmasın)."""
    from flask import has_app_context
    if has_app_context():
        return fn()
    global _worker_app
    if _worker_app is None:
        os.environ.setdefault("FITX_SKIP_DB_INIT", "1")  # worker şema migrate ETMEZ
        from app import create_app
        _worker_app = create_app()
    with _worker_app.app_context():
        from app.extensions import db
        try:
            return fn()
        finally:
            db.session.remove()


def summarize_conversation(conversation_id, health_generation=None):
    """Bir konuşmanın özetlenmemiş eski turlarını conversation.summary'ye katla.

    İdempotent: `memory_manager.maybe_summarize` eşik + summarized_upto_id
    kontrollüdür — tekrar çalışmak ya da yarışmak çift-özet üretmez, yalnızca
    gereksiz LLM çağrısı olmaz (eşik altındaysa False döner). Konuşma yoksa
    (silinmiş) sessizce False.
    """
    def _body():
        from app.extensions import db
        from app.models import CoachConversation
        from app.services import ai_metrics, ai_spend_guard, memory_manager
        from app.services import health_consent
        owner = db.session.query(CoachConversation.user_id).filter_by(id=conversation_id).scalar()
        if owner is None or type(health_generation) is not int:
            _log.info("[JOBS] summarize: konusma %s bulunamadi", conversation_id)
            return False
        # RQ/deferred jobs have no request context. Attribute the paid summary
        # attempt to the conversation's database owner, never an enqueued id.
        with health_consent.processing(owner, expected_generation=health_generation):
            conv = db.session.get(CoachConversation, conversation_id)
            with ai_spend_guard.subject_scope(owner):
                did = memory_manager.maybe_summarize(conv)
        ai_metrics.increment("SummarizeJob",
                             dimensions={"result": "done" if did else "skip"})
        return did
    return _in_app_context(_body)


def sample_fatsecret_proxy():
    """Probe the optional local proxy outside request handling and cache status."""
    # While the Food Search release flag is off, no provider request is sent,
    # including credential-free health probes. Keep heartbeat/maintenance/
    # retention running; do not cache a fabricated successful probe.
    from app.services import launch_food_search
    if not launch_food_search.released():
        return "disabled"
    import app.config as config_mod
    if not config_mod.FATSECRET_BASE_URL:
        return "unconfigured"
    status = "error"
    try:
        import requests
        # allow_redirects=False: the probe must classify THIS proxy, not
        # whatever a 3xx points at. Following a redirect would let a
        # misconfigured hop report "ok" for a host we never meant to reach.
        response = requests.get(
            config_mod.FATSECRET_BASE_URL.rstrip("/") + "/rest/server.api",
            timeout=3, allow_redirects=False)
        status = "ok" if response.status_code < 500 else "error"
    except Exception:
        _log.warning("[JOBS] FatSecret proxy probe failed", exc_info=True)
    from app.jobs import record_fatsecret_status
    record_fatsecret_status(status)
    return status


def expire_provider_nutrition():
    """FatSecret 24h boundary: remove per-item provider values past deadline.

    Enqueued every few minutes by the worker's own timer thread (worker.py), so
    expiry happens with zero user traffic; also run by daily maintenance.
    """
    def _body():
        from app.services import provider_retention
        result = provider_retention.expire_due()
        return {"folded": result.folded_entries,
                "relabelled": result.relabelled_summaries,
                "scrubbed": result.scrubbed_items,
                "overdue": result.overdue}

    outcome = _in_app_context(_body)
    # M3 (R6 release monitoring): only a pass that FINISHED reports, so a pass
    # that keeps failing or never runs leaves the metric missing (= alarm).
    from app.services import release_monitoring
    release_monitoring.record_retention_pass(outcome["overdue"])
    return outcome


def retry_health_erasures(retry_slot=None):
    """F01 withdrawal erasures that failed in their request (A1 = O2-B).

    Enqueued hourly by the worker's timer thread (worker.py), so a pending
    erasure finishes with zero user traffic; also run by daily maintenance and
    ``flask health-erasure-run``.
    """
    def _body():
        from app.services import health_erasure
        from app.services import health_erasure_monitoring as monitoring
        start = monitoring.start_pass() if retry_slot is not None else None
        outcome = health_erasure.run_pending()
        if retry_slot is not None:
            snapshot = monitoring.finish_pass(start, retry_slot)
            monitoring.store_snapshot(snapshot)
        return outcome

    return _in_app_context(_body)


def _provider_retention_pass():
    from app.services import provider_retention
    return provider_retention.expire_due().folded_entries


def run_daily_maintenance(now_iso):
    """Purge expired/old rows outside the request that won the daily lock."""
    now = datetime.fromisoformat(now_iso)

    def _body():
        from app.extensions import db
        from app.services import (
            deletion_audit, health_erasure, mobile_auth, notifications, session_store,
            support_inbox)

        results = {}
        for name, operation in (
            ("sessions", session_store.purge_expired),
            ("mobile_auth", lambda: mobile_auth.purge_expired(now)),
            ("notifications", lambda: notifications.purge_old(now)),
            ("fatsecret_proxy", sample_fatsecret_proxy),
            ("provider_retention", _provider_retention_pass),
            ("health_erasure", health_erasure.run_pending),
            # Destruction records past their three-year (or extended) retention.
            ("deletion_audit", deletion_audit.purge_expired),
            # In-app support messages within DEADLINE_MARGIN of their
            # 12-calendar-month deadline (catch-up after missed runs).
            ("support_retention", lambda: support_inbox.purge_expired(now)),
        ):
            try:
                results[name] = operation()
            except Exception:
                db.session.rollback()
                results[name] = "error"
                _log.warning("[JOBS] daily maintenance %s failed", name,
                             exc_info=True)
        return results

    return _in_app_context(_body)


def log_support_erasures(references, owner_id=None):
    """Write the content-free Support erasure record from the worker, whose
    log reaches CloudWatch (support_inbox._erased). No database access."""
    from app.services import support_inbox
    support_inbox.write_erasure_record(references, owner_id)


def run_scheduled_daily_maintenance():
    """Worker-timed entry to the SAME daily maintenance pass (no user traffic
    needed). Claims the fleet-wide daily lock the request path uses; returns
    None when today's pass was already claimed by either trigger."""
    def _claim():
        from app.hooks import _purge_throttle_passed
        now = datetime.utcnow()
        return now if _purge_throttle_passed(now) else None

    claimed = _in_app_context(_claim)
    if claimed is None:
        return None
    return run_daily_maintenance(claimed.isoformat())


def run_product_analytics_pass():
    """Product analytics v2 worker pass (cleanup, dispatch, vendor erasure).

    Generic wakeup: the payload carries no owner, pseudonym or event. Failures
    are logged by exception type only (raw SQL/HTTP errors can carry data)."""
    from app.services.product_analytics.pipeline import run_pass
    from rq.timeouts import JobTimeoutException
    try:
        return _in_app_context(run_pass)
    except JobTimeoutException:
        raise
    except Exception as error:
        _log.warning("product_analytics event=pass_failed type=%s", type(error).__name__)
        return None


def process_weekly_checkin_reviews():
    """Generic RQ wakeup. Its payload carries no owner or health information."""
    from app.services.weekly_review.operations import drain
    from rq.timeouts import JobTimeoutException
    try:
        return _in_app_context(drain)
    except JobTimeoutException:
        raise
    except Exception as error:
        # Raw SQL exceptions can include row identity or bound data.
        _log.warning("weekly_review event=scan_failed type=%s", type(error).__name__)
        return None
