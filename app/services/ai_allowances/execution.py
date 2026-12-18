"""Default-OFF logical execution binding over the canonical allowance ledger.

This module owns no balances. The reservation is the generic durable dispatch
marker; native Training retains its own operation/binding authority. Logical
callers reserve before work, signal domain success explicitly, and settle after
local execution terminates. The provider door independently requires a matching
binding and records every physical attempt after D1 and before SDK entry.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps
import hashlib
import hmac
import json
import threading

from flask import current_app, g, has_app_context, has_request_context, request
import sqlalchemy as sa

from app.extensions import db
from app.services import ai_consent, ai_spend_guard
from . import service as ledger
from .errors import AllowanceError, CATALOG
from .policy import AllowancePolicy, SUPPORTED_FEATURES
from . import physical

FLAG = "AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED"
_ACTIVE = ContextVar("allowance_logical_action", default=None)
_NATIVE = ContextVar("allowance_native_training", default=None)
_EXEMPT = ContextVar("allowance_exempt_action", default=None)
# Physical safety ceilings, not additional visible units. Snapshot at dispatch.
# Each retry/fallback/tool/batch shares this finite ceiling and the spend guard.
ATTEMPT_LIMITS = {"coach": 8, "training_generation": 4,
                  "nutrition_generation": 2, "pump_check": 2, "qr_menu": 16}
PHYSICAL_FEATURES = {
    "coach": frozenset({"coach", "nutrition", "vision", "summary"}),
    "training_generation": frozenset({"training_plan"}),
    "nutrition_generation": frozenset({"nutrition_plan"}),
    "pump_check": frozenset({"vision"}),
    "qr_menu": frozenset({"menu_extract", "nutrition"}),
}
# C2: a Coach-initiated Nutrition Plan edit re-estimates the affected meal
# inside the SAME Coach unit (shared attempt/cost ceiling and spend guard).
# Only while the owner's separate nutrition.plan D1 authority is the current
# operation; D1 independently refuses any nutrition_plan dispatch without it.
COACH_NESTED_NUTRITION_EDIT = "nutrition_plan"


def physical_allowed(family, feature, owner):
    """Whether a logical ``family`` action may fund this physical ``feature``."""
    if family == "pump_check" and feature in {"vision_goal", "vision_comparison"}:
        authority = ai_consent.current_operation()
        return (isinstance(authority, ai_consent.OperationAuthority)
                and authority.owner == owner and authority.feature == feature)
    if feature in PHYSICAL_FEATURES.get(family, ()):
        return True
    if family != "coach" or feature != COACH_NESTED_NUTRITION_EDIT:
        return False
    authority = ai_consent.current_operation()
    return (isinstance(authority, ai_consent.OperationAuthority)
            and authority.owner == owner and authority.feature == "nutrition_plan")


CONSENT_FEATURE = {"coach": "coach", "training_generation": "training_plan",
                   "nutrition_generation": "nutrition_plan", "pump_check": "vision",
                   "qr_menu": "menu_extract"}


class ExecutionRefused(AllowanceError, ai_spend_guard.AISpendLimitExceeded):
    """Existing allowance catalogue AND terminal provider refusal semantics."""
    #: Set ONLY by ``provider_refused`` for a swallowed spend-guard WINDOW
    #: refusal (the exact ``AISpendLimitExceeded`` raised by ``charge()``):
    #: its scope ("user" | "global" | "feature" | "backend"). Never set for an
    #: allowance, consent, physical-budget, input-budget or model-policy
    #: refusal. See ``answer_spend_refusal`` (#547 F-TCQA-01).
    spend_scope = None

    def __init__(self, code, **details):
        self.code, self.details = code, details
        self.status, self.retryable = CATALOG[code]
        self.scope, self.provider_class = "allowance", "heavy"
        Exception.__init__(self, code)


def enabled():
    return has_app_context() and current_app.config.get(FLAG) is True


def _refuse(code):
    error = ExecutionRefused(code)
    action = _ACTIVE.get()
    if action is not None:
        action.refusal = error
    if has_request_context():
        g.allowance_refusal = error
    raise error


def require_ready():
    """Atomic launch: no state can enable a subset with Premium bypasses.

    Apple verification OFF is accepted only under a policy carrying the
    complete finite campaign scope (``campaign_ready``): the tier is then
    decided as "no Premium source", and the finite scope for the instant
    applies (LAUNCH_FREE inside a window, the once-per-account Starter outside
    it, as approved). Apple OFF is never sufficient: every other gate below
    and in D1 (signed cohort, consent, spend guard, physical budgets) stays.
    """
    code = _readiness_refusal()
    if code is not None:
        _refuse(code)


def _readiness_refusal():
    """The ONE readiness rule of ``require_ready``, without its side effects.

    None = ready (or enforcement OFF, where ``require_ready`` is a no-op).
    """
    if not enabled():
        return None
    if any(current_app.config.get(key) is not True for key in (
        "AI_ALLOWANCE_LEDGER_ENABLED", "AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED",
    )):
        return "AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE"
    policy = current_app.config.get("AI_ALLOWANCE_POLICY")
    if (not isinstance(policy, AllowancePolicy) or policy.premium is None
            or set(policy.premium.allowances) != set(SUPPORTED_FEATURES)):
        return "AI_ALLOWANCE_POLICY_UNCONFIGURED"
    if current_app.config.get("APPLE_SUBSCRIPTIONS_ENABLED") is not True and not policy.campaign_ready:
        return "AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE"
    return None


def fingerprint(owner, action, value):
    """Keyed semantic digest; no stored request, image, prompt or health facts."""
    def encode(item):
        if isinstance(item, bytes):
            # This inner digest is only ever input to the keyed outer digest.
            return {"bytes_sha256": hashlib.sha256(item).hexdigest()}
        raise TypeError("unsupported logical command fingerprint")
    body = json.dumps([owner, action, value], sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False, default=encode).encode()
    secret = current_app.config["SECRET_KEY"]
    if isinstance(secret, str):
        secret = secret.encode()
    return hmac.new(secret, b"axisai/allowance-command/v1\0" + body, hashlib.sha256).hexdigest()


def request_key():
    if not has_request_context():
        _refuse("AI_ALLOWANCE_INVALID_REQUEST")
    return request.headers.get("Idempotency-Key")


def _check_owner(owner):
    principal = ai_spend_guard.current_subject()
    if type(owner) is not int or (principal is not None and principal != owner):
        raise ai_consent.ConsentDenied()
    if has_request_context():
        # A worker's attribution scope cannot hide a changed request account.
        user = g.get("mobile_user")
        if user is None:
            from flask_login import current_user
            user = current_user if current_user.is_authenticated else None
        # Existing joined workers can push an app context on this same request
        # thread, where g has no auth object; their captured subject remains
        # authoritative. A present, different account must always refuse.
        if (user is not None and user.id != owner) or (user is None and principal is None):
            raise ai_consent.ConsentDenied()


def canonical_success():
    """After a canonical tool commit, textual/transport failure cannot free it."""
    action = _ACTIVE.get()
    if action is not None:
        action.success()


def failure(outcome, *, result_known=False):
    """Logical outcome only; never invents provider billing evidence."""
    if outcome not in ledger.FAILURE_OUTCOMES:
        raise ValueError("unsupported settlement outcome")
    action = _ACTIVE.get()
    if action is not None:
        action.failure_outcome = outcome
        action.result_known = action.result_known or result_known or outcome == "invalid_output"


def canonical_within(owner):
    """Fence and mark a canonical write in the writer's SAME transaction.

    A lost commit acknowledgement must never make a canonical action free.
    Native Training continues to use its existing SUCCEEDED operation receipt.
    """
    action = _ACTIVE.get()
    if action is None:
        return
    _check_owner(owner)
    if action.refusal is not None:
        raise action.refusal
    from app.models import AiUsageReservation as Hold
    ai_consent.fence(action.authority, owner)
    changed = db.session.execute(sa.update(Hold).where(
        Hold.user_id == owner, Hold.public_id == action.reference,
        Hold.state == ledger.RESERVED, Hold.expires_at > datetime.now(timezone.utc),
    ).values(canonical_committed=True).execution_options(synchronize_session=False)).rowcount
    if changed != 1:
        _refuse("AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE")
    action.canonical_marked = True


def provider_refused(error):
    """A swallowed D1/admission refusal cannot publish a partial action."""
    action = _ACTIVE.get()
    if action is not None:
        with action._lock:
            if action.refusal is None:
                if isinstance(error, ai_consent.ConsentDenied):
                    action.refusal = error
                else:
                    refusal = ExecutionRefused('AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE')
                    if type(error) is ai_spend_guard.AISpendLimitExceeded:
                        refusal.spend_scope = error.scope
                    action.refusal = refusal


#: Request-local marker: the route answered THIS request with its own
#: existing spend-refusal contract (``answer_spend_refusal``).
_SPEND_ANSWER = "allowance_spend_answer"


def answer_spend_refusal(response):
    """Declare ``response`` the route's own answer to a spend-window refusal.

    #547 F-TCQA-01. With the ledger and premium enforcement ON, a spend-guard
    refusal swallowed inside a logical action (``provider_refused``) made
    ``typed_refusal`` replace the route's answer with the generic
    ``AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE`` + a constant ``Retry-After: 30``,
    so the Coach's own ``COACH_UNAVAILABLE`` + exact own-window Retry-After
    (F-CQA-05) never reached a client. A route that renders that pre-existing
    contract marks its response here; ``typed_refusal`` then keeps it ONLY if
    every refusal in the request is a spend-guard window refusal, no
    allowance refusal exists, no action succeeded or marked a canonical
    write, and the answer is a non-streamed 503 — or, #547 F-RB-06, a
    non-streamed 429 whose refusals are ALL the account's own windows
    (``_keeps_spend_answer``).
    Everything else (allowance exhaustion, consent, physical/input budget,
    model policy, a committed plan tool) is replaced exactly as before. The
    refusal itself is never cleared: success/canonical writes still refuse
    and settlement is unchanged.
    """
    if has_request_context():
        setattr(g, _SPEND_ANSWER, response)
    return response


#: Logical actions whose routes may record a pre-reservation terminal receipt.
PRE_RESERVATION_RECEIPT_FEATURES = frozenset({"coach"})


def record_refused_before_reservation(owner, feature, command):
    """Server-authoritative terminal receipt for THIS refused request (#547 F-FSRQ-01).

    Called only by a route that has itself refused the current request
    BEFORE its logical action (no reservation, provider door, tool, proposal
    or plan write ran), with the exact canonical ``command`` that action
    would have fingerprinted. Requires enforcement ON and ready, the
    authenticated request owner, a well-formed ``Idempotency-Key`` and an
    owner with no row for that key (``service.record_refused_before_reservation``).

    Never raises and never changes the route's own answer: no refusal is
    attached to ``g`` (``typed_refusal`` sees nothing), a failure or a
    missing/invalid key records nothing (the client keeps its key, exactly as
    before). Returns True only when the receipt was committed by this call.
    """
    if (feature not in PRE_RESERVATION_RECEIPT_FEATURES or not enabled()
            or _readiness_refusal() is not None or not has_request_context()):
        return False
    try:
        _check_owner(owner)
        return ledger.record_refused_before_reservation(
            owner, feature, request.headers.get("Idempotency-Key"),
            fingerprint(owner, feature, command), ATTEMPT_LIMITS[feature])
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.info(
            "ai_allowance event=pre_reservation_receipt_skipped feature=%s reason=%s",
            feature, getattr(error, "code", type(error).__name__))
        return False


def _keeps_spend_answer(result):
    if g.get(_SPEND_ANSWER) is not result or g.get("allowance_refusal") is not None:
        return False
    if result.status_code not in (503, 429) or result.is_streamed:
        return False
    actions = g.get("allowance_actions", [])
    refusals = [action.refusal for action in actions if action.refusal is not None]
    # #547 F-RB-06: a marked 429 (COACH_RATE_LIMITED) is kept only when every
    # refusal is the account's OWN window ("user"); a 503 keeps any window.
    scopes = ({"user"} if result.status_code == 429 else None)
    return (bool(refusals)
            and all(isinstance(refusal, ExecutionRefused) and refusal.spend_scope
                    and (scopes is None or refusal.spend_scope in scopes)
                    for refusal in refusals)
            and not any(action.successful or action.canonical_marked for action in actions))


def current_action():
    return _ACTIVE.get()


def coach_first_party_completion(owner):
    """Only the deterministic confirmation resolver may mark this outcome.

    This is a candidate for release, never billing proof. Settlement seals and
    checks the durable attempt count, including summaries and nested calls.
    """
    action = _ACTIVE.get()
    if action is not None:
        _check_owner(owner)
        if action.owner != owner or action.feature != 'coach':
            _refuse('AI_ALLOWANCE_IDEMPOTENCY_CONFLICT')
        action.coach_first_party = True


@dataclass
class Action:
    owner: int
    feature: str
    key: str
    digest: str
    authority: object = None
    reference: str | None = None
    successful: bool = False
    coach_first_party: bool = False
    failure_outcome: str = "provider_error"
    refusal: object = None
    result_known: bool = False
    canonical_marked: bool = False
    _lock: object = field(default_factory=threading.Lock)

    def bind_within(self):
        """Call while the durable lease/operation is locked, before its commit."""
        require_ready()
        try:
            hold = ledger.reserve_dispatch_within(
                self.owner, self.feature, self.key, self.digest,
                ATTEMPT_LIMITS[self.feature])
        except AllowanceError as error:
            self.refusal = ExecutionRefused(error.code, **error.details)
            if has_request_context():
                g.allowance_refusal = self.refusal
            raise self.refusal from None
        self.reference = hold.reference
        return hold

    def start(self):
        try:
            self.bind_within()
            db.session.commit()
        except BaseException:
            db.session.rollback()
            self.reference = None
            raise

    def success(self):
        _check_owner(self.owner)
        if self.refusal is not None:
            raise self.refusal
        ai_consent.authorize_operation(self.authority)
        self.successful = True

    def finish(self):
        if self.reference is None:
            return
        # Domain caller has already committed its canonical outcome. Never
        # accidentally commit its failed/pending persistence with settlement.
        db.session.rollback()
        try:
            settled = ledger.finalize_dispatch(self.owner, self.reference,
                successful=self.successful, failure_outcome=self.failure_outcome,
                coach_first_party=self.coach_first_party, result_known=self.result_known)
            event = ("settled_coach_first_party" if self.coach_first_party and self.successful
                     and settled.state == ledger.RELEASED else
                     "settled_success" if settled.outcome == "success" else "settled_failure")
            _metric(event, self.feature)
        except AllowanceError as error:
            # Hold remains durable and expires consumed. Never free ambiguity.
            current_app.logger.warning("ai_allowance event=settlement_deferred feature=%s code=%s",
                                       self.feature, error.code)


def _metric(event, feature):
    current_app.logger.info("ai_allowance event=%s feature=%s", event, feature)


def prepare(owner, feature, command, *, key=None):
    """After validation, before reserve, context, upload or provider work."""
    if not enabled():
        return None
    require_ready()
    _check_owner(owner)
    if feature not in SUPPORTED_FEATURES:
        proposed = {"training_replacement": "training_generation", "pump_comparison": "pump_check"}
        mappings = current_app.config.get("AI_ALLOWANCE_APPROVED_EXTENSIONS")
        if (type(mappings) is dict and feature in proposed
                and mappings.get(feature) == proposed[feature]):
            feature = proposed[feature]
        else:
        # Undecided classifications have no default mapping or commercial grant.
            _refuse("AI_FEATURE_NOT_IN_PLAN")
    authority = ai_consent.current_operation()
    if authority is None:
        from app.services import ai
        consent_feature = CONSENT_FEATURE[feature]
        begin_selected = getattr(ai_consent, "begin_selected_operation", None)
        if feature == "pump_check" and begin_selected is not None:
            authority = begin_selected(owner, consent_feature, *ai.heavy_primary_route())
        else:
            authority = ai_consent.begin_operation(owner, consent_feature, *ai.heavy_primary_route())
    elif authority.owner != owner:
        raise ai_consent.ConsentDenied()
    ai_consent.authorize_operation(authority)
    action = Action(owner, feature, key if key is not None else request_key(),
                    fingerprint(owner, feature, command), authority)
    if has_request_context():
        actions = g.get("allowance_actions", [])
        actions.append(action)
        g.allowance_actions = actions
    _metric("requested", feature)
    return action


@contextmanager
def scope(action):
    if action is None:
        yield None
        return
    _check_owner(action.owner)
    token = _ACTIVE.set(action)
    try:
        with ai_spend_guard.subject_scope(action.owner), ai_consent.operation_scope(action.authority):
            yield action
    finally:
        _ACTIVE.reset(token)


@contextmanager
def logical_action(owner, feature, command, *, key=None):
    """Reserve once; retries/fallback/tools remain inside the same scope."""
    if not enabled():
        yield None
        return
    existing = _ACTIVE.get()
    if existing is not None:
        if existing.owner != owner or existing.feature != feature:
            _refuse("AI_ALLOWANCE_IDEMPOTENCY_CONFLICT")
        yield existing
        return
    action = prepare(owner, feature, command, key=key)
    action.start()
    _metric("authorized", feature)
    with scope(action):
        try:
            yield action
            action.result_known = True
        except TimeoutError:
            failure("provider_timeout")
            raise
        except GeneratorExit:
            failure("cancelled_before_delivery")
            raise
        finally:
            action.finish()


def bind_worker(fn):
    """Copy the SAME action and original D1 authority into joined workers."""
    action, authority, exemption = _ACTIVE.get(), ai_consent.current_operation(), _EXEMPT.get()
    from app.services import health_consent
    health_generation = health_consent.current_generation()
    from flask import current_app, has_app_context
    health_app = current_app._get_current_object() if has_app_context() else None
    @wraps(fn)
    def run(*args, **kwargs):
        token, ex_token = _ACTIVE.set(action), _EXEMPT.set(exemption)
        try:
            if authority is None:
                return fn(*args, **kwargs)
            if health_generation is None or health_app is None:
                raise health_consent.HealthConsentDenied()
            with health_app.app_context():
                with health_consent.processing(authority.owner, expected_generation=health_generation):
                    with ai_consent.operation_scope(authority):
                        return fn(*args, **kwargs)
        finally:
            _EXEMPT.reset(ex_token)
            _ACTIVE.reset(token)
    return run


@contextmanager
def native_training(operation_id):
    token = _NATIVE.set(operation_id)
    try:
        yield
    finally:
        _NATIVE.reset(token)


@contextmanager
def exempt_operation(name):
    if name not in {"workout_photo_proof", "coach_summary"}:
        raise ValueError("undocumented exemption")
    token = _EXEMPT.set(name)
    try:
        yield
    finally:
        _EXEMPT.reset(token)


def check_provider(owner, feature):
    """Run OUTSIDE D1's separate-connection user lock. No provider authority."""
    if feature in {"coach_weekly_review", "coach_weekly_review_workouts"}:
        from app.services.weekly_review.operations import check_physical_binding
        if not enabled():
            _refuse("AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE")
        _check_owner(owner)
        require_ready()
        check_physical_binding(owner)
        return
    if not enabled():
        if _ACTIVE.get() is not None:
            _refuse("AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE")
        return
    _check_owner(owner)
    require_ready()
    if _exempt_feature(feature):
        return
    action = _ACTIVE.get()
    if action is not None:
        if (action.owner != owner or not physical_allowed(action.feature, feature, owner)
                or not action.reference):
            _refuse("AI_ALLOWANCE_IDEMPOTENCY_CONFLICT")
        if action.refusal is not None:
            raise action.refusal
        return
    if _NATIVE.get() is not None and feature == "training_plan":
        from app.models import TrainingPlanGenerationOperation as Op, TrainingPlanGenerationAllowance as Bind
        from app.models import AiUsageReservation as Hold
        try:
            valid = db.session.execute(sa.select(Op.id).join(Bind, Bind.operation_id == Op.id)
                .join(Hold, Hold.public_id == Bind.reservation_ref).where(
                    Op.id == _NATIVE.get(), Op.user_id == owner, Bind.user_id == owner,
                    Hold.user_id == owner, Hold.feature == "training_generation",
                    Hold.state == ledger.RESERVED, Hold.expires_at > datetime.now(timezone.utc),
                    Op.status == "IN_PROGRESS", Op.allowance_metered.is_(True),
                    Op.provider_dispatch_possible.is_(True))).scalar_one_or_none()
            db.session.rollback()
        except Exception:
            db.session.rollback()
            _refuse("AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE")
        if valid is None:
            _refuse("AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE")
        return
    _refuse("AI_FEATURE_NOT_IN_PLAN")


def _exempt_feature(feature):
    return ((_ACTIVE.get() is None and _EXEMPT.get() == "workout_photo_proof" and feature == "vision")
            or (not enabled() and _EXEMPT.get() == "coach_summary" and feature == "summary"))


def before_attempt(owner, feature, *, provider, payload):
    """Inside D1: row-only committed evidence, never an account lock."""
    if feature in {"coach_weekly_review", "coach_weekly_review_workouts"}:
        from app.services.weekly_review.operations import mark_physical_attempt
        if not enabled():
            _refuse("AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE")
        mark_physical_attempt(owner)
        return
    native = _NATIVE.get()
    # This scope is entered only for an originally metered operation. A flag
    # change cannot erase its durable dispatch obligation while it is running.
    native_metered = native is not None
    if not enabled() and not native_metered:
        if _ACTIVE.get() is not None:
            _refuse("AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE")
        return
    _check_owner(owner)
    if _exempt_feature(feature):
        return
    action = _ACTIVE.get()
    if action is None:
        if not native_metered or feature != 'training_plan':
            _refuse('AI_FEATURE_NOT_IN_PLAN')
        from app.models import TrainingPlanGenerationAllowance as Bind
        try:
            reference = db.session.execute(sa.select(Bind.reservation_ref).where(
                Bind.operation_id == native, Bind.user_id == owner,
                Bind.state == 'RESERVED')).scalar_one_or_none()
            if reference is None:
                _refuse('AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE')
            physical.reserve(owner, reference, feature, provider, payload, operation_id=native)
        except AllowanceError as error:
            _refuse(error.code)
        return
    if action.owner != owner or not physical_allowed(action.feature, feature, owner):
        _refuse("AI_ALLOWANCE_IDEMPOTENCY_CONFLICT")
    # Serializes joined menu workers locally; PostgreSQL arbitrates processes.
    with action._lock:
        if action.refusal is not None:
            raise action.refusal
        try:
            physical.reserve(owner, action.reference, feature, provider, payload)
        except AllowanceError as error:
            action.refusal = ExecutionRefused(error.code, **error.details)
            raise action.refusal from None


def install(app):
    """Recover typed refusals even where legacy routes catch provider errors."""
    def response(error):
        if isinstance(error, ai_consent.ConsentDenied):
            from app.blueprints.ai_consent import consent_error_response
            return consent_error_response(error)
        from app.blueprints.mobile_api import mobile_error
        message = ("This AI request could not be completed. Try a simpler request."
                   if error.code == 'AI_ACTION_BUDGET_EXHAUSTED'
                   else "AI allowance unavailable.")
        result = current_app.make_response(mobile_error(
            error.code, message, error.status,
            error.retryable, retry_after=30 if error.retryable else None))
        # Only source-known customer allowance metadata may leave the server.
        # No reservation IDs, request digests or financial/provider rows.
        if error.code in {"AI_ALLOWANCE_EXHAUSTED", "AI_FEATURE_NOT_IN_PLAN"}:
            details = {key: value for key, value in error.details.items()
                       if key in {"feature", "scope", "reset", "resets_at"}
                       and (value is None or isinstance(value, str))}
            body = result.get_json()
            body["error"]["details"] = details
            result.set_data(current_app.json.dumps(body))
        result.headers["Cache-Control"] = "no-store"
        return result
    app.register_error_handler(ExecutionRefused, response)
    @app.after_request
    def typed_refusal(result):
        error = g.get("allowance_refusal")
        if error is None:
            error = next((a.refusal for a in g.get("allowance_actions", []) if a.refusal), None)
        if error:
            if _keeps_spend_answer(result):
                return result
            result.close()
            return response(error)
        actions = g.get("allowance_actions", [])
        if actions and not result.is_streamed and result.status_code < 400:
            from app.consent_publication import protect_response
            try:
                with scope(actions[-1]):
                    result = protect_response(result)
            except ai_consent.ConsentDenied as error:
                from app.blueprints.ai_consent import consent_error_response
                result.close()
                return consent_error_response(error)
        return result
