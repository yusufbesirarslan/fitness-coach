"""Sprint 12 PR1 - characterization tests for the Daily Coach discovery.

These are DISCOVERY tests. They do not assert what AxisAI should become; they
pin down what it *is* today, so the architecture report's claims are executable
rather than prose, and so a later PR that changes one of these facts has to say
so out loud.

Every assertion below corresponds to a numbered finding in
``docs/superpowers/specs/2026-08-23-sprint12-pr1-daily-coach-convergence-discovery.md``.
Nothing here is a snapshot of copy, layout or payload shape - each test proves a
structural fact about ownership, composition order, or reachability.
"""
import ast
import json
import os
from datetime import date
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent


def _source(relative):
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


# -- F1: the mobile API has no Daily-Coach domain ---------------------------
# The whole convergence question turns on this. At discovery time `/api/v1`
# published auth, nutrition and Pump Check - and nothing about training,
# workout state, progress, check-ins or the Coach. A mobile Today surface
# therefore could not be assembled from existing mobile endpoints at all: it
# was not a composition problem, it was a missing-contract problem.
#
# Sprint 12 PR3 closed the Today gap by publishing `GET /api/v1/today`, which
# *projects* the canonical workout-state authority rather than adding a second
# one. Mobile Training PR2 later added three bounded, read-only projections of
# canonical Training authority. The tests below now pin that post-PR2 truth:
# one canonical Today aggregate, the three approved Training reads, and no
# other Daily-Coach domain. LP-04 adds the one approved Progress read: the
# canonical `progress_summary` read model the web Progress page already serves.
# LP-09 adds the two approved Coach paths: a Bearer transport over the web
# Coach pipeline (same memory, grounding, quota and provider), not a second
# Coach.

@pytest.fixture(scope="module")
def mobile_enabled_app():
    """An app with the `/api/v1` blueprint registered.

    Built once: `create_app()` is expensive, and every test in this group only
    reads the URL map.
    """
    previous = {
        key: os.environ.get(key)
        for key in (
            "MOBILE_AUTH_ENABLED",
            "MOBILE_AUTH_DERIVATION_KEYRING",
            "MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION",
        )
    }
    os.environ["MOBILE_AUTH_ENABLED"] = "1"
    os.environ["MOBILE_AUTH_DERIVATION_KEYRING"] = json.dumps(
        {"1": "a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s"})
    os.environ["MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"] = "1"
    try:
        from app import create_app

        flask_app = create_app()
        flask_app.config["TESTING"] = True
        yield flask_app
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _mobile_paths(flask_app):
    return {
        rule.rule for rule in flask_app.url_map.iter_rules()
        if rule.endpoint.startswith("mobile_api.")
    }


_TRAINING_EDITOR_PATHS = {
    "/api/v1/training/private-exercises",
    "/api/v1/training/editor",
    "/api/v1/training/editor/<any(add,remove,replace,prescription,move,undo):operation>",
    "/api/v1/training/exercise-catalog",
    "/api/v1/training/exercise-families",
}


