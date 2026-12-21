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
model cannot touch. It is the ONLY source of an offer: no server code reads
the user's text or the model's prose to manufacture one (PR #603 Task 05,
founder Option B; the V12-04 lexical fallback was removed), so a turn
without the call keeps its normal, grounded Coach reply. The tool establishes no authority: the most it can do is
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
#: The call was well formed but its own slots say this is not an explicit,
#: present request on the user's own saved plan: nothing is recorded.
OUTCOME_NOT_REQUESTED = "not_requested"
OUTCOMES = (OUTCOME_OFFERED, OUTCOME_UNAVAILABLE, OUTCOME_NOT_REQUESTED)

#: Tier 1 F1 (founder 12-20): REQUIRED closed-enum slots the model fills about
#: the user's message. The server reads only these enum values (never the
#: user's text or the model's prose) and offers ONLY for the single
#: combination in ``OFFER_SLOTS``; any other well-formed combination is
#: ``not_requested``. The slots make the model state the four facts the
#: policy turns on; they establish no authority of their own.
SLOTS = {
    "whose_plan": ("own", "someone_else", "unclear"),
    "target": ("saved_plan", "new_or_sample_plan", "logged_or_past_workout",
               "app_or_subscription", "other"),
    "when": ("now", "later_or_conditional", "unclear"),
    "request": ("explicit_request", "question_or_advice", "declined_or_cancelled",
                "pain_or_injury", "unclear"),
}
OFFER_SLOTS = {"whose_plan": "own", "target": "saved_plan", "when": "now",
               "request": "explicit_request"}
ARGUMENT_NAMES = frozenset({"capability", *SLOTS})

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


#: Tier 1 F4 (draft, 21 Dec): B2 false offers came from five boundaries the
#: F1/F2 texts named but did not decide (deferral, same-day log, pain with an
#: edit, app/billing "plan", another person's plan). Each boundary below is
#: stated as a rule about the message's grammar, in the EN slot texts and the
#: TR policy alike, with examples that are not evaluation rows.
_SLOT_DESCRIPTIONS = {
    "whose_plan": ("Whose plan the message is about: the owner of the plan that would change "
                   "(or, for the Nutrition Plan, be shown). 'own' = the user's own saved plan; "
                   "'someone_else' = a friend's, family member's, client's, team's or your (the "
                   "coach's) plan. Making another person's plan match, copy or follow the "
                   "user's plan changes THEIR plan: 'someone_else'. \"Your plan\" said to you is "
                   "your plan: 'someone_else'. A person named only as the source of an idea, "
                   "while the user's own plan changes, leaves it 'own'."),
    "target": ("What the message is about: 'saved_plan' = the plan saved in this app and its "
               "upcoming workouts; 'new_or_sample_plan' = a new, example or draft plan; "
               "'logged_or_past_workout' = a workout already done today or earlier, its log, "
               "history or results; 'app_or_subscription' = the app, a subscription, payment "
               "or price \"plan\", or another app. "
               "Same day: a session tied to a time of day already past (\"this morning's\", "
               "\"at lunch\"), said to be done, skipped or missed, or referred to with \"from\" "
               "and a time today (\"the one from this evening\"), is 'logged_or_past_workout'; "
               "only today's or tonight's session named as planned, with no done or skipped "
               "fact, is 'saved_plan'. Adding cardio "
               "minutes or distance to \"my workout\" with no planned day named is a log "
               "entry: 'logged_or_past_workout'. "
               "App: exporting, downloading, printing, sharing or making a PDF of a plan, "
               "syncing it to a watch, device or another app, and how it looks on screen, are "
               "'app_or_subscription'. A length, tier or package attached to the word plan "
               "(monthly, annual, \"the 6-month one\", premium, free) is a billing term: "
               "'app_or_subscription'. A split or weekly structure (upper/lower, push/pull/legs, "
               "days per week) is 'saved_plan'."),
    "when": ("When the user wants the change made: 'now' = made in reply to this message, "
             "including a change to an upcoming day (\"move tomorrow's workout to Friday\"); "
             "'later_or_conditional' = the user puts the change itself off or makes it depend "
             "on something (\"tomorrow maybe\", \"next week\", \"after my exam\", "
             "\"not today\", \"if possible\"). "
             "Test the time words: if they name WHICH workout changes, as part of the workout's "
             "name (\"Saturday's session\", \"my next leg day\"), it is 'now'. If they say WHEN "
             "to make the change, standing on their own before or after the instruction "
             "(\"On Thursday, drop X\", \"Swap X for Y next Friday\", \"redo my split "
             "over the weekend\"), it is 'later_or_conditional', even with no \"maybe\"."),
    "request": ("What the user does: 'explicit_request' = clearly tells you to change (or, for "
                "the Nutrition Plan, to show) their saved plan, including a polite request (\"can you change my "
                "plan?\", \"could you add squats?\"); 'question_or_advice' = asks how to do "
                "it, whether it should be done, why, or what you think, or wants advice, ideas "
                "or technique; "
                "'declined_or_cancelled' = says not to, or withdraws a change; 'pain_or_injury' "
                "= describes pain, injury or discomfort; 'unclear' = a fragment or a message "
                "that does not say what they want. "
                "Pain first: if the message mentions pain, an injury, swelling, stiffness, a "
                "strain or discomfort anywhere, as the reason for an edit or next to it, the "
                "value is 'pain_or_injury', even when it also gives a clear instruction. Another "
                "reason (missing equipment, time, preference) is not pain."),
}


