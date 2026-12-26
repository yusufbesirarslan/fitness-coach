"""Server-owned confirmation resolution for one Coach turn.

Pending workout/meal logs live on ``PendingAction``. Pending training-plan
mutations live on ``TrainingPlanConfirmationProposal``. Both are consumed here
from the raw user turn *before* the provider loop, using the same structural
CONFIRM/CANCEL/NONE parser as PR4. The model does not choose whether a pending
action executes.
"""
import json
import re
import unicodedata

from flask import current_app, g

from app.extensions import db
from app.i18n import t
from app.models import PendingAction
from app.observability import assign_request_id
from app.services import ai_consent, coach_capabilities, coach_plan_tools, plan_confirmation
from app.services.coach_memory_provenance import DisplayOnlyReply, display_only_reply
from app.services.coach_plan_policy import CANCEL, CONFIRM, NONE
from app.services.coach_plan_tools import results
from app.services.coach_plan_tools.executor import bind_typed_confirmation
from app.services.coach_plan_tools.proposals import PREVIEW_KEY, is_training_proposal
from app.services.coach_plan_tools import clarifications as clar_mod
from app.services.coach_plan_tools.grounding import (
    PROPOSED_REPS,
    PROPOSED_SETS,
    continuation_matches_record,
    current_user_message,
    followup_add_arguments,
    followup_mutation,
    invalid_candidate_result,
    is_continuation_attempt,
    matches_boundary_record,
    recover_no_tool_partial_add,
)
from app.services.coach_plan_tools.weekdays import (
    localize_weekday,
    localize_weekday_text,
)


_LOG_STAGE_TOOLS = frozenset({
    "fetch_nutrition_and_stage_log",
    "stage_workout_log",
})

# Pre-tool assistant prose is held until these tools finish. Meal staging is
# included: a preamble may already ask to save, and the server asks once.
_HELD_STREAM_TOOLS = frozenset(coach_plan_tools.PLAN_WRITE_TOOL_NAMES) | frozenset(
    coach_plan_tools.nutrition.WRITE_TOOL_NAMES) | frozenset({
    "fetch_nutrition_and_stage_log",
    "stage_workout_log",
    "confirm_and_commit_workout_log",
    "cancel_pending_log",
})

_PLAN_CHANGE_PATTERNS = (
    r"\b(?:add|addition|change|exercise|plan|remove|replace|workout)\b",
    r"\b(?:antrenman|degisik\w*|egzersiz|ekle\w*|cikar\w*|yerine)\b",
    r"\bprogram\w*\b",
    # Turkish case suffixes ("planındaki", "planına"): \bplan\b alone missed
    # them, so a TR offer about the plan was never checked (F-RB-02).
    r"\bplan\w+\b",
)
#: Prose that treats a change as ALREADY waiting for the user's yes: it claims a
#: durable pending proposal exists. Without the matching pending row the whole
#: reply is replaced (unchanged rule) — the message is built around a falsehood.
_PENDING_CLAIM_PATTERNS = (
    r"\bconfirm\b",
    r"\bonay\w*\b",
    r"\b(?:reply|say) yes\b",
    r"(?<!no )\b(?:proposal|plan (?:edit|change)) (?:is |has been )?"
    r"(?:ready|pending|prepared|staged|queued)\b",
    r"\b(?:i|we)(?:'ve| have)? (?:just )?(?:prepared|staged|queued) "
    r"(?:\w+ ){0,4}(?:proposal|edit|change)\b",
    r"\b(?:hazirladim|hazirlandi)\b",
)
#: Prose that OFFERS to make a change later ("Would you like me to swap it?").
#: Nothing is pending, so a bare "yes" can never execute it
#: (``should_block_plan_mutation``) — the offer is a false confirmation offer
#: and is removed, but only the offering sentence(s): the rest of the reply may
#: be a grounded READ answer the user asked for (F-RB-02, #547 FD-7).
_OFFER_PATTERNS = (
    r"\b(?:would you like|do you want)(?: me)? to\b",
    r"\b(?:can|may|shall|should) (?:i|we)\b",
    r"\bister misin\b",
    r"\b(?:ekle|cikar|degistir)\w* mi\b",
)

#: Domain terms in claims. Tool evidence can disambiguate a completion with
#: no domain terms, but cannot override a domain named in the claim.
TRAINING_DOMAIN = "training_plan"
NUTRITION_DOMAIN = "nutrition_plan"
LOG_DOMAIN = "log"
_TRAINING_TERMS = re.compile(
    r"\b(?:exercises?|workouts?|training|sets?|reps?|curls?|bench press|antrenman\w*|egzersiz\w*"
    r"|tekrar\w*|idman\w*)\b")
_NUTRITION_TERMS = re.compile(
    r"\b(?:meals?|breakfast|lunch|dinner|snacks?|foods?|nutrition|diet|calories"
    r"|kcal|macros?|carbs?|ogun\w*|kahvalti\w*|ogle yemeg\w*|aksam yemeg\w*"
    r"|beslenme\w*|diyet\w*|yemeg\w*|yemek\w*|besin\w*|kalori\w*|porsiyon\w*)\b")

_TOOL_EVIDENCE_ATTR = "_coach_turn_tool_evidence"
_READ_EVIDENCE_ATTR = "_coach_turn_read_evidence"
_ELSEWHERE_ATTR = "_coach_pending_elsewhere_seen"

#: Interrogatives that ask the user to SUPPLY a value rather than to approve
#: one. Their presence exempts a reply from the confirmation guard below.
#:
#: "Which day would you like me to add it to?" matches both pattern sets above
#: — "add" plus "would you like ... to" — and was therefore replaced wholesale
#: by "please repeat the exercise, day, sets, and reps". That is the opposite
#: of what the guard is for: the model was not claiming a proposal exists, it
#: was asking for the one discriminator the server still needs, and discarding
#: the question made the user retype a request they had already made.
#:
#: Asking for a value and inviting a bare "yes" are different acts, and this is
#: the difference: "Shall I add Dumbbell Curl to Monday?" names every value and
#: wants approval — still suppressed; "Which day?" names none and wants an
#: answer — allowed through. The execution boundary is unaffected either way:
#: a bare "yes" with nothing pending is still refused by
#: ``should_block_plan_mutation``, which is the guard that actually prevents a
#: mutation, not this one.
#: Narrow on purpose. A bare ``what``/``kac\w*`` would exempt "what a great
#: week" and "kaçırdın" (you missed one), quietly retiring the guard instead of
#: correcting it; only the forms that actually ask for one of the fields the
#: server grounds are listed.
_INFORMATION_REQUEST_PATTERNS = (
    r"\bwhich\b",
    r"\bwhat (?:day|weekday|exercise|sets?|reps?)\b",
    r"\bhow many\b",
    r"\bhangi\w*\b",
    r"\bkac\b",
)

#: Prose reporting a plan mutation as ALREADY DONE. The confirmation guard above
#: catches a claimed *proposal*; this catches a claimed *completion*, which is
#: the strictly worse lie and was not covered.
#:
#: Production request ``217f5ce0`` is the whole reason this exists. The provider
#: emitted "Done — Dumbbell Biceps Curl has been added to your Monday workout."
#: and no ``[COACH][PLAN_TOOL]`` line was ever written: no tool ran, no plan row
#: moved, and the user was told their plan had changed. Nothing in the server
#: refused it, because the sentence asks for no confirmation — it announces a
#: fact. A past-tense claim needs *evidence*, not a matching intent.
#:
#: The bare interjection ("done", "all set", "tamamdır") is deliberately NOT
#: listed. It appears in ordinary advice — "once you're done with your workout"
#: — and the topic gate would not save it, so listing it would suppress good
#: coaching copy. Only an explicit completion predicate over a mutation verb
#: counts. That leaves "Done — X has been added" caught by its second clause,
#: which is the clause that actually makes the false claim.
_COMPLETION_CLAIM_PATTERNS = (
    # "has been added", "was replaced", "have been removed"
    r"\b(?:ha[sv]e? been|was|were) (?:successfully |already |now )?"
    r"(?:added|removed|replaced|updated|changed|swapped|moved|deleted)\b",
    # "I added", "I've just updated", "we have replaced"
    r"\b(?:i|we)(?:'ve| have)? (?:just |now |already |successfully )*"
    r"(?:added|removed|replaced|updated|changed|swapped|moved|deleted)\b",
    # "your Monday workout is updated", "the plan is now changed"
    r"\b(?:is|are) (?:now )?"
    r"(?:updated|added|replaced|removed|changed|swapped|moved|deleted)\b",
    # Turkish first-person past (-dim) and passive past (-di).
    r"\b(?:ekledim|ekledik|cikardim|kaldirdim|degistirdim|guncelledim"
    r"|tasidim|sildim|hallettim)\b",
    r"\b(?:eklendi|cikarildi|kaldirildi|degistirildi|guncellendi"
    r"|tasindi|silindi)\b",
)