def test_mobile_api_publishes_only_approved_domain_contracts(
        mobile_enabled_app):
    """F1 - the entire mobile contract, enumerated.

    Kept as an exact set on purpose: the point of the finding is the *absence*
    of whole domains, and a subset assertion would not notice one arriving.

    `/api/v1/today` joined the set in Sprint 12 PR3; LP-01 adds the three
    pre-auth registration/verification routes, LP-02 the two pre-auth
    password-recovery routes, LP-03 the native onboarding profile write,
    LP-04 the canonical Progress summary read, LP-09 the native Coach
    message write + history read, and LP-11 the native account deletion
    (`DELETE /api/v1/account`). LP14 PR-D adds the dedicated account language
    write (`PUT /api/v1/account/language`). Mobile Training PR2 adds
    exactly three canonical read projections, PR4A one native plan write, and
    PR5 the six native workout-session contracts. The referenced-session read
    adds one owner-scoped canonical projection. Any further path means
    a domain arrived on mobile and its architecture has to be reviewed, which
    is what this exact-set assertion is for.

    The PR5 routes are registered unconditionally and answer 404 while
    `FITX_WORKOUT_SESSIONS_ENABLED` is off, so they are part of the published
    URL map either way and belong in this enumeration.
    """
    assert _mobile_paths(mobile_enabled_app) == {
        "/api/v1/health-consent",
        "/api/v1/subscription/purchase-context",
        "/api/v1/subscription/verify",
        "/api/v1/subscription/entitlement",
        "/api/v1/subscription/apple-notifications",
        "/api/v1/ai/allowances",
        # D1 Phase 2: owner-scoped, read-only, dark ledger action receipt.
        "/api/v1/ai/actions/<feature>",
        "/api/v1/auth/login",
        "/api/v1/auth/refresh",
        "/api/v1/auth/logout",
        # PRIV-LAUNCH: contact-free declaration only, no credentials. Shared
        # eligibility authority; existing-account review is authenticated.
        "/api/v1/auth/eligibility",
        "/api/v1/account/eligibility",
        # LP-01 native registration/verification (pre-auth, no session).
        "/api/v1/auth/register",
        "/api/v1/auth/verify",
        "/api/v1/auth/verify/resend",
        # LP-02 native password recovery (pre-auth, no session).
        "/api/v1/auth/password/forgot",
        "/api/v1/auth/password/reset",
        # D1 authenticated consent status and versioned mutation contract.
        "/api/v1/ai-consent",
        "/api/v1/account/me",
        "/api/v1/account/language",
        # Support MVP in-app Help & feedback (default OFF; 404 before auth).
        "/api/v1/support/messages",
        # LP-03 native onboarding profile write + its LP-12 prefill read
        # (owner = bearer principal).
        "/api/v1/account/profile",
        # PD1 (#547) canonical calorie target read + goal-pace edit.
        "/api/v1/account/calorie-target",
        "/api/v1/account/goal-pace",
        # Product analytics v2 (default OFF; independent optional consent).
        "/api/v1/analytics/consent",
        "/api/v1/analytics/events",
        # Model L owner Settings (closed: 404 before auth while Model L is closed).
        "/api/v1/settings/product-analytics",
        "/api/v1/settings/product-analytics/objection",
        "/api/v1/settings/product-analytics/notice-displayed",
        # LP-09 native Coach (owner = bearer principal; web Coach pipeline).
        "/api/v1/coach/messages",
        "/api/v1/coach/history",
        # Adaptive Coach B2: deterministic Confirm/Cancel of the one pending
        # plan change the owner's own Coach turn staged (no model/allowance).
        "/api/v1/coach/plan-confirmation",
        # Coach conversations Phase 1 (default OFF; 404 before auth).
        "/api/v1/coach/conversations",
        "/api/v1/coach/conversations/<conversation_id>/open",
        "/api/v1/coach/conversations/<conversation_id>",
        # LP-11 native account deletion (owner = bearer principal).
        "/api/v1/account",
        "/api/v1/nutrition/diary/today",
        "/api/v1/nutrition/foods/search",
        "/api/v1/nutrition/foods/fatsecret/<food_id>/servings",
        "/api/v1/nutrition/foods/barcode",
        "/api/v1/nutrition/logs",
        "/api/v1/nutrition/logs/<entry_token>",
        # NUTR-PR7 native Nutrition closure: transports over the existing
        # day view, NutritionPlan, WaterLog, MealLog and Supplement authorities.
        "/api/v1/nutrition/day-view",
        "/api/v1/nutrition/plan",
        "/api/v1/nutrition/plan/generate",
        "/api/v1/nutrition/plan/meals/<planned_meal_id>/log",
        "/api/v1/nutrition/hydration",
        "/api/v1/nutrition/history",
        "/api/v1/nutrition/supplements",
        "/api/v1/nutrition/supplements/<supplement_token>",
        # LP15-C native menu analysis: a transport over the web menu
        # authorities (menu_analysis), read-only, no Daily-Coach aggregate.
        "/api/v1/nutrition/menu/analyze",
        # V1.2 Nutrition contract discovery: no aggregate, no account state.
        "/api/v1/nutrition/capabilities",
        # LP15-D explicit signed confirmation through canonical native LogFood.
        "/api/v1/nutrition/menu/log",
        "/api/v1/pump-checks",
        "/api/v1/pump-checks/<pump_check_token>",
        "/api/v1/pump-check-comparisons",
        "/api/v1/pump-check-comparisons/<comparison_id>",
        # LP-04 canonical Progress summary read (owner = bearer principal).
        "/api/v1/progress/summary",
        # LP16-B native weekly check-in over the LP16-A canonical service.
        "/api/v1/progress/check-ins",
        "/api/v1/progress/check-ins/<int:check_in_id>/evaluation",
        # #642 server-owned weight chart ranges (read-only, Bearer owner).
        "/api/v1/progress/weight-history",
        "/api/v1/today",
        # LP17-B1 transport of the LP17 read model (training = build_today).
        "/api/v1/today/guidance",
        "/api/v1/training/preferences",
        # TI-01B owner × catalog notes; no Daily-Coach/diagnostic semantics.
        "/api/v1/training/exercises/<exercise_id>/note",
        "/api/v1/training/plans",
        "/api/v1/training/plans/current",
        # Founder-ordered native editor over the canonical plan writer.
        *_TRAINING_EDITOR_PATHS,
        # LP21 deterministic non-AI first plan through the same create authority.
        "/api/v1/training/plans/general",
        # PD2 training start: preview/accept/discard over the same create
        # authority, and the Skip decision. No Daily-Coach aggregate.
        "/api/v1/training/plans/general/preview",
        "/api/v1/training/plans/preview/accept",
        "/api/v1/training/plans/preview/discard",
        "/api/v1/training/start",
        # LP18-B1 immutable proposal and explicit B0 confirmation.
        "/api/v1/training/plans/replacement-proposals",
        "/api/v1/training/plans/replacement/confirm",
        "/api/v1/training/workouts/<workout_reference>",
        # G4 (#530): one explicit outcome for today's cardio session.
        "/api/v1/training/sessions/<session_reference>/complete",
        "/api/v1/training/sessions/<session_reference>/skip",
        "/api/v1/training/workout-execution-capabilities",
        "/api/v1/training/exercise-history-capabilities",
        "/api/v1/training/exercises/<exercise_id>/performance-history",
        "/api/v1/training/workout-sessions",
        "/api/v1/training/workout-sessions/current",
        "/api/v1/training/workout-sessions/finish",
        "/api/v1/training/workout-sessions/<session_reference>",
        "/api/v1/training/workout-sessions/<session_reference>/training-insight",
        "/api/v1/training/workout-sessions/<session_reference>/resume",
        "/api/v1/training/workout-sessions/<session_reference>/checkpoint",
        "/api/v1/training/workout-sessions/<session_reference>/abandon",
        "/api/v1/training/workout-sessions/<session_reference>/complete",
    }


