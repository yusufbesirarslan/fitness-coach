"""Server-owned Coach capability request (#533 / #547 F3 companion D-1).

When a Coach turn needs a capability the owner has not granted (Coach plan
editing, saved Nutrition Plan access), the write/read tools of that family are
simply not published, so the turn has no typed way to say "this needs a
permission". A client must never infer missing authority from reply text.

This module adds that typed signal and nothing else:

* **Publication.** One closed tool, ``request_coach_capability``, whose only
  argument is an enum of the capabilities that are actionable for THIS owner
  in THIS operation: the capability's launched contract is open, it is not in
  effect, every missing purpose is published and grantable for the account,
  and granting it would actually open a Coach tool (Training: the plan-tool
  flag; Nutrition: an approved saved-plan READ pair or the open C1 edit
  boundary). Nothing actionable → nothing published, so ordinary r2 chat and
  the tool list are byte-identical. It is never published on a typed
  confirm/cancel answer or without the user's own text this turn.
* **Execution.** The server re-checks the same predicate at call time and
  records the capability for the turn (first request wins; one per turn). The
  model-facing result is fixed. It never grants, stages a proposal, writes,
  reads plan content or changes allowance accounting.
* **Effect.** ``plan_effects.capability_request = {"capability", "purpose"}``
  on ``POST /api/v1/coach/messages`` only, re-verified at response time inside
  the same Coach operation (a consent change during the turn retires it). The
  purpose comes from ``coach_capabilities.SPECS``, never from the model.

What decides "this turn needed it" is the model's call of a closed tool —
the same intent channel every plan tool uses — bounded by server state the
model cannot touch. The tool establishes no authority: the most it can do is
offer the user a review of a permission the server already considers missing
and grantable. Nothing is replayed after a grant: the user re-sends their own
message.
"""
from flask import g

from app.services import ai_consent, coach_capabilities

from . import executor

REQUEST_CAPABILITY_TOOL = "request_coach_capability"

OUTCOME_OFFERED = "review_offered"
OUTCOME_UNAVAILABLE = "unavailable"
OUTCOMES = (OUTCOME_OFFERED, OUTCOME_UNAVAILABLE)

#: Order of the enum (and of the registry): Training first, then Nutrition.
CAPABILITIES = (coach_capabilities.TRAINING_PLAN_WRITE,
                coach_capabilities.NUTRITION_PLAN_ACCESS)

_REQUEST_ATTR = "_coach_capability_request"
_OFFERABLE_ATTR = "_coach_capability_offerable"


def reset_turn():
    for attr in (_REQUEST_ATTR, _OFFERABLE_ATTR):
        try:
            if hasattr(g, attr):
                delattr(g, attr)
        except RuntimeError:
            return


def _applicable(user_id, capability):
    """Would the owner's own grants open a Coach tool of this family now?"""
    if not executor.plan_mutation_tools_enabled():
        return False
    if capability == coach_capabilities.TRAINING_PLAN_WRITE:
        return True
    if capability == coach_capabilities.NUTRITION_PLAN_ACCESS:
        from . import nutrition
        return nutrition.capability_applicable(user_id)
    return False


def _user_asked():
    """The turn carries the user's own text and is not a confirm/cancel answer."""
    from .grounding import current_user_message
    if not current_user_message().strip():
        return False
    return executor.current_confirmation_intent() not in (executor.CONFIRM, executor.CANCEL)


def _open(user_id, capability):
    operation = ai_consent.current_operation()
    if (operation is None or operation.feature != "coach" or type(user_id) is not int
            or operation.owner != user_id):
        return False
    try:
        return bool(_applicable(user_id, capability)
                    and ai_consent.capability_request_open(user_id, capability))
    except Exception:
        return False


def offerable(user_id):
    """Actionable capabilities for this turn, cached per (owner, generation)."""
    operation = ai_consent.current_operation()
    if operation is None or not _user_asked():
        return ()
    key = (user_id, operation.generation)
    try:
        cached = getattr(g, _OFFERABLE_ATTR, None)
    except RuntimeError:
        return ()
    if cached is not None and cached[0] == key:
        return cached[1]
    found = tuple(capability for capability in CAPABILITIES if _open(user_id, capability))
    try:
        setattr(g, _OFFERABLE_ATTR, (key, found))
    except RuntimeError:
        pass
    return found


