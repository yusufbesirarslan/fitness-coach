"""The one door to a paid provider: final payload -> input check -> charge -> attempt.

Every paid provider call in the app goes through `admit()` (a static test in
tests/test_ai_provider_call.py fails if any module calls an SDK entry point
directly). The order is structural, not a convention at each call site:

    1. the caller assembles the FINAL request kwargs
    2. admit() deep-copies them: later mutation of the caller's lists (the
       tool loop appends to its conversation) cannot reach the checked copy
    3. hard input budget on that copy (`ai_input_budget`), with the caller's
       deterministic reducer applied and the result re-counted
    4. capacity permit (`ai_gate.model_concurrency_slot`), which charges the
       spend guard for the FIRST attempt (#337 semantics unchanged)
    5. the provider call, made with exactly the checked copy; the only extra
       argument a caller may add is the transport `timeout`. Each physical
       attempt runs inside the final consent check (`ai_consent.dispatch`),
       after which an optional caller `attempt_observer` runs; if it raises,
       that attempt is never sent

A payload refused at step 3 never takes a permit, never consumes spend-guard
budget and never reaches the provider, its fallback, or a retry.

Attempts. The SDK clients are built with max_retries=0 (app/extensions.py), so
one SDK call is one physical HTTP attempt. Transient failures (connection
refused/reset, 408/409/429/5xx — what the SDK used to retry by itself) are
retried HERE, up to the provider's retry count, and every retry is charged to
the spend guard like a new call before it is sent. So one spend-guard unit is
exactly one physical provider attempt, and a retry refused by the guard ends
the call. Timeouts are NOT retried here: a timed-out request may already be
generating (and billing) on the provider side, so repeating it is the costly
case; the higher-level recovery ladder (`ai_recovery`) decides that, and each
of its attempts is a fresh admission.
"""
import contextvars
import copy
import logging
import random
import time
import uuid
from contextlib import contextmanager

from app.config import BEDROCK_MAX_RETRIES, OPENAI_MAX_RETRIES
from app.services import (ai_input_budget, ai_model_policy, ai_spend_guard,
                          ai_usage, ai_consent, ai_recovery)
from app.services.ai_gate import model_concurrency_slot

_log = logging.getLogger(__name__)

_RETRY_BASE_SECONDS = 0.5
_RETRY_MAX_SECONDS = 4.0
_RETRYABLE_STATUS = frozenset({408, 409, 429})
_TRANSPORT_KWARGS = frozenset({"timeout"})


# Operational authority is intentionally a no-argument operation, never an
# admit() option. It cannot carry caller content, identity, tools or a recipient.
PROBE_MAX_TOKENS = 1
PROBE_TIMEOUT_SECONDS = 5.0


def probe_bedrock_readiness():
    """One fixed synthetic streaming attempt; no user-consent authority.

    Only bedrock_health calls this operation. No fallback, retry, permit, user
    subject or spend charge. The existing lazy SDK client has max_retries=0.
    User calls still go through admit()/dispatch(), including health_probe
    supplied to admit(): a feature name never confers operational authority.
    """
    from app.extensions import bedrock_client

    model = ai_model_policy.heavy_model()
    payload = dict(model=model, max_tokens=PROBE_MAX_TOKENS,
                   messages=[{"role": "user", "content": "ping"}])
    payload, _cls = ai_model_policy.prepare("health_probe", "bedrock", payload)
    payload, bound, images = check_payload("health_probe", "bedrock-stream", payload)
    response = None
    outcome = "provider_error"
    try:
        method = bedrock_client.messages.stream
        with method(**payload, timeout=PROBE_TIMEOUT_SECONDS) as stream:
            response = stream.get_final_message()
            if response is None:
                raise RuntimeError("operational probe has no final message")
        outcome = "success"
    except BaseException as exc:
        outcome = _outcome_of(exc)
        raise
    finally:
        # No account correlation: the probe never processes user data.
        # Telemetry failure cannot manufacture a failed/successful probe.
        try:
            usage = ai_usage.usage_from_response("bedrock", response) if response else None
            ai_usage.emit(feature="health_probe", provider="bedrock", model=model,
                          outcome=outcome, attempt=1, subject_id=None,
                          usage=usage or {"input_tokens": bound},
                          usage_source="provider" if usage else "estimated",
                          input_bound=bound, image_units=images,
                          output_cap=PROBE_MAX_TOKENS,
                          stop=ai_usage.stop_from_response("bedrock", response))
        except Exception:
            pass


class AttemptEvidenceUnavailable(ai_spend_guard.AISpendLimitExceeded):
    """The caller's pre-attempt evidence could not be recorded: no SDK call.

    A refusal, like a spend ceiling: never retried, never a fallback trigger.
    """

    def __init__(self):
        super().__init__("attempt_evidence", "heavy")