# The only `/api/v1` paths allowed to carry "today". All are canonical reads:
# the nutrition diary owns the food ledger, `/api/v1/today` projects the
# workout-state authority. None computes a Today of its own. LP17-B1 admits,
# by review and exact path, the transport of the LP17 Today Guidance read
# model: its training section IS `mobile_today.build_today`, its other
# sections are the existing day view and check-in history readers, and it has
# no cross-domain ranking (`action_priority.state=not_established`).
_APPROVED_TODAY_PATHS = {
    "/api/v1/nutrition/diary/today",
    "/api/v1/today",
    "/api/v1/today/guidance",
}

# The only `/api/v1` path allowed to carry "progress". LP-04 (spec J1) exposes
# the canonical `progress_summary` read model the web Progress page already
# renders - one builder, one hand-written projection - so it is a transport of
# an existing authority, not a new Progress domain on mobile. Admitted here by
# review, not by widening the guard: a second Progress read would still fail.
_APPROVED_PROGRESS_PATHS = {
    "/api/v1/progress/summary",
    # LP16-B: the native weekly check-in write + bounded history. A transport
    # of the LP16-A `weekly_checkin` authority (writes) and the Progress
    # History qualifying read / weight-delta rule (reads) - not a second
    # Progress domain. Admitted by exact path, by review.
    "/api/v1/progress/check-ins",
    "/api/v1/progress/check-ins/<int:check_in_id>/evaluation",
    # #642: the weight chart's closed ranges over the same canonical daily
    # weigh-in rule as the summary's weight_series - a read of an existing
    # authority, not a second Progress domain. Admitted by exact path, by review.
    "/api/v1/progress/weight-history",
}

# The only `/api/v1` paths allowed to carry "coach". LP-09 is a transport over
# the web Coach's own authority (`ai_pipeline.generate_answer`, the persisted
# CoachConversation memory, the shared "chat" allowance) - not a Daily-Coach
# aggregate and not a second Coach. Admitted here by review, not by widening
# the guard: any other coach path (a `/api/v1/coach/today`, a reset, a stream)
# still fails.
_APPROVED_COACH_PATHS = {
    "/api/v1/coach/messages",
    "/api/v1/coach/history",
    # Adaptive Coach B2: the native Confirm/Cancel button. It resolves ONE
    # named proposal through the same coach_plan_tools confirm/cancel code a
    # typed "yes" runs, under the proposing D1 authority; it composes no
    # Daily-Coach aggregate and has no plan authority of its own.
    "/api/v1/coach/plan-confirmation",
    # Coach conversations Phase 1 (#547 c7303802308): list/new/open/delete of
    # the owner's OWN persisted conversations (same CoachConversation memory),
    # zero model calls, default-OFF flag; not a Daily-Coach aggregate.
    "/api/v1/coach/conversations",
    "/api/v1/coach/conversations/<conversation_id>/open",
    "/api/v1/coach/conversations/<conversation_id>",
}

# NUTR-PR7: the native Nutrition Plan transport. It projects the saved
# NutritionPlan (not a Training plan) and is admitted by exact path only.
_APPROVED_NUTRITION_PLAN_PATHS = {
    "/api/v1/nutrition/plan",
    "/api/v1/nutrition/plan/generate",
    "/api/v1/nutrition/plan/meals/<planned_meal_id>/log",
}