def tool_def(capabilities):
    return {
        "name": REQUEST_CAPABILITY_TOOL,
        "description": (
            "Call ONLY when the user explicitly asks in this message to change their "
            "training plan (" + coach_capabilities.TRAINING_PLAN_WRITE + ") or to read "
            "or change their saved Nutrition Plan (" + coach_capabilities.NUTRITION_PLAN_ACCESS
            + ") and that capability is listed here: it is currently not permitted. "
            "This grants nothing, reads nothing and changes nothing; the app shows the "
            "user a permission they may review, allow or decline. Never call it for "
            "advice, questions or anything else. After it, say no change was made and "
            "that the user can review the permission in the app, then answer normally."),
        "parameters": {
            "type": "object",
            "properties": {"capability": {"type": "string", "enum": list(capabilities)}},
            "required": ["capability"],
            "additionalProperties": False,
        },
    }


def published_tool_defs(user_id):
    """The request tool, only with something actionable (else nothing)."""
    capabilities = offerable(user_id)
    return (tool_def(capabilities),) if capabilities else ()


def _result(outcome):
    return {"status": "ok" if outcome == OUTCOME_OFFERED else "unsupported",
            "outcome": outcome}


def execute(user_id, arguments):
    """Record a request for the turn; never grants, reads or writes anything."""
    outcome = OUTCOME_UNAVAILABLE
    try:
        capability = arguments.get("capability") if (
            isinstance(arguments, dict) and set(arguments) == {"capability"}) else None
        if (capability in CAPABILITIES and _user_asked()
                and capability in offerable(user_id) and _open(user_id, capability)):
            outcome = OUTCOME_OFFERED
            try:
                if getattr(g, _REQUEST_ATTR, None) is None:
                    setattr(g, _REQUEST_ATTR, (user_id, capability))
            except RuntimeError:
                outcome = OUTCOME_UNAVAILABLE
    finally:
        executor._settle_transaction()
    executor._log(REQUEST_CAPABILITY_TOOL, outcome)
    return _result(outcome)


def requested_this_turn(user_id):
    """The capability this turn's request tool recorded for ``user_id``, else None.

    Server state only (the closed tool ran and was offered). Lets the reply
    guard keep a truthful "review the permission" reply instead of rewriting
    it into copy that asks for edit details the owner cannot apply yet.
    """
    try:
        recorded = getattr(g, _REQUEST_ATTR, None)
    except RuntimeError:
        return None
    if isinstance(recorded, tuple) and len(recorded) == 2 and recorded[0] == user_id:
        return recorded[1]
    return None


def turn_effect(user_id):
    """``plan_effects.capability_request`` or ``None``, re-verified now."""
    try:
        recorded = getattr(g, _REQUEST_ATTR, None)
    except RuntimeError:
        return None
    if not (isinstance(recorded, tuple) and len(recorded) == 2 and recorded[0] == user_id):
        return None
    capability = recorded[1]
    spec = coach_capabilities.spec(capability)
    if spec is None or not _open(user_id, capability):
        return None
    return {"capability": capability, "purpose": spec.purpose}


# --- V12-04: server fallback for an explicit request the model did not route --
#
# The request tool above depends on the model calling it. Founder QA
# (2026-12-16) saw explicit "change my plan" turns answered with a refusal and
# no way to grant the permission: the model answered in prose instead. The
# fallback below closes that gap without a new mechanism. When the turn ends
# with NO request recorded and NO plan tool attempted, and the user's OWN text
# this turn is an explicit edit (Training) or saved-plan (Nutrition) request,
# the server records the same request the tool would have, under the same
# predicates (``offerable`` + ``_open``: missing, grantable, active Coach
# operation, user text, not a confirm/cancel). It grants, reads and writes
# nothing; the effect is the existing ``plan_effects.capability_request``.
# Provider prose is never an input, only the raw user turn.

import re as _re
import unicodedata as _unicodedata

FALLBACK_OUTCOME = "review_offered_fallback"


def _fold(text):
    stripped = _unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in stripped if not _unicodedata.combining(c)).casefold().replace("ı", "i")


#: PR #603 review P2: the fallback needs POSITIVE evidence that the user told
#: Coach to act on the saved plan, not plan vocabulary. A clause qualifies only
#: in a directive form (EN: imperative / "can you" / "I want you to" at the
#: clause start; TR: imperative, "-ir misin", "-meni istiyorum" verb forms),
#: and the whole message is disqualified by any question, advice, hypothetical,
#: negation, diary or non-plan domain marker. A miss only means the pre-V12
#: behaviour (the model's own reply); a false offer is the defect.
_EN_EDIT = (r"add|remove|delete|drop|replace|swap|switch|change|update|modify|edit|move"
            r"|increase|decrease|reduce|lower|raise|rearrange|rebuild|redo|adjust")
_EN_READ = r"show|open|display|view"
_EN_LEAD = r"(?:(?:and|also|now|then|ok|okay|so|hey|coach|just|please|pls|kindly)\s+)*"
_EN_ASK = (r"(?:(?:can|could|would|will)\s+you\s+|i\s+(?:want|need|would\s+like|'d\s+like)"
           r"\s+you\s+to\s+|go\s+ahead\s+and\s+|let'?s\s+)?(?:(?:please|just|kindly)\s+)*")