#: Next to a server-owned meal question (``staged_meal_question``) the model's
#: own save question, promise or "saved" claim is removed. Statements about the
#: diary ("Your diary shows 900 kcal") are not matched.
_SAVE_WORDS = (
    r"\b(?:log|logs|logged|logging|save|saved|saving|record|recorded|diary|journal|track)\b",
    r"\badd (?:it|this|that|these|them)\b",
    r"\b(?:kaydet\w*|kayded\w*|kaydi\w*|gunlugu\w*)\b",
)
_SAVE_ACTS = (
    r"\b(?:i|we)(?:'ll| will| can| could|'d)(?: \w+){0,2} (?:log|save|record|track|add (?:it|this|that))\b",
    r"\b(?:i|we)(?:'ve| have)?(?: just| now| already| successfully)* "
    r"(?:logged|saved|recorded|added (?:it|this|that|these|them))\b",
    r"\badded to your (?:food )?(?:diary|log|journal)\b",
    r"\b(?:is|are|was|been|it's|that's)(?: now| already| successfully)* (?:logged|saved|recorded)\b",
    r"^\W*(?:logged|saved|recorded)\b",
    r"\b(?:now|already) in your (?:food )?(?:diary|log|journal)\b",
    r"\b(?:reply|say|answer|type|write) yes\b",
    r"\b(?:let me know|just say|want me to|if you(?:'d| would)? (?:like|want))\b.*"
    r"\b(?:log|save|record|track|diary|add (?:it|this|that))\b",
    r"\b(?:kaydettim|kaydettik|kaydedildi|kaydederim|kaydedebilirim|kaydedecegim|kaydedeyim)\b",
    r"\bekle(?:yeyim|yebilirim|rim|yecegim|dim|dik|ndi)\b",
    r"\bevet (?:yaz\w*|de|dersen|demen\w*|diye)\b",
)
_PLAN_WORDS = re.compile(r"\b(?:plan\w*|program\w*)\b")
# Unlike ``_SENTENCE_RE`` a decimal point ("1.2 g") does not end a sentence.
_MEAL_SENTENCE_RE = re.compile(
    r"(?:[^.!?…\n]|(?<=\d)\.(?=\d))*(?:[.!?…]+[\"')\]*_”’]*|\n|$)")
_CLAUSE_BREAK_RE = re.compile(r"[,;:]\s+|\s+[-–—]\s+")


def resolve_pending_turn(user_id, language="tr"):
    """Consume a pending confirmation from this turn's intent, or ask.

    Returns a user-facing reply when the provider loop must not run, else
    ``None``. Fail closed: mixed pending kinds never execute on a bare yes.
    """
    try:
        _ensure_request_id()
    except RuntimeError:
        return None
    intent = coach_plan_tools.current_confirmation_intent()
    plan_pending = _plan_pending(user_id)
    if intent in (CONFIRM, CANCEL):
        bind_typed_confirmation(plan_pending.public_id if plan_pending is not None else None)
    # C2: only while the Nutrition boundary is available (None otherwise, with
    # no read), so a closed gate never blocks ordinary chat.
    observed = (_raw_pending(user_id)
                if coach_plan_tools.nutrition.tools_enabled() else None)
    nutrition_id = (observed.public_id if observed is not None
                    and observed.command_type == coach_plan_tools.nutrition.COMMAND else None)
    if nutrition_id is None and _pending_row_filtered(user_id):
        # The one pending row is bound to another conversation or is stale
        # (#547 FD-5 / N-FTPC-02): C1 must not re-discover it by itself.
        nutrition_pending, nutrition_denied = None, False
    else:
        nutrition_pending, nutrition_denied = coach_plan_tools.nutrition.pending_quote_state(
            user_id, nutrition_id)
    if nutrition_denied and intent in (CONFIRM, CANCEL):
        return t("coach.nutrition.confirm_unavailable", locale=language)
    log_pending = active_log_pending(user_id)
    n = (int(plan_pending is not None) + int(nutrition_pending is not None)
         + int(log_pending is not None))
    if n == 0:
        if intent in (CONFIRM, CANCEL) and _pending_elsewhere_seen():
            # The only pending change belongs to another conversation: never
            # executed or cancelled from here, and never prompted here.
            return t("coach.confirm.pending_other_conversation", locale=language)
        if intent == CANCEL:
            # Closed gate only: a typed cancel releases a stranded Nutrition
            # quote, reusing the row _plan_pending just loaded. Any other turn
            # never looks at it.
            stranded = _raw_pending(user_id)
            if (stranded is not None
                    and stranded.command_type == coach_plan_tools.nutrition.COMMAND
                    and coach_plan_tools.nutrition.release_stranded(user_id, stranded.public_id)):
                return t("coach.confirm.cancelled", locale=language)
        return _complete_grounded_followup(user_id, language)
    if n > 1:
        if intent == CANCEL:
            return _cancel_all(user_id, language, plan_pending, nutrition_pending)
        return t("coach.confirm.ambiguous", locale=language)
    if intent == NONE:
        return t("coach.confirm.clarify", locale=language)
    if nutrition_pending is not None and intent in (CONFIRM, CANCEL):
        return _resolve_nutrition(
            user_id, nutrition_pending.proposal_id,
            "confirm" if intent == CONFIRM else "cancel", language)
    if intent == CONFIRM:
        if plan_pending is not None:
            return _confirm_plan(user_id, language)
        return _confirm_log(user_id, log_pending, language)
    if intent == CANCEL:
        if plan_pending is not None:
            return _cancel_plan(user_id, language)
        return _cancel_log(user_id, language)
    return None


def reply_after_tools(user_id, language="tr", tool_results=None):
    """Server-owned user copy once this turn's tools have settled.

    Pending proposals stay future-tense. APPLY_NOW / replayed mutations use
    past-tense success copy so the model cannot ask for confirmation after
    persistence already succeeded. Grounded clarifications (missing
    prescription, unknown exercise, ambiguous workout) are also owned here
    so the model cannot persist a guess after asking.
    """
    pending = canonical_pending_prompt(user_id, language)
    if pending:
        return pending
    owned = _reply_after_settled_tools(user_id, language, tool_results)
    if owned is None:
        return None
    question = staged_meal_question(language)
    return owned if question is None else _with_meal_question(owned, question)


def _reply_after_settled_tools(user_id, language, tool_results):
    owned = _nutrition_reply(tool_results, language, user_id)
    if owned:
        return owned
    applied = []
    clarifications = []
    for payload in tool_results or ():
        if (not isinstance(payload, dict)
                or payload.get("domain") == coach_plan_tools.nutrition.DOMAIN):
            # C2: Nutrition refusals/clarifications are the model's to ask,
            # guided by the server instruction in the tool result.
            continue
        if payload.get("status") in (
                results.STATUS_APPLIED, results.STATUS_REPLAYED):
            applied.append(payload)
        elif payload.get("status") == results.STATUS_NEEDS_INPUT:
            clarifications.append(payload)
    if applied:
        return _format_plan_applied(applied[-1], language)
    if clarifications:
        return _format_plan_clarification(
            clarifications[-1], language, user_id)
    return None


REPLY_MODEL = "model"
REPLY_MODEL_TRIMMED = "model_trimmed"
REPLY_SERVER = "server"
REPLY_REJECTED = "rejected"