_APPROVED_TRAINING_PATHS = {
    *_TRAINING_EDITOR_PATHS,
    "/api/v1/training/preferences",
    # TI-01B owner × catalog notes; no Daily-Coach/diagnostic semantics.
    "/api/v1/training/exercises/<exercise_id>/note",
    # Mobile Training PR4A publishes exactly ONE native write: the idempotent
    # generate-and-persist command for a user's FIRST plan. It creates only
    # through canonical Training authority, never replaces an existing plan,
    # and serves no Daily-Coach aggregate — so it is admitted here by review,
    # not by widening the guard.
    "/api/v1/training/plans",
    "/api/v1/training/plans/current",
    # LP21: the non-AI general FIRST plan. Same create authority as PR4A
    # (``store`` ledger, owner lock, never replaces), deterministic template,
    # no Daily-Coach aggregate. Admitted here by review, not by widening.
    "/api/v1/training/plans/general",
    # PD2: preview (pure for General; staged-only for AI), Accept through the
    # SAME create writers, Discard, and the Skip decision. Never replaces a
    # plan, no Daily-Coach aggregate. Admitted here by review.
    "/api/v1/training/plans/general/preview",
    "/api/v1/training/plans/preview/accept",
    "/api/v1/training/plans/preview/discard",
    "/api/v1/training/start",
    # LP18-B1 immutable proposal and explicit B0 confirmation.
    "/api/v1/training/plans/replacement-proposals",
    "/api/v1/training/plans/replacement/confirm",
    "/api/v1/training/workouts/<workout_reference>",
    # G4 (#530): an independent cardio session's explicit outcome. It never
    # writes the day completion claim, XP, streaks or Pump Check.
    "/api/v1/training/sessions/<session_reference>/complete",
    "/api/v1/training/sessions/<session_reference>/skip",
    # Mobile Training PR5 publishes the six native workout-session write
    # contracts. They are execution writes against the ALREADY canonical
    # session and completion authorities -- start/current/resume/checkpoint/
    # abandon/complete -- and none of them composes a Daily-Coach aggregate,
    # mints a workout, or computes a Today of its own. Completion delegates to
    # the one canonical completion transaction the browser route also uses.
    # The referenced-session GET adds only owner-scoped canonical state, with
    # no Daily-Coach aggregate or new completion authority. Admitted here by
    # review, not by widening the guard.
    # TI-00 capability negotiation reports support; no aggregate or write authority.
    "/api/v1/training/workout-execution-capabilities",
    "/api/v1/training/exercise-history-capabilities",
    "/api/v1/training/exercises/<exercise_id>/performance-history",
    "/api/v1/training/workout-sessions",
    "/api/v1/training/workout-sessions/current",
    # PD3 selects today's workout and delegates to canonical no-photo completion.
    "/api/v1/training/workout-sessions/finish",
    "/api/v1/training/workout-sessions/<session_reference>",
    "/api/v1/training/workout-sessions/<session_reference>/resume",
    "/api/v1/training/workout-sessions/<session_reference>/checkpoint",
    "/api/v1/training/workout-sessions/<session_reference>/abandon",
    "/api/v1/training/workout-sessions/<session_reference>/complete",
    # TI-03 per-session Training Insight: a read projection over one owned
    # completed session; no Daily-Coach aggregate, no write, no plan authority.
    "/api/v1/training/workout-sessions/<session_reference>/training-insight",
}


@pytest.mark.parametrize(
    "domain",
    ["training", "workout", "plan", "progress", "coach", "checkin", "today"],
)
def test_no_unapproved_mobile_endpoint_serves_a_daily_coach_domain(
        mobile_enabled_app, domain):
    """F1 - no unapproved mobile route mentions a Today signal domain.

    Training PR2 deliberately publishes current-plan and workout reads. They
    remain projections of canonical Training authority and are enumerated
    above; this guard still rejects any additional Training or Today surface.

    `today` is still checked, and is now the sharper of the two Today guards.
    Since Sprint 12 PR3 there are exactly two approved Today paths - the
    domain-scoped nutrition diary and the canonical aggregate - so what this
    case proves is no longer "no aggregate exists" but "no *second* one does".
    A `/api/v1/coach/today` or `/api/v1/training/today` arriving later would
    fail here, which is precisely the outcome PR3's one-authority rule forbids.
    """
    offenders = {
        path for path in _mobile_paths(mobile_enabled_app)
        if (domain in path
            and path not in _APPROVED_TODAY_PATHS
            and path not in _APPROVED_PROGRESS_PATHS
            and path not in _APPROVED_COACH_PATHS
            and path not in _APPROVED_TRAINING_PATHS
            and path not in _APPROVED_NUTRITION_PLAN_PATHS)
    }
    assert offenders == set(), (
        "an unapproved mobile endpoint now serves '%s'; review the mobile "
        "authority contract: %s"
        % (domain, sorted(offenders)))


# -- F2: Today already has a canonical composition on web -------------------
# `app/services/today_facts.py` composes two existing authorities and owns no
# rules of its own. It must keep delegating rather than growing a third query,
# and the presenter above it must stay pure.

def test_today_facts_delegates_completion_and_owns_no_query_of_its_own():
    """F2 - the Today read layer composes; it does not re-derive."""
    source = _source("app/services/today_facts.py")
    assert "from app.services.workout_state import resolve_workout_state" in source
    # The day-bounded completion query lives in app/services/workout_state.
    # A PumpCheck query here would be that query's second home. The docstring
    # mentions the model by name, so look for the query, not the noun.
    assert "PumpCheck.query" not in source