def _en_directive(verbs):
    return _re.compile(r"^" + _EN_LEAD + _EN_ASK + r"(?:" + verbs + r")\b")


_EN_EDIT_DIRECTIVE = _en_directive(_EN_EDIT)
_EN_READ_DIRECTIVE = _en_directive(_EN_READ)

_TR_EDIT_STEMS = (r"ekle|cikar|sil|kaldir|degistir|guncelle|tasi|artir|arttir|azalt|dusur"
                  r"|duzenle|koy")
_TR_READ_STEMS = r"goster|ac"


def _tr_forms(stems):
    """One-token TR directive forms of ``stems`` (folded, full-token match)."""
    return _re.compile(
        r"(?:" + stems + r")(?:y?[iu]n(?:[iu]z)?|sene|sana|senize|saniza|y?[ea]l[iu]m)?")


def _tr_asks(stems):
    """Two-token TR request forms: '<stem>… misin' / '<stem>meni istiyorum'."""
    return _re.compile(
        r"\b(?:" + stems + r")\w*\s+m[iu]s[iu]n(?:[iu]z)?\b"
        r"|\b(?:" + stems + r")y?m[ea](?:n[iu]|n[iu]z[iu]|s[iu]n[iu])\s+"
        r"(?:istiyorum|isterim|istiyoruz|isteriz|rica)\w*")


_TR_EDIT_TOKEN, _TR_EDIT_ASK = _tr_forms(_TR_EDIT_STEMS), _tr_asks(_TR_EDIT_STEMS)
_TR_READ_TOKEN, _TR_READ_ASK = _tr_forms(_TR_READ_STEMS), _tr_asks(_TR_READ_STEMS)

#: Whole-message vetoes: a question about how/why, advice, a hypothetical, or
#: a negation anywhere means the user did not tell Coach to act.
_QUESTION = _re.compile(
    r"\b(?:how|why|what|which|when|where|whether)\b"
    r"|\b(?:nasil|neden|niye|nicin|ne zaman|hangi\w*|ne yapmali\w*)\b")
_ADVICE = _re.compile(
    r"\b(?:should|shall|ought|is it (?:ok|okay|good|better|worth|bad)|do you think"
    r"|would it be|is there any point|recommend|suggest|advice)\b"
    r"|\w+(?:meli|mali)\w*|\bsence\b|\bmantikli\b|\biyi (?:olur )?mu\b|\boner\w*|\btavsiye\w*"
    r"|\w+(?:[ea]y[iu]m|[ea]l[iu]m|sem|sam|sek|sak) m[iu]\w*")
_HYPOTHETICAL = _re.compile(
    r"\b(?:if|suppose|supposing|hypothetically|imagine|in theory|in case|wondering|curious)\b"
    r"|\b(?:eger|farz\w*|diyelim|varsay\w*|olsa\w*|teorik\w*|merak\w*)\b|\w+s[ae]ydi\w*")
_NEGATED = _re.compile(
    r"\b(?:don'?t|do not|doesn'?t|does not|never|no longer|stop|leave|keep|won'?t|without)\b"
    r"|\b(?:" + _TR_EDIT_STEMS + r")y?m[ea](?:y[iu]n(?:[iu]z)?|s[iu]n|s[iu]n[iu]z)?\b"
    r"|\b(?:istemiyorum|istemem|istemiyoruz|dokunma\w*|elleme\w*|kalsin)\b")
#: Logging food or anything diary-like is never the saved plan.
_DIARY = _re.compile(
    r"\b(?:log|logs|logged|logging|diary|journal|entry|entries|tracker)\b"
    r"|\b(?:gunlug\w*|gunluk\w*|kaydet\w*|kayit\w*|kayd\w*)\b")
#: Plan vocabulary of another domain (account, billing, schedule, settings).
_OTHER_DOMAIN = _re.compile(
    r"\b(?:subscription|payment|billing|premium|membership|account|profile|password|email"
    r"|notifications?|reminders?|language|settings?|username|phone|meeting|appointment"
    r"|calendar|travel|trip|data plan)\b"
    r"|\b(?:abonelik\w*|odeme\w*|uyelik\w*|hesab\w*|hesap\w*|profil\w*|sifre\w*|bildirim\w*"
    r"|hatirlat\w*|ayar\w*|toplanti\w*|randevu\w*|takvim\w*|seyahat\w*|tatil\w*)\b")
#: Food words keep a message out of the Training capability.
_FOOD = _re.compile(
    r"\b(?:food|foods|meal|meals|breakfast|lunch|dinner|snack|snacks|calorie|calories|macro"
    r"|macros|protein|carbs?|fat intake|recipe|nutrition|diet|eating)\b"
    r"|\b(?:yemek\w*|ogun\w*|kahvalti\w*|kalori\w*|atistirma\w*|tarif\w*|beslenme\w*"
    r"|diyet\w*|protein\w*)\b")