def grounded_provider_reply(user_id, language, text):
    """Ground provider prose in server-owned state and turn evidence.

    Returns only the reply; ``ground_provider_reply`` also says whether it is
    the provider's text unchanged, the provider's text with offer sentences
    removed, or server-owned copy.
    """
    return ground_provider_reply(user_id, language, text)[0]


def ground_provider_reply(user_id, language, text, note=""):
    """Ground the reply; a meal staged in this turn adds the server's question.

    The question is server-owned state, so no prose rule can remove it, and
    "nothing was changed or saved" copy never stands in for a waiting meal: a
    rejected claim simply leaves the question alone. ``note`` follows prose
    that is kept next to a question.
    """
    question = staged_meal_question(language)
    if question is None:
        return _ground_prose(user_id, language, text)
    prose, kind = _without_meal_save_prose(text), REPLY_MODEL
    if prose:
        prose, kind = _ground_prose(user_id, language, prose)
    if kind == REPLY_REJECTED and (
            coach_plan_tools.capability_request.requested_this_turn(user_id) is None):
        prose = ""
    if prose and note and kind in (REPLY_MODEL, REPLY_MODEL_TRIMMED):
        prose = f"{prose}\n\n{note}"
    return _with_meal_question(prose, question), (
        REPLY_MODEL_TRIMMED if prose else REPLY_SERVER)


def _ground_prose(user_id, language, text):
    """Ground no-tool plan replies in server-owned state and evidence.

    The bounded partial-ADD recovery reads only the raw user turn and creates
    clarification state; it never reads provider prose as mutation authority and
    never executes a plan write. The two prose guards below are not intent
    classifiers: completion copy is never read as an instruction to make itself
    true.

    1. **A claimed completion needs execution evidence.** The assistant may say
       a plan change HAS happened only when this turn actually moved persisted
       state (``plan_changed_this_turn``, which is fail-safe FALSE and counts a
       replay because the plan on disk really did change). No evidence → the
       claim is replaced with truthful copy.
    2. **A claimed proposal needs a durable pending row** — the original guard.

    Order matters: an announced completion is the stronger falsehood, so it is
    settled first. Both run on whatever prose reached this boundary, so the
    invariant holds for Bedrock and for the OpenAI fallback alike — and it was
    the fallback that produced the sentence this first rule exists for.

    Check each sentence's completion or confirmation claim against canonical
    evidence for its own domain. Structured tool context helps resolve an
    otherwise unqualified completion or select fallback copy. An ambiguous
    confirmation cannot borrow another sentence's domain or any pending row.
    """
    reply = text or ""
    requested = coach_plan_tools.capability_request.requested_this_turn(user_id)
    # V12-04 / PR #603 Task 05: a permission offer exists ONLY when the model
    # called the closed ``request_coach_capability`` tool this turn and the
    # server's predicates held (``requested``). The user's text is never read
    # here to manufacture an offer or to replace the model's reply: without a
    # structured request the reply is grounded like any other turn.
    # P1-WSB-1201 review P2-1, IR_PATH_A_01 P2-2: after any capability request
    # recovery would replace the permission reply next to the card. While the
    # Training write capability is still missing (``missing``, offered or not),
    # the plan tools are not published, so no clarification may be stored for
    # an edit that cannot follow: server state decides, the model's reply stands.
    if (not coach_plan_tools.plan_tool_attempted_this_turn() and requested is None
            and coach_capabilities.TRAINING_PLAN_WRITE
            not in coach_plan_tools.capability_request.missing(user_id)):
        try:
            recovered = recover_no_tool_partial_add(user_id)
        except clar_mod.ClarificationAuthorityUnavailable:
            return DisplayOnlyReply(t("coach.plan.clarification_unavailable", locale=language)), REPLY_SERVER
        if recovered is not None:
            return _format_plan_clarification(recovered, language, user_id), REPLY_SERVER

    sentences = _sentences(reply)
    evidence = turn_evidence_domains()
    context = reply_domains(reply)
    plan_topic = _matches(_PLAN_CHANGE_PATTERNS, _normalized(reply))
    for sentence in sentences:
        domains = reply_domains(sentence)
        if not (plan_topic or domains) or not _claims_completed_plan_change(sentence):
            continue
        if not domains and len(evidence) == 1 and (not context or context == evidence):
            domains = evidence
        unsupported = _unsupported_completion_domains(domains)
        if unsupported or not domains:
            rejected = unsupported or context or evidence
            return (_requested_copy(requested, rejected, language)
                    or _no_change_copy(rejected, language, user_id)), REPLY_REJECTED

    kept = []
    removed_domains = set()
    removed_offer = False
    # A reply that asks the user to SUPPLY a missing value ("Which day? Shall I
    # add it 3x10?") keeps its offer: the offer only frames the question, and a
    # bare "yes" still executes nothing (``should_block_plan_mutation``). Reply
    # level, as before Phase 1; a pending-proposal CLAIM is never exempt.
    asks_for_value = _matches(_INFORMATION_REQUEST_PATTERNS, _normalized(reply))
    for sentence in sentences:
        normalized = _normalized(sentence)
        pending_claim = _claims_pending_proposal(sentence)
        offer = _matches(_OFFER_PATTERNS, normalized)
        domains = reply_domains(sentence)
        if (not (plan_topic or (domains and pending_claim)) or not (pending_claim or offer)
                or (not pending_claim and asks_for_value)):
            kept.append(sentence)
            continue
        if len(domains) == 1 and _pending_in(user_id, domains):
            kept.append(sentence)
            continue
        if pending_claim:
            rejected = domains or context or evidence
            return (_requested_copy(requested, rejected, language)
                    or _no_proposal_copy(rejected, language, user_id)), REPLY_REJECTED
        removed_offer = True
        removed_domains.update(domains)

    if not removed_offer:
        return reply, REPLY_MODEL
    remainder = re.sub(r"[ \t]+\n", "\n", "".join(kept))
    remainder = re.sub(r"\n{3,}", "\n\n", remainder).strip()
    if _substantive(remainder):
        return remainder, REPLY_MODEL_TRIMMED
    rejected = removed_domains or context or evidence
    return (_requested_copy(requested, rejected, language)
            or _no_proposal_copy(rejected, language, user_id)), REPLY_REJECTED


def reset_turn_evidence():
    """Forget the previous turn's tool evidence (called at turn start)."""
    try:
        g.pop(_TOOL_EVIDENCE_ATTR, None)
        g.pop(_READ_EVIDENCE_ATTR, None)
        g.pop(_ELSEWHERE_ATTR, None)
        g.pop(_FILTERED_ATTR, None)
    except RuntimeError:
        pass


def note_tool_outcome(name, payload):
    """Record one dispatched tool's domain and status for this turn.

    Structured evidence only (tool name → domain, the tool's own ``status``);
    never the provider's prose. Fail-safe: no app context records nothing.
    """
    domain = _tool_domain(name)
    if domain is None:
        return
    status = payload.get("status") if isinstance(payload, dict) else None
    try:
        evidence = getattr(g, _TOOL_EVIDENCE_ATTR, None)
        if evidence is None:
            evidence = []
            setattr(g, _TOOL_EVIDENCE_ATTR, evidence)
        evidence.append((domain, status if isinstance(status, str) else None))
        if status == "ok" and name in _READ_TOOLS():
            # #547 F-RBR-02: a saved-plan READ that returned content to the
            # model. Domain only; the payload itself is never kept.
            reads = set(getattr(g, _READ_EVIDENCE_ATTR, ()) or ())
            reads.add(domain)
            setattr(g, _READ_EVIDENCE_ATTR, frozenset(reads))
    except RuntimeError:
        pass


def _READ_TOOLS():
    return frozenset({coach_plan_tools.READ_PLAN_TOOL, coach_plan_tools.nutrition.READ_TOOL})


def turn_read_domains():
    """Saved-plan domains successfully READ by this turn's tools (sorted)."""
    try:
        return sorted(getattr(g, _READ_EVIDENCE_ATTR, ()) or ())
    except RuntimeError:
        return []


def turn_evidence_domains():
    """Plan domains whose tools ran this turn (any outcome)."""
    try:
        evidence = getattr(g, _TOOL_EVIDENCE_ATTR, None) or ()
    except RuntimeError:
        return frozenset()
    return frozenset(domain for domain, _status in evidence)