def test_today_presenter_is_pure():
    """F2 - no I/O, no ORM, no clock in the presentation layer.

    Enforced by parsing imports rather than substring matching, so a name that
    merely appears inside a docstring cannot fail the test.
    """
    tree = ast.parse(_source("app/today_presenter.py"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    forbidden = {"flask", "app.extensions", "app.models", "app.timeutil",
                 "datetime", "app.services.workout_state"}
    assert imported & forbidden == set(), (
        "the Today presenter gained an impure dependency: %s"
        % sorted(imported & forbidden))

    # UX-2 PR4 made the presenter re-export the canonical state vocabulary. The
    # ONLY workout_state module it may reach is `models`, which is a pure data
    # holder (no ORM, no Flask, no clock); the package root pulls in the query
    # layer, and importing any other submodule would put I/O behind this import.
    workout_state = {name for name in imported
                     if name.startswith("app.services.workout_state")}
    assert workout_state <= {"app.services.workout_state.models"}, sorted(
        workout_state)


# -- F3: the three Today state vocabularies -- RESOLVED in UX-2 PR4 ---------
# At discovery the web presenter, the canonical workout-state resolver and the
# mobile draft each named "today" differently: `no_plan` was the single shared
# token, and the web presenter could not express `rest_day` at all -- which is
# why with the flag on it rendered "View plan" as the dominant CTA on a rest day.
#
# UX-2 PR4 converged Home on the canonical vocabulary by RE-EXPORTING it, so the
# finding is now inverted: this test proves the web ids ARE the canonical ids,
# and it fails the moment a fourth dialect is reintroduced.

def test_web_today_states_are_the_canonical_workout_state_vocabulary():
    """F3 (resolved) - the web Today state ids ARE the canonical ones."""
    from app import today_presenter
    from app.services.workout_state import models as ws

    canonical_states = {
        ws.PRIMARY_REST_DAY,
        ws.PRIMARY_SCHEDULED_NOT_STARTED,
        ws.PRIMARY_EXECUTION_RECORDED,
        ws.PRIMARY_COMPLETED,
        ws.PRIMARY_UNSCHEDULED_EXECUTION,
        ws.PRIMARY_UNSCHEDULED_COMPLETED,
        ws.PRIMARY_NO_PLAN,
        ws.PRIMARY_NEEDS_ATTENTION,
        ws.PRIMARY_IN_PROGRESS,
    }
    web_states = set(today_presenter.TODAY_STATES)

    # Every canonical state is renderable -- rest_day included, so a rest day can
    # no longer be handed a workout CTA.
    assert canonical_states <= web_states
    assert ws.PRIMARY_REST_DAY in web_states
    # The one extra id is `error`, which is deliberately NOT a product state: it
    # says the read failed, not something about the user.
    assert web_states - canonical_states == {today_presenter.STATE_ERROR}
    # The retired PR2 dialect is gone for good.
    for retired in ("STATE_PLAN_READY", "STATE_WORKOUT_DONE"):
        assert not hasattr(today_presenter, retired), retired


# -- F4: today's plan projection carries no canonical exercise identity -----
# Sprint 11 PR4 made exercise identity server-owned, but the authority reaches
# the plan document only. The wire projection for *today's* workout - the one a
# Today surface would render - still publishes a name.

def test_today_plan_projection_publishes_names_not_canonical_ids():
    """F4 - `serialize_today_plan` drops `exercise_id` even when present."""
    from app.services.training_generation.plan_schema import EXERCISE_ID_KEY
    from app.services.workout_state.serialization import serialize_today_plan

    monday = date(2026, 8, 24)  # a Monday -> "Pazartesi"
    weekdays = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma",
                "Cumartesi", "Pazar")
    plan_data = {"program": [
        {
            "gun": gun,
            "tip": "antrenman" if gun == "Pazartesi" else "dinlenme",
            "odak": "full body",
            "sure_dk": 45,
            "tahmini_kalori": 300,
            "egzersizler": ([{
                "isim": "Bench Press",
                "set": 3,
                "tekrar": "8",
                "dinlenme": "90s",
                "not": "",
                EXERCISE_ID_KEY: "ex_barbell_bench_press",
            }] if gun == "Pazartesi" else []),
        }
        for gun in weekdays
    ]}

    projected = serialize_today_plan(plan_data, monday)

    assert projected is not None
    exercise = projected["egzersizler"][0]
    assert exercise["isim"] == "Bench Press"
    assert EXERCISE_ID_KEY not in exercise, (
        "today's workout now publishes canonical exercise identity; the "
        "discovery report's F4 finding is resolved and must be updated")


# -- F5: no read path exposes a pending plan confirmation -------------------
# A pending Adaptive Coaching proposal is only observable from inside an AI
# Coach turn. No HTTP route, and no non-Coach service, can answer "is a plan
# change waiting for me?" - so Today cannot surface one today.

def test_pending_plan_confirmation_is_reachable_only_from_the_coach_turn():
    """F5 - every `get_pending` consumer lives inside the AI Coach turn.

    Integration note: this branch was written against `7707d75`, where
    `get_pending` had exactly one consumer. Integrating the latest main added a
    second, `app/services/coach_confirmation.py` (#237, `849eb0f`), which
    resolves a pending confirmation before the provider loop runs.

    That changes the count, not the boundary. Both consumers are Coach-turn
    machinery, so F5's finding is unchanged: a pending proposal is still
    observable only from inside an AI Coach conversation, and Today still has
    no way to surface one. The invariant is asserted first, because it is the
    fact the report depends on; the exact set is asserted second, so that a
    third consumer has to be read before it is accepted.

    Adaptive Coach Foundation V1 B1 read and accepted a third:
    `coach_plan_tools/turn_effects.py` reports, at the END of the owner's own
    Coach turn, whether that turn left a change waiting (native
    `plan_effects`). Still Coach-turn machinery behind the same flag; Today
    and every non-Coach service still cannot observe a proposal.
    """
    consumers = set()
    for path in (REPO_ROOT / "app").rglob("*.py"):
        relative = path.relative_to(REPO_ROOT).as_posix()
        if relative.startswith("app/services/plan_confirmation/"):
            continue
        if "get_pending" in path.read_text(encoding="utf-8"):
            consumers.add(relative)

    outside = sorted(c for c in consumers
                     if not c.startswith("app/services/coach"))
    assert outside == [], (
        "a pending proposal became readable outside the Coach turn: %s"
        % outside)

    assert consumers == {
        "app/services/coach_confirmation.py",
        "app/services/coach_plan_tools/executor.py",
        "app/services/coach_plan_tools/turn_effects.py",
    }, ("pending-proposal readers changed: %s" % sorted(consumers))


def test_no_blueprint_reads_the_plan_mutation_journal():
    """The editor may submit commands and receive receipts through the service."""
    offenders = set()
    for path in (REPO_ROOT / "app" / "blueprints").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        direct_journal_access = any(
            name in source for name in ("plan_mutation.journal", "PlanMutationRecord")
        )
        if direct_journal_access or (
            "plan_mutation" in source and path.name != "mobile_training_editor.py"
        ):
            offenders.add(path.relative_to(REPO_ROOT).as_posix())
    assert offenders == set(), (
        "a blueprint now reads plan mutation history: %s" % sorted(offenders))


# -- F6: P2-16 CLOSED - injury annotation runs after canonical resolution ---
# Sprint 12 PR2B moved the overlay past catalog resolution. Matching still
# uses the (now canonical) display name, but only after `exercise_id` is
# present, so a raw provider spelling cannot be warning authority.

def test_injury_annotation_follows_canonical_exercise_resolution():
    """P2-16 closed - proven by call order in the generation service."""
    tree = ast.parse(_source("app/services/training_generation/service.py"))

    # Mobile Training PR4A extracted the generation pipeline out of the legacy
    # browser wrapper into `generate_training_plan_candidate`, which BOTH the
    # web payload path and the native command now run. The ordering invariant
    # is unchanged; it is asserted where the pipeline actually lives, so the
    # guard cannot pass by inspecting a wrapper that no longer generates.
    target = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "generate_training_plan_candidate"
    )
    lines = {
        "_parse_and_validate": [],
        "canonicalize_generated_exercises": [],
        "annotate_injuries": [],
    }
    for node in ast.walk(target):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in lines):
            lines[node.func.id].append(node.lineno)

    assert lines["_parse_and_validate"], "validation call site disappeared"
    assert lines["canonicalize_generated_exercises"], "canonicalization call site disappeared"
    assert lines["annotate_injuries"], "injury annotation left the generation pipeline"
    assert (max(lines["_parse_and_validate"])
            < min(lines["canonicalize_generated_exercises"]))
    assert (max(lines["canonicalize_generated_exercises"])
            < min(lines["annotate_injuries"]))

    validate_source = _source(
        "app/services/training_generation/response_validator.py")
    assert "warnings = annotate_injuries(structured, injuries)" not in validate_source
    assert "injury annotation requires canonical exercise identity" in validate_source
    assert 'find_contraindicated(ex["isim"], injuries)' in validate_source


