"""Founder-only, audited, fail-closed analytics reporting (Phase 2, CLOSED).

Founder F3 (#547 c7351386168), packet P2-2. The ONLY entry point is the local
terminal command ``flask analytics-report`` (``app/cli.py``): no route, no
public endpoint, no export, no account lookup. Every request runs this order,
and any failure refuses with a fixed code and NO report output:

1. Access context: the principal and session come from the approved private
   access plane (``ACCESS_PLANE``), never from a caller-supplied label. The
   plane must attest MFA and a session of at most ``MAX_SESSION`` that is live
   now. NONE is bound: every request refuses (``access_plane_unbound``).
2. Authorization: the principal must be in ``AUTHORIZED_PRINCIPALS`` (named
   founder labels). EMPTY: every request refuses. System access never implies
   analytics reporting.
3. Gates: restore fence OPEN (``fence.status``) and an accepted access-audit
   retention (``settings.admin_audit_retention``). Both closed in this source.
4. Audit FIRST: ``session_start`` and the view's own row are committed through
   ``store.record_admin_access`` before the view is read and before anything
   is output. A failed audit write refuses. (``journey_view`` resolves its
   handle to a pseudonym before the audit, because the audit row carries the
   keyed subject reference; nothing is output until the audit committed.)
   A refused attempt is logged with its fixed code only; an attempt refused
   before authentication/authorization has no audited principal to record.
5. Read: ``queries.run`` (read-only transaction, age fence, bounded output).
6. Recheck immediately before output: the fence must still be OPEN and the
   session still live; otherwise the result is discarded (refused).
7. ``session_end`` is audited before the final rechecks (best effort).

Logs carry the view, a fixed outcome and a fixed reason only: never report
content, handles, principals' tokens or ranges.
"""
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from flask import current_app

from app.extensions import db
from app.services import product_analytics
from app.services.product_analytics import fence, queries, settings, store

#: The approved private access plane: a callable returning ``AccessContext``
#: (or raising). Every call must consult the authoritative live session,
#: ordered against revocations and changes. NONE: every request refuses.
ACCESS_PLANE = None
#: Founder principal labels allowed to read reports. EMPTY: nobody.
AUTHORIZED_PRINCIPALS = frozenset()
MAX_SESSION = timedelta(minutes=60)
_LABEL = re.compile(r"[a-z][a-z0-9_-]{0,39}")
_AUDIT_ACTION = {"overview": "overview", "journeys_list": "journeys_list",
                 "journey_view": "journey_view", "funnels": "funnels",
                 "adoption": "adoption", "retention": "retention"}


class ReportingRefused(RuntimeError):
    """Nothing was output. ``str()`` is a fixed code."""


@dataclass(frozen=True)
class AccessContext:
    """What the access plane attests about the CURRENT session."""
    principal: str
    session_token: str
    mfa: bool
    issued_at: datetime
    expires_at: datetime


def _session_ref(context):
    return hashlib.sha256(
        b"axisai/product-analytics/report-session/v1\0"
        + context.session_token.encode("utf-8")).hexdigest()[:16]


def _context(now):
    plane = ACCESS_PLANE
    if plane is None:
        raise ReportingRefused("access_plane_unbound")
    try:
        context = plane()
    except Exception:
        raise ReportingRefused("access_context_unavailable") from None
    if not isinstance(context, AccessContext):
        raise ReportingRefused("access_context_invalid")
    if (not isinstance(context.principal, str) or not _LABEL.fullmatch(context.principal)
            or not isinstance(context.session_token, str) or len(context.session_token) < 16):
        raise ReportingRefused("access_context_invalid")
    if context.mfa is not True:
        raise ReportingRefused("mfa_missing")
    if (not isinstance(context.issued_at, datetime) or not isinstance(context.expires_at, datetime)
            or context.expires_at - context.issued_at > MAX_SESSION
            or not context.issued_at <= now < context.expires_at):
        raise ReportingRefused("session_not_live")
    return context