# MON-02-BE-03B-A1: an optional per-context observer run AFTER the final
# consent check and BEFORE each physical SDK invocation. It lets a metered
# caller durably record "a physical attempt may have started" ahead of the
# call it protects. Unset (every other caller) = no-op.
_attempt_observer = contextvars.ContextVar("ai_attempt_observer", default=None)


@contextmanager
def attempt_observer(callback):
    token = _attempt_observer.set(callback)
    try:
        yield
    finally:
        _attempt_observer.reset(token)


def _before_physical_attempt():
    observer = _attempt_observer.get()
    if observer is None:
        return
    try:
        observer()
    except ai_spend_guard.AISpendLimitExceeded:
        raise
    except Exception:
        # Unrecorded evidence never lets the call proceed.
        raise AttemptEvidenceUnavailable() from None


class AIInputBudgetExceeded(ai_spend_guard.AISpendLimitExceeded):
    """The final payload is over its feature's hard input budget.

    A spend refusal like any other: the same existing handlers turn it into
    the localized capacity/soft-error response, and none of them falls back to
    the other provider or retries. The message never states the budget.
    """

    def __init__(self, feature, provider_class):
        super().__init__("input", provider_class)
        self.feature = feature


def _provider_family(provider):
    return "bedrock" if str(provider).startswith("bedrock") else "openai"


def _max_attempts(family):
    # Extra attempts after the first (each one charged). Same counts the SDKs
    # used internally before this boundary existed: Bedrock 1, OpenAI 2.
    extra = BEDROCK_MAX_RETRIES if family == "bedrock" else OPENAI_MAX_RETRIES
    return 1 + max(0, int(extra))


def _is_timeout(exc):
    return "Timeout" in type(exc).__name__


def _is_retryable(exc):
    if _is_timeout(exc) or isinstance(exc, ai_spend_guard.AISpendLimitExceeded):
        return False
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status in _RETRYABLE_STATUS or status >= 500
    # Connection refused/reset. Both SDKs derive their timeout class from
    # APIConnectionError, which is why the timeout test above must come first.
    return any(cls.__name__ == "APIConnectionError" for cls in type(exc).__mro__)


def _outcome_of(exc):
    if _is_timeout(exc):
        return "timeout"
    if isinstance(exc, GeneratorExit):
        return "client_disconnect"
    return "provider_error"


def _record_rejection(feature, family, model, bound, subject):
    _log.warning("[AI-BUDGET] input_budget_exceeded provider=%s model=%s feature=%s",
                 family, ai_usage.normalize_model(family, model), feature)
    try:
        ai_usage.emit(feature=feature, provider=family, model=model,
                      outcome="input_budget_rejected", subject_id=subject,
                      input_bound=bound)
    except Exception:
        pass
    try:
        from app.services import runtime_metrics
        runtime_metrics.increment(
            "AiInputBudgetRejections",
            dimensions={"Class": ai_spend_guard.provider_class(family)})
    except Exception:
        pass


def check_payload(feature, provider, payload, reduce=None, spend_class=None):
    """Validate (and if needed deterministically reduce) a FROZEN payload.

    Returns ``(payload, bound, images)``; raises AIInputBudgetExceeded.
    Separate from admit() only so the policy is testable on its own; admit()
    is the one production caller.
    """
    family = _provider_family(provider)
    cls = spend_class or ai_spend_guard.provider_class(family)
    feature = ai_input_budget.normalize_feature(feature)
    budget = ai_input_budget.INPUT_BUDGETS[feature]
    subject = ai_spend_guard.current_subject()
    model = payload.get("model")

    max_tokens = payload.get("max_tokens")
    if (not isinstance(max_tokens, int) or max_tokens <= 0
            or max_tokens > ai_input_budget.OUTPUT_BUDGETS[feature]):
        # Output is half the per-call cost; an uncapped or over-cap request is
        # a code defect, refused before anything is spent.
        _record_rejection(feature, family, model, None, subject)
        raise AIInputBudgetExceeded(feature, cls)

    try:
        bound, images = ai_input_budget.input_upper_bound(payload)
    except ai_input_budget.UnboundablePayload:
        _record_rejection(feature, family, model, None, subject)
        raise AIInputBudgetExceeded(feature, cls)

    while bound > budget and reduce is not None:
        reduced = reduce(payload)
        if reduced is None:
            break
        payload = reduced
        bound, images = ai_input_budget.input_upper_bound(payload)

    if bound > budget or images > ai_input_budget.IMAGE_LIMITS[feature]:
        _record_rejection(feature, family, model, bound, subject)
        raise AIInputBudgetExceeded(feature, cls)
    return payload, bound, images