def reply_domains(text):
    """Plan domains named by the prose itself."""
    normalized = _normalized(text)
    found = set()
    if _TRAINING_TERMS.search(normalized):
        found.add(TRAINING_DOMAIN)
    if _NUTRITION_TERMS.search(normalized):
        found.add(NUTRITION_DOMAIN)
    return frozenset(found)


def _tool_domain(name):
    if name in coach_plan_tools.nutrition.TOOL_NAMES:
        return NUTRITION_DOMAIN
    if (name == coach_plan_tools.READ_PLAN_TOOL
            or name in coach_plan_tools.PLAN_WRITE_TOOL_NAMES):
        return TRAINING_DOMAIN
    return None


def _unsupported_completion_domains(domains):
    unsupported = set(domains)
    if TRAINING_DOMAIN in domains and coach_plan_tools.training_plan_changed_this_turn():
        unsupported.remove(TRAINING_DOMAIN)
    if NUTRITION_DOMAIN in domains and coach_plan_tools.nutrition.changed_this_turn():
        unsupported.remove(NUTRITION_DOMAIN)
    return unsupported


def _pending_in(user_id, domains):
    """A durable pending quote of the claim's single explicit domain."""
    if TRAINING_DOMAIN in domains:
        return _plan_pending(user_id) is not None
    if not coach_plan_tools.nutrition.tools_enabled():
        return False
    observed = _raw_pending(user_id)
    if observed is None or observed.command_type != coach_plan_tools.nutrition.COMMAND:
        return False
    quote, denied = coach_plan_tools.nutrition.pending_quote_state(user_id, observed.public_id)
    return quote is not None and not denied


def _only_nutrition(domains):
    return NUTRITION_DOMAIN in domains and TRAINING_DOMAIN not in domains


def _format_batch_proposal(payload, language):
    """V12-05: every change of one all-or-nothing proposal, one line each."""
    lines = []
    for item in payload.get("operations") or ():
        kind, op = item.get("type"), item.get("payload") or {}
        day = _day_for_copy(op.get("day") or "", language)
        changes = [t(f"coach.confirm.prescription_{key}", locale=language, value=op[key])
                   for key in ("sets", "reps") if key in op and kind != "add_exercise"]
        if kind == "add_exercise":
            line = t("coach.confirm.batch_add", locale=language, day=day,
                     exercise=op.get("exercise") or "", sets=op.get("sets") or "",
                     reps=op.get("reps") or "")
        elif kind == "remove_exercise":
            line = t("coach.confirm.batch_remove", locale=language, day=day,
                     exercise=results.remove_target_label(
                         op.get("exercise") or "", op.get("match_sets"), op.get("match_reps")))
        elif kind == "replace_exercise":
            key = "batch_replace_prescription" if changes else "batch_replace"
            line = t(f"coach.confirm.{key}", locale=language, day=day,
                     exercise=op.get("exercise") or "", replacement=op.get("replacement") or "",
                     prescription=", ".join(changes))
        elif kind == "update_exercise_prescription":
            line = t("coach.confirm.batch_prescription", locale=language, day=day,
                     exercise=op.get("exercise") or "", prescription=", ".join(changes))
        elif kind == "move_training_day":
            line = t("coach.confirm.batch_move", locale=language, day=day,
                     target=_day_for_copy(op.get("target_day") or "", language))
        else:
            return t("coach.confirm.propose_plan", locale=language)
        lines.append(line)
    if not lines:
        return t("coach.confirm.propose_plan", locale=language)
    return t("coach.confirm.propose_batch", locale=language, count=len(lines),
             changes="\n".join(lines))


def _edits_available(user_id, nutrition):
    """Server state: could this owner's Coach make that edit in this turn?

    Tier 1 (founder 12-20): the fallback copies below ask the user to repeat
    the edit details. That is only truthful while the domain's edit tools are
    actually open for the owner; otherwise (capability missing, gate closed)
    it invites an edit that cannot follow, so the neutral copy is used. Never
    reads the user's text; any fault → False (the neutral copy).
    """
    try:
        if nutrition:
            return coach_plan_tools.nutrition.turn_authorities(user_id) is not None
        executor = coach_plan_tools.executor
        return bool(executor.plan_mutation_tools_enabled()
                    and executor.training_write_authorized(user_id))
    except Exception:
        return False


@display_only_reply
def _no_change_copy(domains, language, user_id):
    nutrition = _only_nutrition(domains)
    if not _edits_available(user_id, nutrition):
        return _nothing_changed(nutrition, language)
    if nutrition:
        return t("coach.nutrition.no_plan_change", locale=language)
    return t("coach.confirm.no_plan_change", locale=language)


def _nothing_changed(nutrition, language):
    key = "coach.nutrition.nothing_changed" if nutrition else "coach.confirm.nothing_changed"
    return t(key, locale=language)


_TRAINING_CAPABILITY = coach_capabilities.TRAINING_PLAN_WRITE
_REQUEST_COPY = {
    _TRAINING_CAPABILITY: (TRAINING_DOMAIN, "coach.capability_request.training_no_change"),
    coach_capabilities.NUTRITION_PLAN_ACCESS: (NUTRITION_DOMAIN, "coach.capability_request.nutrition_no_change"),
}


def _requested_copy(requested, domains, language):
    """Permission copy for a rejected claim on the domain this turn requested.

    Only when every rejected domain is the requested capability's own (or none
    is named): a claim about another domain keeps its existing copy.
    """
    entry = _REQUEST_COPY.get(requested)
    if entry is None or set(domains or ()) - {entry[0]}:
        return None
    return _display_copy(entry[1], language)


@display_only_reply
def _display_copy(key, language):
    return t(key, locale=language)


@display_only_reply
def _no_proposal_copy(domains, language, user_id):
    nutrition = _only_nutrition(domains)
    if not _edits_available(user_id, nutrition):
        return _nothing_changed(nutrition, language)
    if nutrition:
        return t("coach.nutrition.no_proposal", locale=language)
    return t("coach.confirm.no_plan_proposal", locale=language)


# Sentence = text up to and including terminal punctuation, or a whole line.
_SENTENCE_RE = re.compile(r"[^.!?…\n]*(?:[.!?…]+[\"')\]*_]*|\n|$)")


def _sentences(text):
    return [piece for piece in _SENTENCE_RE.findall(text or "") if piece]


def _substantive(text):
    """Enough of an answer left to stand on its own (not a fragment)."""
    letters = sum(1 for char in text or "" if char.isalpha())
    return letters >= 20


def holds_stream_preamble(tool_names):
    """True when pre-tool prose must not reach the client yet."""
    return any(name in _HELD_STREAM_TOOLS for name in tool_names or ())


def should_block_plan_mutation(user_id):
    """Bare confirm/cancel with nothing pending must not start a new mutation."""
    intent = coach_plan_tools.current_confirmation_intent()
    if intent not in (CONFIRM, CANCEL):
        return False
    return _plan_pending(user_id) is None


def blocked_plan_mutation_payload():
    return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)


def canonical_pending_prompt(user_id, language="tr"):
    """User-facing propose copy for a pending created this turn.

    Future tense until persistence succeeds. Meal staging keeps model prose;
    its question is added by ``ground_provider_reply``.
    """
    if coach_plan_tools.proposal_created_this_turn():
        pending = _plan_pending(user_id)
        if pending is not None:
            return bind_proposal(_format_plan_proposal(pending, language), pending.public_id)
    pending = _log_staged_this_turn("log_workout")
    if pending is None or not log_pending_actionable(user_id, pending):
        return None
    return _format_workout_proposal(pending.payload or {}, language)


def _log_staged_this_turn(action_type):
    """This turn's latest staged log row (the one a "yes" saves) if it is one
    of ``action_type``."""
    try:
        staged_ids = getattr(g, "_coach_staged_ids", None) or set()
    except RuntimeError:
        return None
    if not staged_ids:
        return None
    try:
        pending = (
            PendingAction.query
            .filter(PendingAction.id.in_(list(staged_ids)))
            .order_by(PendingAction.created_at.desc(), PendingAction.id.desc())
            .first()
        )
    except Exception:
        return None
    return pending if pending is not None and pending.action_type == action_type else None