def test_injury_warning_text_persists_into_the_stored_plan():
    """P2-16 severity - the inconsistent annotation is durable, not transient."""
    from app.services.training_generation.plan_schema import EXERCISE_KEYS

    # `annotate_injuries` writes the warning into `ex["not"]`, and `not` is a
    # persisted plan-schema key, so the annotation survives into
    # TrainingPlan.plan_data and into today's projection.
    assert "not" in EXERCISE_KEYS
    assert 'ex["not"] = f"{warn}. {note}"' in _source(
        "app/services/training_generation/response_validator.py")


# -- F7: "today" is a server-owned Istanbul day, everywhere ------------------
# Every Today-relevant module derives the day from app/timeutil. No client
# input and no server-local date reaches the boundary.

@pytest.mark.parametrize("module", [
    "app/services/today_facts.py",
    "app/services/workout_state/queries.py",
    "app/services/mobile_nutrition/__init__.py",
    "app/services/workout_state/__init__.py",
])
def test_today_signals_take_their_day_from_the_istanbul_authority(module):
    """F7 - no `date.today()` / `datetime.now()` in a Today-signal module."""
    source = _source(module)
    assert "date.today()" not in source
    assert "datetime.now()" not in source
    if module in _DAY_FROM_CALLER:
        # Native Progress PR2: this adapter no longer touches a clock at all -
        # it receives `today` as an explicit parameter from a caller that
        # resolves it from the one clock authority (asserted here, not assumed).
        assert "from app.timeutil import" not in source
        assert "utcnow" not in source and "app_today" not in source
        assert "from app.timeutil import app_today" in _source(
            _DAY_FROM_CALLER[module])
        return
    # Since UX-2 PR4 every module here -- today_facts included -- resolves the
    # day from the one clock authority rather than inheriting it implicitly.
    assert "from app.timeutil import" in source


# Modules that take the Istanbul day as a parameter -> the module that resolves it.
_DAY_FROM_CALLER = {
    "app/services/workout_state/queries.py": "app/services/workout_state/__init__.py",
}


def test_mobile_nutrition_publishes_the_zone_that_resolved_the_day():
    """F7 - the mobile contract states its day boundary rather than implying it."""
    from app.services.mobile_nutrition.serialization import diary_day_payload

    payload = diary_day_payload(
        date(2026, 8, 23), [], None,
        lambda entry_id: "id", lambda entry: "rev")
    assert payload["day"] == {
        "date": "2026-08-23", "timezone": "Europe/Istanbul"}


# -- F8: completion is a Pump Check, and it is expensive ---------------------
# "Mark today's workout done" is not a cheap toggle: the only completion write
# runs a Bedrock vision call behind the AI concurrency gate. Any Today CTA that
# implies one-tap completion would be misrepresenting the system.