def tool_def(capabilities):
    properties = {"capability": {"type": "string", "enum": list(capabilities)}}
    for name, values in SLOTS.items():
        properties[name] = {"type": "string", "enum": list(values),
                            "description": _SLOT_DESCRIPTIONS[name]}
    return {
        "name": REQUEST_CAPABILITY_TOOL,
        "description": (
            "Call ONLY when the user, in this message, explicitly asks for an operation "
            "on THEIR OWN saved plan, to be done now, that needs a capability listed here: "
            "changing their saved training plan or its upcoming workouts ("
            + coach_capabilities.TRAINING_PLAN_WRITE + "), or seeing or changing their saved "
            "Nutrition Plan (" + coach_capabilities.NUTRITION_PLAN_ACCESS + "). The "
            "capability is currently not permitted. This grants nothing, reads nothing and "
            "changes nothing; the app shows the user a permission they may review, allow or "
            "decline. Fill every slot truthfully about the user's message; a permission is "
            "offered only for own + saved_plan + now + explicit_request. Do NOT call it for: "
            "advice, a general training or nutrition question, a comparison or a "
            "hypothetical (\"what do you think\", \"should I\", \"how can I\"); a sample, "
            "example or draft plan, meal or recipe ideas; exercise technique or where "
            "something is in the app; pain, injury or discomfort (address safety first), "
            "even next to a clear edit; "
            "logging or correcting a workout done today or earlier, progress or results; "
            "a subscription, payment, price or app \"plan\", or another app; someone "
            "else's plan; a change the user declines, withdraws or puts off to later; or a "
            "message where it is unclear whether they want their saved plan changed now. "
            "Mentioning training, nutrition, a plan or an exercise is not by itself a "
            "request. Decide the slots in this order; once one is not the offer value, no "
            "permission can be offered: request (pain first), whose_plan (whose plan would "
            "change), target (same-day log, app or billing \"plan\"), when (time words that "
            "say when, not which workout). Call it at most once per turn. After "
            "review_offered, say briefly that no change was made and the user can review the permission in the app, then "
            "still answer helpfully. After not_requested or unavailable, do not mention a "
            "permission; just answer normally."),
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": ["capability", *SLOTS],
            "additionalProperties": False,
        },
    }


def published_tool_defs(user_id):
    """The request tool, only with something actionable (else nothing)."""
    capabilities = offerable(user_id)
    return (tool_def(capabilities),) if capabilities else ()


def _slots(arguments):
    """The four slot values of a well-formed call, else ``None`` (malformed)."""
    if not (isinstance(arguments, dict) and set(arguments) == ARGUMENT_NAMES):
        return None
    slots = {name: arguments[name] for name in SLOTS}
    if not all(type(value) is str and value in SLOTS[name] for name, value in slots.items()):
        return None
    return slots


def _not_requested_outcome(slots):
    """Bounded log outcome: slot NAMES only (closed vocabulary), never values."""
    return OUTCOME_NOT_REQUESTED + " slots=" + ",".join(
        name for name in SLOTS if slots[name] != OFFER_SLOTS[name])


def _result(outcome):
    return {"status": "ok" if outcome == OUTCOME_OFFERED else "unsupported",
            "outcome": outcome}


def execute(user_id, arguments):
    """Record a request for the turn; never grants, reads or writes anything."""
    outcome = OUTCOME_UNAVAILABLE
    try:
        slots = _slots(arguments)
        capability = arguments.get("capability") if slots is not None else None
        if slots is not None and slots != OFFER_SLOTS and capability in CAPABILITIES:
            outcome = OUTCOME_NOT_REQUESTED
        elif (capability in CAPABILITIES and _user_asked()
                and capability in offerable(user_id) and _open(user_id, capability)):
            outcome = OUTCOME_OFFERED
            try:
                if getattr(g, _REQUEST_ATTR, None) is None:
                    setattr(g, _REQUEST_ATTR, (user_id, capability))
            except RuntimeError:
                outcome = OUTCOME_UNAVAILABLE
    finally:
        executor._settle_transaction()
    executor._log(REQUEST_CAPABILITY_TOOL, _not_requested_outcome(slots)
                  if outcome == OUTCOME_NOT_REQUESTED else outcome)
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