def staged_meal_question(language="tr"):
    """Server-owned save question for the meal staged in this turn, or ``None``.

    Not while a plan proposal of this turn also waits: a "yes" would then be
    ambiguous and save nothing.
    """
    pending = _log_staged_this_turn("log_meal")
    if (pending is None or coach_plan_tools.proposal_created_this_turn()
            or not log_pending_actionable(pending.user_id, pending)):
        return None
    return _format_meal_proposal(pending, language)


@display_only_reply
def _format_meal_proposal(pending, language):
    from app.services.nutrition_pipeline import clamp_serving_macros
    payload = pending.payload or {}
    # The same portion ceiling the commit applies: the calories that are saved.
    kcal = clamp_serving_macros(*(payload.get(key) for key in (
        "calories", "protein", "carbs", "fat")))[0]
    grams = str(payload.get("serving_size") or "").removesuffix(" g")
    if language == "tr":
        grams = grams.replace(".", ",")
    question = t("coach.confirm.propose_meal", locale=language, grams=grams, kcal=round(kcal),
                 food=" ".join(str(payload.get("food_name") or "").split()))
    if pending.id not in getattr(g, "_coach_assumed_weight_ids", ()):
        return question
    return t("coach.confirm.meal_weight_assumed", locale=language, grams=grams) + "\n" + question


def _with_meal_question(prose, question):
    """``question`` last, once. Display-only like every proposal copy, so the
    staged food name and weight are never replayed to a model."""
    reply = DisplayOnlyReply(f"{prose}\n\n{question}" if prose else question)
    reply.display_kind = "proposal"
    return reply


def _without_meal_save_prose(text):
    """The model's prose without its own save question or "saved" claim.

    Values in the same sentence are kept ("That's 90 kcal, shall I log it?").
    A claim that names a plan or training is left to ``_ground_prose``.
    """
    kept = []
    for sentence in _MEAL_SENTENCE_RE.findall(text or ""):
        if not _saves_meal(sentence):
            kept.append(sentence)
            continue
        for match in reversed(list(_CLAUSE_BREAK_RE.finditer(sentence))):
            values = sentence[:match.start()]
            clause = _CLAUSE_BREAK_RE.split(values)[-1]
            if any(char.isdigit() for char in clause) and not _saves_meal(values):
                kept.append(values + ".")
                break
        if sentence.endswith("\n"):
            kept.append("\n")
    prose = re.sub(r"[ \t]+\n", "\n", "".join(kept))
    prose = re.sub(r"\n{3,}", "\n\n", prose).strip()
    return prose if any(char.isalnum() for char in prose) else ""


def _saves_meal(sentence):
    plain = re.sub(r"[*_\"“”]", "", sentence.replace("’", "'"))
    normalized = _normalized(plain).strip()
    asks = "?" in sentence or _matches(_OFFER_PATTERNS, normalized)
    if asks and _matches(_SAVE_WORDS + _SAVE_ACTS, normalized):
        return True
    if _PLAN_WORDS.search(normalized) or _TRAINING_TERMS.search(normalized):
        return False
    return _matches(_SAVE_ACTS + _PENDING_CLAIM_PATTERNS, normalized) or (
        asks and re.search(r"\bekle\w*", normalized) is not None)


def active_log_pending(user_id):
    """The user's latest staged log that this turn did not itself create."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        return None
    try:
        pending = (
            PendingAction.query
            .filter_by(user_id=user_id)
            .order_by(PendingAction.created_at.desc(), PendingAction.id.desc())
            .first()
        )
    except Exception:
        return None
    if pending is None:
        return None
    from app.services import ai_coach
    if ai_coach._staged_this_turn(pending.id):
        return None
    if not log_pending_actionable(user_id, pending):
        return None
    return pending


def should_refuse_new_staging(user_id):
    """Whether a new meal/workout stage would restart or mix confirmation."""
    intent = coach_plan_tools.current_confirmation_intent()
    if intent in (CONFIRM, CANCEL):
        return True
    if _any_plan_pending(user_id, include_elsewhere=True):
        return True
    if (coach_plan_tools.plan_changed_this_turn()
            or coach_plan_tools.proposal_created_this_turn()):
        return True
    return False


def staging_refusal_payload():
    return {
        "status": "error",
        "message": (
            "Bekleyen bir onay var veya bu tur onay/iptal. Yeni kayıt stage "
            "etme; ilgili confirm/cancel yolunu kullan."
        ),
    }


def filter_coach_tool_defs(defs, user_id=None):
    """Hide log staging when a confirmation is in flight or being answered.

    Confirm/cancel log tools stay published so a bypassed interceptor can still
    dispatch them. Staging is what restarts the confirmation loop.
    """
    intent = coach_plan_tools.current_confirmation_intent()
    plan_pending = (_any_plan_pending(user_id, include_elsewhere=True)
                    if user_id else False)
    log_pending = active_log_pending(user_id) if user_id else None
    hide_stage = (
        intent in (CONFIRM, CANCEL)
        or plan_pending
        or log_pending is not None
        or _pending_elsewhere_seen()
    )
    if not hide_stage:
        return list(defs)
    return [tool for tool in defs if tool.get("name") not in _LOG_STAGE_TOOLS]


def _ensure_request_id():
    try:
        if not getattr(g, "request_id", None):
            assign_request_id()
    except RuntimeError:
        pass


def _normalized(text):
    """Accent-stripped, case-folded text for pattern matching.

    One helper, so the completion guard and the confirmation guard cannot come
    to different conclusions about the same sentence.
    """
    stripped = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(
        char for char in stripped if not unicodedata.combining(char)
    ).casefold().replace("ı", "i")


def _matches(patterns, normalized):
    return any(re.search(pattern, normalized) for pattern in patterns)


def _claims_completed_plan_change(text):
    """Recognize a completion predicate in an already plan-related reply."""
    return _matches(_COMPLETION_CLAIM_PATTERNS, _normalized(text))


def _claims_pending_proposal(text):
    """Whether the prose treats a change as already awaiting the user's yes."""
    normalized = _normalized(text)
    return any(re.search(pattern, normalized)
               for pattern in _PENDING_CLAIM_PATTERNS)


def direct_resolution_reply(result, language="tr"):
    """Server copy for a native Confirm/Cancel button result (B2).

    The same sentences a typed "evet"/"hayır" produces, so both answers read
    alike. Only resolved outcomes have copy; refusals are typed errors.
    """
    status = result.get("status")
    if result.get("domain") == coach_plan_tools.nutrition.DOMAIN:
        if status in (results.STATUS_APPLIED, results.STATUS_REPLAYED):
            return str(_format_nutrition_applied(result, language))
        if status == results.STATUS_CANCELLED:
            return t("coach.confirm.cancelled", locale=language)
        return None
    if status in (results.STATUS_APPLIED, results.STATUS_REPLAYED,
                  results.STATUS_NO_OP):
        return str(_format_plan_applied(result, language))
    if status == results.STATUS_CANCELLED:
        return t("coach.confirm.cancelled", locale=language)
    return None


_RAW_PENDING_CACHE = "_coach_raw_pending_cache"


def _raw_pending(user_id):
    """The one pending row of any plan domain (request-cached on ``g``).

    The cache only ever holds the result of the latest successful
    ``_plan_pending`` read; after a failed read it is absent and this reads
    afresh (or answers ``None`` on a broken session) — never a stale row.
    """
    try:
        cache = getattr(g, _RAW_PENDING_CACHE, None)
        if cache is not None and cache[0] == user_id:
            return cache[1]
        row = _bound_row(user_id, plan_confirmation.get_pending(user_id))
        setattr(g, _RAW_PENDING_CACHE, (user_id, row))
        return row
    except Exception:
        return None


def _invalidate_raw_pending():
    try:
        g.pop(_RAW_PENDING_CACHE, None)
    except RuntimeError:  # no app context
        pass


def _plan_pending(user_id):
    _invalidate_raw_pending()  # a failed read below must not leave an old row
    try:
        row = plan_confirmation.get_pending(user_id)
    except Exception:
        return None
    row = _bound_row(user_id, row)
    try:
        setattr(g, _RAW_PENDING_CACHE, (user_id, row))
    except RuntimeError:
        pass
    return row if is_training_proposal(row) else None