def _authorize(context):
    if context.principal not in AUTHORIZED_PRINCIPALS:
        raise ReportingRefused("principal_not_authorized")


def _gates():
    epoch = fence.status(with_open_epoch=True)
    if isinstance(epoch, str):
        raise ReportingRefused(f"fence_{epoch}"[:40])
    if not product_analytics.enabled():
        raise ReportingRefused("capture_stopped")
    if settings.admin_audit_retention() is None:
        raise ReportingRefused("audit_retention_unbound")
    return epoch


def _audit(context, action, now, *, subject=None, range_days=None):
    try:
        store.record_admin_access(context.principal, _session_ref(context), action,
                                  subject=subject, range_days=range_days, now=now)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise ReportingRefused("audit_unavailable") from None


def _log(view, outcome, reason):
    current_app.logger.info("product_analytics event=report view=%s outcome=%s reason=%s",
                            view if view in queries.VIEWS else "unknown", outcome, reason)


def report(view, policy, *, first_day=None, last_day=None, handle=None, after=None,
           now=None, clock=datetime.utcnow, deliver=None):
    """Run ONE fixed report view for the attested founder session.

    Returns the bounded result; raises ``ReportingRefused`` (fixed code) when
    anything is missing, closed, unaudited or changed before output."""
    now = now or clock()
    try:
        if view not in queries.VIEWS:
            raise ReportingRefused("view_unknown")
        if (view == "journey_view") != (handle is not None):
            raise ReportingRefused("handle_invalid")
        if after is not None and (view != "journeys_list" or not isinstance(after, str)
                                  or not re.fullmatch(r"[0-9a-f]{16}", after)):
            raise ReportingRefused("cursor_invalid")
        context = _context(now)
        _authorize(context)
        epoch = _gates()
        try:
            win = queries.window(policy, now, first_day=first_day, last_day=last_day)
            subject = queries.resolve_handle(handle, win) if view == "journey_view" else None
        except queries.ReportRefused as refused:
            raise ReportingRefused(str(refused)) from None
        if view == "journey_view" and subject is None:
            raise ReportingRefused("handle_not_found")
        _audit(context, "session_start", now)
        _audit(context, _AUDIT_ACTION[view], now, subject=subject, range_days=win.days)
        try:
            result = queries.run(view, win, now, handle=handle, after=after, subject=subject)
        except queries.ReportRefused as refused:
            raise ReportingRefused(str(refused)) from None
        # Immediately before output: fence and session must still hold.
        recheck = clock()
        if fence.status(with_open_epoch=True) != epoch:
            raise ReportingRefused("fence_closed_before_output")
        if not context.issued_at <= recheck < context.expires_at:
            raise ReportingRefused("session_expired_before_output")
        try:
            _audit(context, "session_end", recheck)
        except ReportingRefused:
            pass      # the view itself was audited before the read
        if fence.status(with_open_epoch=True) != epoch or not product_analytics.enabled():
            raise ReportingRefused("fence_closed_before_output")
        # Final authorization boundary: a live, uncached read must linearize
        # against revocation in the approved access plane. Recheck expiry
        # after the call too, in case it waited.
        current = _context(clock())
        _authorize(current)
        if current != context:
            raise ReportingRefused("session_changed_before_output")
        if fence.status(with_open_epoch=True) != epoch or not product_analytics.enabled():
            raise ReportingRefused("fence_closed_before_output")
        if not context.issued_at <= clock() < context.expires_at:
            raise ReportingRefused("session_expired_before_output")
        if deliver is not None:
            deliver(result)
        _log(view, "served", "ok")
        return result
    except ReportingRefused as refused:
        try:
            db.session.rollback()
        except Exception:
            pass
        _log(view, "refused", str(refused))
        raise
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        _log(view, "refused", "internal_error")
        raise ReportingRefused("internal_error") from error