def test_workout_completion_is_gated_behind_the_ai_concurrency_gate():
    """F8 - /workout/complete is an AI-bound write, not a state toggle."""
    source = _source("app/blueprints/training.py")
    marker = '@bp.route("/workout/complete", methods=["POST"])'
    assert marker in source
    decorators = source[source.index(marker):source.index(
        "def complete_workout()")]
    assert "@ai_concurrency_gate" in decorators
    assert "BEDROCK_RATELIMIT" in decorators


# -- F9: no canonical recovery / readiness state exists ---------------------
# The brief warns against assuming one. Nothing in the application publishes a
# recovery or readiness classification; the closest signals are a nudge
# heuristic over the last check-in and the planner's weekly `deload` focus.

def test_no_module_publishes_a_recovery_or_readiness_score():
    """F9 - the concept does not exist as a canonical field anywhere."""
    offenders = set()
    for path in (REPO_ROOT / "app").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for token in ("readiness_score", "recovery_score", "readiness_state"):
            if token in source:
                offenders.add(path.relative_to(REPO_ROOT).as_posix())
    assert offenders == set(), (
        "a readiness/recovery score appeared: %s" % sorted(offenders))


def test_check_in_has_no_due_read_model():
    """F9 - "is a check-in due?" is not answerable from any published surface.

    `/checkin` writes, `/checkin-history` lists. Neither computes a cadence, a
    due date, or a "due" flag - the only elapsed-days arithmetic happens inside
    the POST, as context for the AI feedback string.
    """
    source = _source("app/blueprints/tracking.py")
    for token in ("checkin_due", "check_in_due", "next_checkin", "is_due"):
        assert token not in source


# ===========================================================================
# Finalized architecture decisions (Sprint 12 PR1 closure)
# ===========================================================================
# The nine test functions below (14 collected cases) were added when owner
# decisions C1/C2/C3 were made.
# They are still characterization tests - they pin facts, not aspirations - but
# the facts they pin are the ones the finalized architecture leans on. Nothing
# here tests behaviour that does not exist yet; a guard for unwritten code would
# be a failing future-implementation test, which this PR does not ship.

REPORT = REPO_ROOT / (
    "docs/superpowers/specs/"
    "2026-08-23-sprint12-pr1-daily-coach-convergence-discovery.md")


def _report():
    return REPORT.read_text(encoding="utf-8")


def _flag(key):
    from app.feature_flags import ROLLOUT_FLAGS

    return next(flag for flag in ROLLOUT_FLAGS if flag.key == key)


# -- C1: mobile API registration stays feature-gated ------------------------
# The decision unblocks a *rollout*; it does not enable anything. Two facts
# have to stay true for that distinction to survive: the flag's default is OFF,
# and blueprint registration is still gated on it. If either changes, PR1's
# architecture claims - and §7's careful "the repository cannot prove the host
# value" wording - need re-reading, not silent inheritance.

def test_mobile_api_registration_remains_feature_gated():
    """C1 - `/api/v1` still exists only when MOBILE_AUTH_ENABLED is on."""
    assert _flag("MOBILE_AUTH_ENABLED").default is False, (
        "MOBILE_AUTH_ENABLED's repository default changed; PR1 decided the "
        "flag becomes eligible for staged rollout, NOT that it defaults on")

    source = _source("app/__init__.py")
    gate = 'if app.config["MOBILE_AUTH_ENABLED"]:'
    assert gate in source
    # The import and the registration must both live inside the gate, or the
    # blueprint would be reachable with the flag off.
    guarded = source[source.index(gate):source.index(gate) + 400]
    assert "from app.blueprints.mobile_api import bp as mobile_api_bp" in guarded
    assert "blueprints.append(mobile_api_bp)" in guarded


def test_mobile_auth_registry_lifecycle_is_still_the_stale_blocked_record():
    """C1 - pins the drift so the rollout PR has to correct it out loud.

    Hardening PR4 (`34f8dc7`, #200) merged and added the shared blocking-
    concurrency slot this prerequisite named - `app/services/mobile_auth.py`
    imports `blocking_concurrency_slot` from `app.services.ai_gate`. The
    registry still records the flag as blocked on that prerequisite.

    PR1 deliberately does NOT edit the registry: that is feature-flag
    implementation, not architecture. This test exists so the stale record
    cannot quietly outlive the decision - the follow-up PR that updates the
    lifecycle, prerequisites and rollout evidence must update this test too.
    """
    from app.feature_flags import LIFECYCLE_BLOCKED

    flag = _flag("MOBILE_AUTH_ENABLED")
    assert flag.lifecycle == LIFECYCLE_BLOCKED
    assert any("PR4 (capacity hardening) merged" in p
               for p in flag.prerequisites), (
        "the recorded prerequisite changed; if the registry has been corrected "
        "this test has served its purpose and should be replaced by one "
        "asserting the new lifecycle")

    # ...and the prerequisite it names really is satisfied in the code.
    mobile_auth = _source("app/services/mobile_auth.py")
    assert "from app.services.ai_gate import (" in mobile_auth
    assert "blocking_concurrency_slot" in mobile_auth