def _any_plan_pending(user_id, *, include_elsewhere=False):
    """Block new log staging while a plan proposal still owns the pending slot.

    ``include_elsewhere``: a row bound to ANOTHER conversation still owns the
    account-wide slot, so it blocks staging (mixed confirmation) but never
    counts as something this conversation may offer, prompt or confirm.
    """
    if _plan_pending(user_id) is not None:
        return True
    if include_elsewhere and _pending_elsewhere_seen():
        return True
    if not coach_plan_tools.nutrition.tools_enabled():
        return False
    observed = _raw_pending(user_id)
    return observed is not None and observed.command_type == coach_plan_tools.nutrition.COMMAND


# ── Conversation + authority-generation binding (#547 FD-5, N-FTPC-02) ───────
#
# WS-A owns ``coach_conversation_scope`` (contract §7). Every pending read in
# this module goes through ``verdict``: CURRENT → actionable here; OTHER →
# never executed, prompted or offered here, row kept, ``elsewhere`` recorded;
# STALE (authority generation changed — withdraw + regrant —, deleted or
# unbound origin) → never actionable or republished: a Training proposal is
# retired (``plan_confirmation.mark_stale``), a log PendingAction deleted, and
# the turn continues as if nothing were pending, so a fresh legitimate request
# proceeds under the CURRENT authority. C1 retires Nutrition pairs atomically.
# A verdict that cannot be computed is
# never actionable and never invalidates anything.

_FILTERED_ATTR = "_coach_pending_row_filtered"
_VERDICT_UNKNOWN = "unknown"


def _scope():
    from app.services import coach_conversation_scope
    return coach_conversation_scope


def _stored_generation(payload):
    context = (payload or {}).get(ai_consent.PAYLOAD_AUTHORITY_KEY)
    if isinstance(context, dict):
        generation = context.get("generation")
        if type(generation) is int:
            return generation
    return None


def _verdict(user_id, payload, stored_generation=None):
    scope = _scope()
    stored = payload.get(scope.PAYLOAD_KEY) if isinstance(payload, dict) else None
    try:
        return scope.verdict(user_id, stored, stored_generation=stored_generation)
    except Exception:
        db.session.rollback()
        return _VERDICT_UNKNOWN


def _note_elsewhere(user_id, payload, domain):
    scope = _scope()
    try:
        setattr(g, _ELSEWHERE_ATTR, domain)
    except RuntimeError:
        pass
    try:
        scope.elsewhere(user_id, (payload or {}).get(scope.PAYLOAD_KEY), domain)
    except Exception:
        db.session.rollback()


def _pending_elsewhere_seen():
    try:
        return getattr(g, _ELSEWHERE_ATTR, None) is not None
    except RuntimeError:
        return False


def _pending_row_filtered(user_id):
    try:
        marker = getattr(g, _FILTERED_ATTR, None)
    except RuntimeError:
        return False
    return marker == user_id


def _mark_filtered(user_id):
    try:
        setattr(g, _FILTERED_ATTR, user_id)
    except RuntimeError:
        pass


def _bound_row(user_id, row):
    """``row`` when it is actionable in this conversation, else ``None``."""
    if row is None:
        return None
    payload = row.command_payload if isinstance(row.command_payload, dict) else {}
    nutrition = row.command_type == coach_plan_tools.nutrition.COMMAND
    domain = NUTRITION_DOMAIN if nutrition else TRAINING_DOMAIN
    scope = _scope()
    if (nutrition and not scope.enforced()
            and payload.get(scope.PAYLOAD_KEY) is None):
        # Unstamped C2 quote (pre-binding): its generation lives in C1's
        # operation authorities, which C1 re-fences on every read and
        # resolution (``pending_quote_state`` → definitive denial retires
        # it). That IS the N-FTPC-02 fence for Nutrition; nothing is
        # prompted or executed before it. While conversations are enforced
        # an unstamped quote is STALE through ``verdict`` (rule 3).
        return row
    verdict = _verdict(user_id, payload,
                       None if nutrition else _stored_generation(payload))
    if verdict == scope.CURRENT:
        return row
    _mark_filtered(user_id)
    if verdict == scope.OTHER:
        _note_elsewhere(user_id, payload, domain)
    elif verdict == scope.STALE:
        _retire_stale_proposal(user_id, row.public_id)
    current_app.logger.info(
        "coach_pending event=not_actionable domain=%s verdict=%s", domain, verdict)
    return None


def _retire_stale_proposal(user_id, public_id):
    try:
        plan_confirmation.mark_stale(user_id, public_id)
    except Exception:
        db.session.rollback()


def bound_log_blocks_staging(user_id):
    """Protect a live, bound log from replacement by another chat."""
    scope = _scope()
    for row in PendingAction.query.filter_by(user_id=user_id):
        payload = row.payload
        if not isinstance(payload, dict) or scope.PAYLOAD_KEY not in payload:
            continue
        verdict = _verdict(user_id, payload, _stored_generation(payload))
        if verdict == scope.OTHER:
            _note_elsewhere(user_id, payload, LOG_DOMAIN)
            return True
        if verdict != scope.CURRENT and verdict != scope.STALE:
            return True
    return False


def log_pending_actionable(user_id, pending):
    """Whether a staged log row may be prompted/confirmed in this turn.

    STALE rows are deleted (never resurrected under a newer grant); OTHER rows
    stay for their own conversation.
    """
    if pending is None:
        return False
    payload = pending.payload if isinstance(pending.payload, dict) else {}
    verdict = _verdict(user_id, payload, _stored_generation(payload))
    scope = _scope()
    if verdict == scope.CURRENT:
        return True
    if verdict == scope.OTHER:
        _note_elsewhere(user_id, payload, LOG_DOMAIN)
    elif verdict == scope.STALE:
        try:
            db.session.delete(pending)
            db.session.commit()
        except Exception:
            db.session.rollback()
    current_app.logger.info(
        "coach_pending event=not_actionable domain=%s verdict=%s", LOG_DOMAIN, verdict)
    return False


def _resolve_nutrition(user_id, proposal_id, decision, language):
    """Typed yes/no for a Nutrition quote: C1 resolution, before any model."""
    try:
        result = coach_plan_tools.nutrition.execute_resolution(
            user_id, proposal_id, decision)
    except ai_consent.ConsentDenied as denied:
        # C1 already retired a definitively unusable quote; an outage keeps it.
        if denied.status >= 500:
            return t("coach.nutrition.confirm_failed", locale=language)
        if decision == "cancel":
            return t("coach.confirm.cancelled", locale=language)
        return t("coach.nutrition.confirm_unavailable", locale=language)
    status = result.get("status")
    if status in (results.STATUS_APPLIED, results.STATUS_REPLAYED):
        # Display-only, like Training's typed confirm: saved plan content in
        # this copy must never become model-visible conversation memory.
        return _format_nutrition_applied(result, language)
    if status == results.STATUS_CANCELLED:
        return t("coach.confirm.cancelled", locale=language)
    if result.get("error") in ("NO_PENDING_CONFIRMATION", "PENDING_CONFIRMATION_STALE"):
        return t("coach.nutrition.confirm_unavailable", locale=language)
    return t("coach.nutrition.confirm_failed", locale=language)


def _nutrition_reply(tool_results, language, user_id):
    """Server-owned copy for a Nutrition proposal, undo or minimum refusal."""
    for payload in reversed(list(tool_results or ())):
        if (not isinstance(payload, dict)
                or payload.get("domain") != coach_plan_tools.nutrition.DOMAIN):
            continue
        status = payload.get("status")
        if status == results.STATUS_CONFIRMATION_REQUIRED:
            return bind_proposal(_format_nutrition_proposal(payload, language),
                                 coach_plan_tools.nutrition.quote_public_id_this_turn())
        if status in (results.STATUS_APPLIED, results.STATUS_REPLAYED):
            if payload.get("operation") == "undo":
                return t("coach.nutrition.undone", locale=language)
            return _format_nutrition_applied(payload, language)
        if status == results.STATUS_NO_OP:
            return t("coach.nutrition.unchanged", locale=language)
        if payload.get("error") == "BELOW_MINIMUM":
            return t("coach.nutrition.below_minimum", locale=language,
                     minimum=coach_plan_tools.nutrition.service.plan_minimum(user_id))
    return None