_TRAINING_OBJECT = _re.compile(
    r"\b(?:plan|program|programme|routine|split|workouts?|training|exercises?|sets?|reps?"
    r"|leg day|push day|pull day|upper day|lower day|rest day"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b"
    r"|\b(?:plan\w*|program\w*|antrenman\w*|egzersiz\w*|hareket\w*|idman\w*|set\w*"
    r"|pazartesi\w*|sali\w*|carsamba\w*|persembe\w*|cuma\w*|cumartesi\w*|pazar\w*)\b")
_NUTRITION_PLAN_OBJECT = _re.compile(
    r"\b(?:nutrition|meal|diet|eating|food) plan\b|\bmeal prep plan\b"
    r"|\bbeslenme (?:plan|program)\w*|\b(?:diyet|ogun) ?(?:plan|program)\w*")
_CLAUSE = _re.compile(r"[.!?;,\n]+|\s+(?:and then|then|but|ama|fakat|sonra)\s+")


def _clauses(text):
    return [c.strip() for c in _CLAUSE.split(text) if c and c.strip()]


def _directive(clause, en, tr_token, tr_ask):
    if en.search(clause) or tr_ask.search(clause):
        return True
    return any(tr_token.fullmatch(token) for token in _re.findall(r"\w+", clause))


def _named_exercise(message):
    """A catalog exercise named in the user's text (lexical + exact catalog)."""
    try:
        from .exercise_grounding import KIND_UNKNOWN, resolve_destination
        from .grounding import _exercise_from_text
        name = _exercise_from_text(message)
        return bool(name) and resolve_destination(name).kind != KIND_UNKNOWN
    except Exception:
        return False


def explicit_intent_capability(message):
    """The capability an EXPLICIT saved-plan request needs, else ``None``. Pure.

    Positive evidence only (PR #603 P2): some clause must be a directive to
    Coach (``_directive``) about the saved plan in that same clause. Training:
    an edit directive plus a training object or a catalog exercise, and no
    food words. Nutrition: an edit or show directive plus the saved Nutrition
    Plan. Any question/advice/hypothetical/negation/diary/other-domain marker
    in the message disqualifies it, so "How can I change my workout plan?",
    "I don't want you to change my workout plan.", "Please update Monday's
    food diary entry." and "Beslenme planımı nasıl değiştirebilirim?" offer
    nothing.
    """
    if not isinstance(message, str) or not message.strip():
        return None
    text = _fold(message).replace("’", "'").replace("‘", "'").replace("ʼ", "'")
    for veto in (_QUESTION, _ADVICE, _HYPOTHETICAL, _NEGATED, _DIARY, _OTHER_DOMAIN):
        if veto.search(text):
            return None
    clauses = _clauses(text)
    for clause in clauses:
        if _NUTRITION_PLAN_OBJECT.search(clause) and (
                _directive(clause, _EN_EDIT_DIRECTIVE, _TR_EDIT_TOKEN, _TR_EDIT_ASK)
                or _directive(clause, _EN_READ_DIRECTIVE, _TR_READ_TOKEN, _TR_READ_ASK)):
            return coach_capabilities.NUTRITION_PLAN_ACCESS
    if _NUTRITION_PLAN_OBJECT.search(text) or _FOOD.search(text):
        return None
    for clause in clauses:
        if _directive(clause, _EN_EDIT_DIRECTIVE, _TR_EDIT_TOKEN, _TR_EDIT_ASK) and (
                _TRAINING_OBJECT.search(clause) or _named_exercise(clause)):
            return coach_capabilities.TRAINING_PLAN_WRITE
    return None


def record_server_fallback(user_id):
    """Record the request the model did not make; return the capability or None.

    Only when nothing was requested and no plan tool ran this turn, the
    user's own text is an explicit request (``explicit_intent_capability``)
    and the capability is offerable AND open now. First request still wins.
    """
    if requested_this_turn(user_id) is not None:
        return None
    try:
        from . import plan_tool_attempted_this_turn
        if plan_tool_attempted_this_turn():
            return None
        from .grounding import current_user_message
        capability = explicit_intent_capability(current_user_message())
        if (capability is None or capability not in offerable(user_id)
                or not _open(user_id, capability)):
            return None
        if getattr(g, _REQUEST_ATTR, None) is not None:
            return None
        setattr(g, _REQUEST_ATTR, (user_id, capability))
    except RuntimeError:
        return None
    executor._log(REQUEST_CAPABILITY_TOOL, FALLBACK_OUTCOME)
    return capability