# -- C2: the workout context identity claims no durable identity ------------
# `(plan_lineage, mutation_version, canonical_local_date)` is an in-memory
# context key. Its first two components must come from canonical plan
# authority, and none of the three may acquire a persisted home of its own.

def test_workout_context_identity_components_are_canonical_plan_columns():
    """C2 - lineage and mutation version are server-owned TrainingPlan state."""
    from app.models import TrainingPlan

    columns = {c.name for c in TrainingPlan.__table__.columns}
    assert {"lineage_id", "mutation_version"} <= columns, (
        "the workout context identity's canonical source columns changed: %s"
        % sorted(columns))


def test_no_durable_workout_identity_is_minted_on_the_training_plan():
    """C2 - the context tuple has not become a persisted entity id.

    A workout has no row of its own: `plan_data` is a 7-day array keyed by
    Turkish weekday name. If a workout/context id column appears here, someone
    has turned the context key into an identity authority and §18's decision
    needs revisiting.
    """
    from app.models import TrainingPlan

    columns = {c.name for c in TrainingPlan.__table__.columns}
    forbidden = {
        "workout_id", "workout_public_id", "daily_workout_id",
        "workout_context_id", "today_workout_id", "context_key",
    }
    assert columns & forbidden == set(), (
        "a durable workout identity appeared on TrainingPlan: %s"
        % sorted(columns & forbidden))


# -- C3: Adaptive Coaching is optional to core Today ------------------------
# Core Today must be correct with both AC flags OFF. That is already true by
# construction - the canonical Today composition does not know the Adaptive
# Coaching surfaces exist - and this test keeps it that way.

@pytest.mark.parametrize("module", [
    "app/services/today_facts.py",
    "app/today_presenter.py",
    "app/services/workout_state/__init__.py",
    "app/services/workout_state/queries.py",
    "app/services/workout_state/resolver.py",
    "app/services/workout_state/serialization.py",
])
def test_core_today_composition_does_not_depend_on_adaptive_coaching(module):
    """C3 - no Today authority references a proposal, a journal, or an AC flag."""
    source = _source(module)
    for token in ("AI_ADAPTIVE_PLAN_CONTEXT",
                  "AI_COACH_PLAN_MUTATION_TOOLS_ENABLED",
                  "plan_confirmation", "plan_mutation", "get_pending"):
        assert token not in source, (
            "%s now depends on Adaptive Coaching state (%r); core Today must "
            "stay correct with both AC flags off" % (module, token))


def test_adaptive_coaching_flags_are_still_default_off():
    """C3 - PR1 changed neither flag, and neither may be enabled to fill Today."""
    for key in ("AI_ADAPTIVE_PLAN_CONTEXT",
                "AI_COACH_PLAN_MUTATION_TOOLS_ENABLED"):
        assert _flag(key).default is False, (
            "%s's default changed; PR1 decided Today must not depend on the "
            "Adaptive Coaching rollout, and does not activate it" % key)


# -- Today authority: no second daily-state owner exists yet ----------------

def test_no_second_daily_state_authority_has_been_created():
    """`workout_state` is still the only daily workout-state owner.

    §34 forbids a `daily_coach_state.py` that duplicates the resolver's rules.
    PR3 may add an orchestration package; it may not add a second authority.
    This pins the current state: no such module exists at all.
    """
    services = REPO_ROOT / "app" / "services"
    offenders = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for path in services.rglob("daily_coach*")
    )
    assert offenders == [], (
        "a daily-coach state module appeared; verify it orchestrates "
        "workout_state rather than replacing it: %s" % offenders)


# -- Report-level guards: the decisions must stay stated --------------------
# These read the discovery report itself. The report IS this PR's deliverable,
# and two of its claims are load-bearing for the whole sprint: the P0's
# priority, and the deliberately careful wording about deployment state.

def test_report_keeps_the_fixture_p0_first_and_undowngraded():
    """The mobile fixture finding stays P0, and PR2A stays the first PR."""
    report = _report()
    assert "READY FOR IMPLEMENTATION" in report
    assert "highest-priority Sprint 12 implementation defect" in report
    assert ("**Next implementation PR: Sprint 12 PR2A — Mobile Production "
            "Fixture") in report
    # The fallback hierarchy, and its forbidden fifth option.
    assert "fabricated user-specific fitness state" in report
    assert "Fabricated production fitness state" in report


def test_report_does_not_claim_to_know_the_deployed_flag_value():
    """§7 - repository state cannot prove the host `.env`, and must not say so.

    The pre-decision report asserted "none is set in the deployed `.env`" and
    "`/api/v1` is not registered in the deployed environment". Only
    `.env.example` is committed, so neither claim was provable from the
    repository.
    """
    report = _report()
    assert "none is set in the deployed `.env`" not in report
    assert "is not registered in the deployed environment" not in report
    assert "cannot prove the current host `.env`" in report
    assert "`/api/v1` registration is gated by `MOBILE_AUTH_ENABLED`" in report

    # ...and the repository really does commit only the example file, which is
    # exactly why the host's flag values are unknowable from here.
    assert (REPO_ROOT / ".env.example").exists()
    ignored = _source(".gitignore").splitlines()
    assert ".env" in ignored, (
        "`.env` is no longer gitignored; if host flag values became committed, "
        "the report's deliberately hedged wording can be tightened")