def bind_proposal(reply, public_id):
    """#547 F-RBR-01: the exact durable proposal this proposal copy shows.

    Set only where the copy is formatted from that proposal (Training: the
    pending row created this turn; Nutrition: the quote prepared this turn).
    A workout-log proposal carries none and is replayed with an unknown outcome.
    """
    if isinstance(reply, DisplayOnlyReply) and isinstance(public_id, str) and public_id:
        reply.proposal_public_id = public_id
    return reply


def _number_copy(value):
    if type(value) not in (int, float):
        return None
    rounded = round(float(value), 1)
    return str(int(rounded)) if rounded == int(rounded) else str(rounded)


def _macros_copy(values, language, keys):
    numbers = [_number_copy((values or {}).get(k)) for k in keys]
    if any(n is None for n in numbers):
        return t("coach.nutrition.macros_unknown", locale=language)
    kcal, protein, carbs, fat = numbers
    return t("coach.nutrition.macros", locale=language, kcal=kcal,
             protein=protein, carbs=carbs, fat=fat)


_MEAL_MACROS = ("kalori", "protein", "karb", "yag")
_DAY_MACROS = ("toplam_kalori", "toplam_protein", "toplam_karb", "toplam_yag")


def _change_copy(change, language):
    kind = change.get("kind")
    return t("coach.nutrition.change_" + (kind if kind in ("replace", "add", "remove") else "add"),
             locale=language, item=change.get("item") or "",
             replacement=change.get("replacement") or "")


@display_only_reply
def _format_nutrition_proposal(payload, language):
    change = payload.get("change") or {}
    totals = payload.get("day_totals") or {}
    meal = coach_plan_tools.nutrition.meal_label(change.get("meal") or "", language)
    return t("coach.nutrition.propose", locale=language, meal=meal,
             change=_change_copy(change, language),
             before=_macros_copy(payload.get("before"), language, _MEAL_MACROS),
             after=_macros_copy(payload.get("after"), language, _MEAL_MACROS),
             day_before=_macros_copy(totals.get("before"), language, _DAY_MACROS),
             day_after=_macros_copy(totals.get("after"), language, _DAY_MACROS),
             notice=t("coach.nutrition.estimate_notice", locale=language, meal=meal))


@display_only_reply
def _format_nutrition_applied(payload, language):
    change = payload.get("change") or {}
    meal = coach_plan_tools.nutrition.meal_label(change.get("meal") or "", language)
    return t("coach.nutrition.applied", locale=language, meal=meal,
             change=_change_copy(change, language),
             after=_macros_copy(payload.get("after"), language, _MEAL_MACROS),
             day_after=_macros_copy((payload.get("day_totals") or {}).get("after"),
                                    language, _DAY_MACROS))


def _confirm_plan(user_id, language):
    result = coach_plan_tools.execute_plan_tool(
        user_id, coach_plan_tools.CONFIRM_TOOL, {})
    status = result.get("status")
    if status in (results.STATUS_APPLIED, results.STATUS_REPLAYED,
                  results.STATUS_NO_OP):
        return _format_plan_applied(result, language)
    return t("coach.confirm.plan_failed", locale=language)


def _cancel_plan(user_id, language):
    result = coach_plan_tools.execute_plan_tool(
        user_id, coach_plan_tools.CANCEL_PENDING_TOOL, {})
    if result.get("status") == results.STATUS_CANCELLED:
        return t("coach.confirm.cancelled", locale=language)
    if result.get("status") == results.STATUS_REPLAYED:
        return _format_plan_applied(result, language)
    return t("coach.confirm.plan_failed", locale=language)


@display_only_reply
def _confirm_log(user_id, pending, language):
    from app.services import ai_coach
    action_type = pending.action_type
    payload = dict(pending.payload or {})
    if action_type == "log_workout":
        raw = ai_coach._tool_confirm_and_commit_workout_log(user_id)
        copy_key = "coach.confirm.workout_logged"
    else:
        raw = ai_coach._tool_confirm_and_commit_meal_log(user_id)
        copy_key = "coach.confirm.meal_logged"
    try:
        result = json.loads(raw)
    except (TypeError, ValueError):
        result = {}
    if result.get("status") != "committed":
        return t("coach.confirm.clarify", locale=language)
    logged = result.get("logged") or payload
    if action_type == "log_workout":
        extra = {
            "exercise": logged.get("exercise_name") or "",
            "sets": logged.get("sets") or "",
            "reps": logged.get("reps") or "",
        }
    else:
        extra = {"food": logged.get("food_name") or ""}
    return t(copy_key, locale=language, **extra)


def _cancel_log(user_id, language):
    from app.services import ai_coach
    ai_coach._tool_cancel_pending_log(user_id)
    return t("coach.confirm.cancelled", locale=language)


def _cancel_all(user_id, language, plan_pending, nutrition_pending):
    from app.services import ai_coach
    if plan_pending is not None:
        result = coach_plan_tools.execute_plan_tool(
            user_id, coach_plan_tools.CANCEL_PENDING_TOOL, {})
        if result.get("status") != results.STATUS_CANCELLED:
            return t("coach.confirm.plan_failed", locale=language)
    if nutrition_pending is not None:
        try:
            outcome = coach_plan_tools.nutrition.execute_resolution(
                user_id, nutrition_pending.proposal_id, "cancel")
        except ai_consent.ConsentDenied as denied:
            # < 500: C1 retired it (cannot apply). >= 500: still pending.
            outcome = {"status": "error" if denied.status >= 500 else "cancelled"}
        if outcome.get("status") != results.STATUS_CANCELLED:
            return t("coach.nutrition.confirm_failed", locale=language)
    if active_log_pending(user_id) is not None:
        ai_coach._tool_cancel_pending_log(user_id)
    return t("coach.confirm.cancelled", locale=language)


@display_only_reply
def _format_workout_proposal(payload, language):
    return t(
        "coach.confirm.propose_workout",
        locale=language,
        exercise=payload.get("exercise_name") or "",
        sets=payload.get("sets") or "",
        reps=payload.get("reps") or "",
    )


def _day_for_copy(value, language):
    return localize_weekday_text(
        localize_weekday(value or "", language), language)


@display_only_reply
def _format_plan_proposal(pending, language):
    payload = pending.command_payload or {}
    kind = pending.command_type
    if kind == "batch_plan_change":
        return _format_batch_proposal(payload, language)
    day = _day_for_copy(payload.get("day") or "", language)
    if kind == "add_exercise":
        return t(
            "coach.confirm.propose_plan_add",
            locale=language,
            exercise=payload.get("exercise") or "",
            day=day,
            sets=payload.get("sets") or "",
            reps=payload.get("reps") or "",
        )
    if kind == "remove_exercise":
        return t(
            "coach.confirm.propose_plan_remove",
            locale=language,
            exercise=results.remove_target_label(
                payload.get("exercise") or "",
                payload.get("match_sets"), payload.get("match_reps")),
            day=day,
        )
    if kind in ("replace_exercise", "update_exercise_prescription"):
        changes = [
            t(f"coach.confirm.prescription_{key}", locale=language, value=payload[key])
            for key in ("sets", "reps") if key in payload
        ]
        if kind == "update_exercise_prescription":
            return t("coach.confirm.propose_prescription", locale=language,
                     exercise=payload.get("exercise") or "", day=day,
                     prescription=", ".join(changes))
        if changes:
            return t("coach.confirm.propose_replace_prescription", locale=language,
                     exercise=payload.get("exercise") or "",
                     replacement=payload.get("replacement") or "", day=day,
                     prescription=", ".join(changes))
        return t(
            "coach.confirm.propose_plan_replace",
            locale=language,
            exercise=payload.get("exercise") or "",
            replacement=payload.get("replacement") or "",
            day=day,
        )
    if kind == "undo_last_change":
        return t("coach.confirm.propose_training_undo", locale=language)
    if kind == "move_training_day":
        target = _day_for_copy(payload.get("target_day") or "", language)
        preview = payload.get(PREVIEW_KEY) or {}
        if preview.get("source_rest") != preview.get("target_rest"):
            rest, other = (day, target) if preview["source_rest"] else (target, day)
            prompt = t("coach.confirm.propose_rest_swap", locale=language,
                       rest=rest, other=other)
        else:
            prompt = t("coach.confirm.propose_day_swap", locale=language, day=day, target=target)
        for moves_cardio, source, destination in (
            (preview.get("source_cardio"), day, target),
            (preview.get("target_cardio"), target, day),
        ):
            if moves_cardio:
                prompt += " " + t("coach.confirm.move_attached_cardio", locale=language,
                                   source=source, destination=destination)
        return prompt
    return t("coach.confirm.propose_plan", locale=language)