class Admission:
    """One admitted logical provider call. Single use."""

    def __init__(self, *, feature, provider, payload, bound, images, charge,
                 deadline, tool_round, subject, spend_class=None):
        self.feature = feature
        self.provider = provider
        self.family = _provider_family(provider)
        self._payload = payload
        self.input_bound = bound
        self.images = images
        self._charge = charge
        self._deadline = deadline
        self.tool_round = tool_round
        self.subject = subject
        self.spend_class = spend_class
        self._used = False
        # Inside a logical operation (retry ladder, provider fallback, repair)
        # every admission fences on the operation's ORIGINAL generation; a
        # newer grant never re-authorizes old work.
        self.consent_generation = ai_consent.admission_generation(subject, feature)
        try:
            self.admission_id = uuid.uuid4().hex
        except Exception:
            self.admission_id = None

    @property
    def model(self):
        return self._payload.get("model")

    def _take(self, transport):
        if self._used:
            raise RuntimeError("an admission covers exactly one provider call")
        self._used = True
        extra = set(transport) - _TRANSPORT_KWARGS
        if extra:
            # Anything token-bearing must be in the payload admit() checked.
            raise TypeError(f"non-transport kwargs after admission: {sorted(extra)}")
        return {k: v for k, v in transport.items() if v is not None}

    def _emit(self, outcome, attempt, response=None):
        # Everything that interprets or writes telemetry is non-authoritative.
        # A malformed usage object or broken sink cannot alter the SDK result.
        try:
            usage = None
            if response is not None:
                try:
                    usage = ai_usage.usage_from_response(self.family, response)
                except Exception:
                    pass
            source = "provider" if usage else "estimated"
            if not usage:
                usage = {"input_tokens": self.input_bound}
            ai_usage.emit(
                feature=self.feature, provider=self.family, model=self.model,
                outcome=outcome, attempt=attempt, tool_round=self.tool_round,
                subject_id=self.subject, usage=usage, usage_source=source,
                input_bound=self.input_bound, image_units=self.images,
                output_cap=self._payload.get("max_tokens"),
                admission_id=self.admission_id,
                stop=(ai_usage.stop_from_response(self.family, response)
                      if response is not None else None))
        except Exception:
            pass

    def _emit_guard_rejection(self):
        try:
            ai_usage.emit(feature=self.feature, provider=self.family, model=self.model,
                          outcome="guard_rejected", tool_round=self.tool_round,
                          subject_id=self.subject, input_bound=self.input_bound,
                          image_units=self.images, admission_id=self.admission_id)
        except Exception:
            pass

    def _remaining(self):
        if self._deadline is None:
            return None
        return self._deadline - time.monotonic()

    def create(self, method, **transport):
        """Blocking call with charged, bounded transient retries."""
        transport = self._take(transport)
        from app.services.ai_allowances import execution as allowance_execution
        # A comparison's one attempt already uses its unit's image ceiling: a
        # transport retry could only turn a transient failure into a refusal.
        attempts = 1 if self.feature in {"coach_weekly_review", "coach_weekly_review_workouts", "vision_comparison"} or ai_recovery.single_attempt_active() else _max_attempts(self.family)
        for attempt in range(1, attempts + 1):
            allowance_execution.check_provider(self.subject, self.feature)
            if attempt > 1 and self._charge:
                # A retry is a new paid attempt: admitted like one. A refusal
                # propagates — the guard's "stop" is never retried.
                try:
                    ai_spend_guard.charge(self.provider, feature=self.feature)
                except ai_spend_guard.AISpendLimitExceeded:
                    self._emit_guard_rejection()
                    raise
            kwargs = copy.deepcopy(self._payload)
            bounded_transport = dict(transport)
            bounded_transport["timeout"] = min(float(transport.get("timeout", 30.0)), 30.0)
            try:
                # SDK retries are disabled. Every physical attempt has a fresh
                # durable check after capacity/backoff, under the account fence.
                with ai_consent.dispatch(self.subject, self.feature, self.provider,
                                         kwargs, self.consent_generation):
                    _before_physical_attempt()
                    allowance_execution.before_attempt(self.subject, self.feature,
                        provider=self.provider, payload=kwargs)
                    resp = method(**kwargs, **bounded_transport)
            except Exception as exc:
                self._emit(_outcome_of(exc), attempt)
                remaining = self._remaining()
                delay = min(_RETRY_MAX_SECONDS, _RETRY_BASE_SECONDS * (2 ** (attempt - 1)))
                delay *= 0.5 + random.random() * 0.5
                if (attempt < attempts and _is_retryable(exc)
                        and (remaining is None or remaining > delay + 1.0)):
                    time.sleep(delay)
                    if remaining is not None and "timeout" in transport:
                        transport["timeout"] = min(transport["timeout"],
                                                   max(1.0, self._remaining()))
                    continue
                raise
            self._emit("success", attempt, response=resp)
            return resp
        raise RuntimeError("unreachable")  # pragma: no cover

    @contextmanager
    def stream(self, method, **transport):
        """Streaming call: exactly one attempt (a stream is not replayable)."""
        transport = self._take(transport)
        from app.services.ai_allowances import execution as allowance_execution
        allowance_execution.check_provider(self.subject, self.feature)
        kwargs = copy.deepcopy(self._payload)
        with ai_consent.stream_dispatch(self.subject, self.feature, self.provider,
                                        kwargs, self.consent_generation):
            holder = _StreamUsage()
            _before_physical_attempt()
            allowance_execution.before_attempt(self.subject, self.feature,
                provider=self.provider, payload=kwargs)
            try:
                with method(**kwargs, **transport) as stream:
                    yield _StreamProxy(stream, holder)
            except BaseException as exc:
                self._emit(_outcome_of(exc), 1)
                raise
            if holder.final is None:
                self._emit("client_disconnect", 1)
            else:
                self._emit("success", 1, response=holder.final)