@display_only_reply
def _format_plan_applied(result, language):
    change = result.get("change") or {}
    operation = result.get("operation") or ""
    day = _day_for_copy(change.get("day") or "", language)
    if operation == "add_exercise":
        return t(
            "coach.confirm.plan_add",
            locale=language,
            exercise=change.get("exercise") or "",
            day=day,
        )
    if operation == "remove_exercise":
        return t(
            "coach.confirm.plan_remove",
            locale=language,
            exercise=results.remove_target_label(
                change.get("exercise") or "",
                change.get("match_sets"), change.get("match_reps")),
            day=day,
        )
    if operation == "replace_exercise":
        return t(
            "coach.confirm.plan_replace",
            locale=language,
            exercise=change.get("exercise") or "",
            replacement=change.get("replacement") or "",
            day=day,
        )
    return t("coach.confirm.plan_generic", locale=language)


def _complete_grounded_followup(user_id, language):
    """Apply a prescription the user just supplied or accepted.

    Completes a server-owned clarification record from the previous turn.
    Assistant chat text is not authority. Confirmation proposals are
    handled above via TrainingPlanConfirmationProposal. Shared-store
    failure fails closed: no mutation, truthful retry copy.
    """
    try:
        invalid = invalid_candidate_result(user_id)
        if invalid:
            return _format_plan_clarification(invalid, language, user_id)
        mutation = followup_mutation(user_id)
        if not mutation:
            arguments = followup_add_arguments(user_id)
            if not arguments:
                return None
            tool, arguments = "add_training_plan_exercise", arguments
        else:
            tool, arguments = mutation
        taken = clar_mod.consume(user_id)
        if taken is None:
            return None
        if (not matches_boundary_record(taken)
                or not continuation_matches_record(taken, tool, arguments)):
            # The arguments were planned from one read of a shared store and
            # the record actually taken is a different request. Consume-once
            # has already retired both; executing would run a mutation this
            # continuation never established.
            clar_mod.reject(taken, "authoritative_record_mismatch")
            return None
        result = coach_plan_tools.execute_plan_tool(user_id, tool, arguments)
    except clar_mod.ClarificationAuthorityUnavailable:
        if is_continuation_attempt(current_user_message()):
            return t("coach.plan.clarification_unavailable", locale=language)
        return None
    if result.get("status") in (results.STATUS_APPLIED, results.STATUS_REPLAYED):
        return _format_plan_applied(result, language)
    if result.get("status") == results.STATUS_NEEDS_INPUT:
        return _format_plan_clarification(result, language, user_id)
    if result.get("status") == results.STATUS_CONFIRMATION_REQUIRED:
        return canonical_pending_prompt(user_id, language)
    return None


def _remove_candidates_hold(user_id, payload):
    """Whether the candidates about to be shown are the STORED ones.

    Same rule as ``_authority_holds``: the question may only offer the
    choices a later answer will actually be resolved against.
    """
    try:
        stored = clar_mod.load(user_id)
    except clar_mod.ClarificationAuthorityUnavailable:
        return False
    if not stored or stored.get("operation") != "remove_exercise":
        return False
    shown = ", ".join(
        f"{slot.get('sets')}x{slot.get('reps')}"
        for slot in stored.get("candidate_slots") or ())
    return bool(shown) and shown == (payload.get("detail") or "")


def _authority_holds(user_id, field, claimed):
    """Whether the executable clarification really carries ``claimed``.

    The reply may REFLECT authoritative state; it may not CREATE it. Copy that
    says "You asked for 15 reps" is a claim about the record a later
    continuation will execute, so it may only be emitted when that exact field
    reads back from the record itself — never from the payload that is about
    to become the sentence. Anything else (no record, a superseded one, a
    shared store that cannot be read) fails closed.
    """
    if claimed in (None, ""):
        return False
    try:
        stored = clar_mod.load(user_id)
    except clar_mod.ClarificationAuthorityUnavailable:
        return False
    if not stored:
        return False
    return str(stored.get(field) or "") == str(claimed)


def _clarification_record_matches(user_id, payload):
    try:
        stored = clar_mod.load(user_id)
    except clar_mod.ClarificationAuthorityUnavailable:
        return False
    if not stored or stored.get("reason") != payload.get("reason"):
        return False
    change = payload.get("change") or {}
    if stored["reason"] == "ambiguous_workout":
        candidates = ", ".join(stored.get("candidate_days") or ())
        return candidates == payload.get("detail") and (
            not change.get("exercise") or
            _normalized(change["exercise"]) == _normalized(stored.get("exercise") or ""))
    if payload.get("operation") and payload["operation"] != stored.get("operation"):
        return False
    if stored["reason"] == "exercise_suggest" and payload.get("detail") != stored.get("suggestion"):
        return False
    return all(not change.get(field) or _normalized(str(change[field])) ==
               _normalized(str(stored.get(field) or "")) for field in ("day", "exercise"))


@display_only_reply
def _format_plan_clarification(payload, language, user_id):
    reason = payload.get("reason") or ""
    change = payload.get("change") or {}
    day = _day_for_copy(change.get("day") or "", language)
    exercise = change.get("exercise") or ""
    detail = localize_weekday_text(payload.get("detail") or "", language)
    if (reason in ("missing_prescription", "exercise_suggest", "ambiguous_workout")
            and not _clarification_record_matches(user_id, payload)):
        return DisplayOnlyReply(t("coach.plan.clarification_unavailable", locale=language))
    if reason == "missing_prescription":
        label = detail if detail and detail != reason else day
        label = localize_weekday_text(label, language)
        return t(
            "coach.plan.ask_sets_reps",
            locale=language,
            label=label,
            day=day,
            exercise=exercise,
            sets=PROPOSED_SETS,
            reps=PROPOSED_REPS,
        )
    if reason == "missing_reps":
        sets = change.get("sets") or ""
        if not _authority_holds(user_id, "sets", sets):
            return t("coach.plan.clarification_unavailable", locale=language)
        return t(
            "coach.plan.ask_reps",
            locale=language,
            exercise=exercise,
            sets=sets,
        )
    if reason == "missing_sets":
        reps = change.get("reps") or ""
        if not _authority_holds(user_id, "reps", reps):
            return t("coach.plan.clarification_unavailable", locale=language)
        return t(
            "coach.plan.ask_sets",
            locale=language,
            exercise=exercise,
            reps=reps,
        )
    if reason == "exercise_unknown":
        return t(
            "coach.plan.exercise_unknown",
            locale=language,
            exercise=exercise or detail,
        )
    if reason == "exercise_suggest":
        return t(
            "coach.plan.exercise_suggest",
            locale=language,
            exercise=exercise,
            suggestion=detail,
        )
    if reason == "ambiguous_workout":
        candidates = [
            _day_for_copy(item.strip(), language)
            for item in str(detail).split(",") if item.strip()
        ]
        return t(
            "coach.plan.workout_ambiguous",
            locale=language,
            candidates=", ".join(candidates),
        )
    if reason == results.REASON_AMBIGUOUS_EXERCISE:
        if not _remove_candidates_hold(user_id, payload):
            return t("coach.plan.clarification_unavailable", locale=language)
        return t(
            "coach.plan.remove_ambiguous",
            locale=language,
            exercise=exercise,
            day=day,
            candidates=payload.get("detail") or "",
        )
    if reason == "workout_not_found":
        return t("coach.plan.workout_unknown", locale=language)
    return t("coach.plan.workout_unknown", locale=language)