class _StreamUsage:
    final = None


class _StreamProxy:
    """The SDK stream, with get_final_message() observed for usage."""

    def __init__(self, stream, holder):
        self._stream = stream
        self._holder = holder

    def get_final_message(self):
        final = self._stream.get_final_message()
        self._holder.final = final
        return final

    def __getattr__(self, name):
        return getattr(self._stream, name)


@contextmanager
def admit(*, feature, provider, payload, deadline=None, tool_round=None,
          reduce=None, gate=True, charge=True):
    """Preserve terminal admission refusals across legacy nested helpers."""
    try:
        with _admit(feature=feature, provider=provider, payload=payload,
                    deadline=deadline, tool_round=tool_round, reduce=reduce,
                    gate=gate, charge=charge) as admission:
            yield admission
    except (ai_consent.ConsentDenied, ai_spend_guard.AISpendLimitExceeded) as error:
        from app.services.ai_allowances import execution as allowance_execution
        allowance_execution.provider_refused(error)
        raise


@contextmanager
def _admit(*, feature, provider, payload, deadline=None, tool_round=None,
           reduce=None, gate=True, charge=True):
    """Admit one provider call; yields an `Admission` to make it with.

    ``provider`` is the gate label: "bedrock", "bedrock-stream" or "openai".
    ``gate=False`` skips the capacity permit but still charges (menu OCR's
    historical path). ``charge=False`` is reserved for the deep-health probe,
    whose payload is a fixed one-word prompt with a one-token output.
    """
    if ai_consent.provider_binding(ai_spend_guard.current_subject(), feature) is None:
        raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    feature = ai_input_budget.normalize_feature(feature)
    frozen = copy.deepcopy(payload)
    # The routing policy adapts the frozen copy BEFORE the budget check, so
    # what is counted, consented and sent is one payload. Under claude55 an
    # unregistered model id or a 5.5-incompatible shape stops here.
    frozen, spend_class = ai_model_policy.prepare(
        feature, _provider_family(provider), frozen)
    frozen, bound, images = check_payload(feature, provider, frozen, reduce=reduce,
                                          spend_class=spend_class)
    subject = ai_spend_guard.current_subject()
    admission = Admission(
        feature=feature, provider=provider, payload=frozen, bound=bound,
        images=images, charge=charge, deadline=deadline, tool_round=tool_round,
        subject=subject, spend_class=spend_class)
    # A Coach turn's first round is admitted for the whole turn (see
    # ai_spend_guard.COACH_TURN_RESERVE); later rounds and retries charge per attempt.
    opener = feature == "coach" and tool_round == 1 and (gate or charge)
    with ai_spend_guard.class_scope(spend_class), ai_spend_guard.coach_turn_opener(opener):
        if gate:
            try:
                with ai_spend_guard.feature_scope(feature):
                    with model_concurrency_slot(provider, deadline=deadline):
                        yield admission
            except ai_spend_guard.AISpendLimitExceeded as exc:
                if not admission._used and not isinstance(exc, AIInputBudgetExceeded):
                    admission._emit_guard_rejection()
                raise
            return
        if charge:
            try:
                ai_spend_guard.charge(provider, feature=feature)
            except ai_spend_guard.AISpendLimitExceeded:
                admission._emit_guard_rejection()
                raise
        yield admission
