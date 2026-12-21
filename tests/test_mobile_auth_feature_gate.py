import pytest

from app.services import mobile_credentials


ROOT_WIRE = "a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s"


def _create_app():
    from app import create_app

    flask_app = create_app()
    flask_app.config["TESTING"] = True
    return flask_app


def _mobile_rules(app):
    return {
        (rule.rule, tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})))
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith("mobile_api.")
    }


@pytest.mark.parametrize("configured", [None, "0"])
def test_disabled_startup_succeeds_without_mobile_keyring(
        monkeypatch, configured):
    if configured is None:
        monkeypatch.delenv("MOBILE_AUTH_ENABLED", raising=False)
    else:
        monkeypatch.setenv("MOBILE_AUTH_ENABLED", configured)
    monkeypatch.delenv("MOBILE_AUTH_DERIVATION_KEYRING", raising=False)
    monkeypatch.delenv("MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", raising=False)
    monkeypatch.setenv("MOBILE_AUTH_ACCESS_TTL_SECONDS", "not-an-integer")

    flask_app = _create_app()

    assert flask_app.config["MOBILE_AUTH_ENABLED"] is False


def test_disabled_mobile_routes_are_unavailable(monkeypatch):
    monkeypatch.setenv("MOBILE_AUTH_ENABLED", "0")
    monkeypatch.delenv("MOBILE_AUTH_DERIVATION_KEYRING", raising=False)
    monkeypatch.delenv("MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", raising=False)
    flask_app = _create_app()
    client = flask_app.test_client()
    with client.session_transaction() as session:
        session["_csrf_token"] = "feature-gate-csrf"
    post_headers = {
        "Origin": "http://localhost",
        "X-CSRFToken": "feature-gate-csrf",
    }

    assert _mobile_rules(flask_app) == set()
    for method, path in (
        ("post", "/api/v1/auth/login"),
        ("post", "/api/v1/auth/refresh"),
        ("post", "/api/v1/auth/logout"),
        ("post", "/api/v1/auth/eligibility"),
        ("get", "/api/v1/account/eligibility"),
        ("post", "/api/v1/account/eligibility"),
        ("post", "/api/v1/auth/register"),
        ("post", "/api/v1/auth/verify"),
        ("post", "/api/v1/auth/verify/resend"),
        ("post", "/api/v1/auth/password/forgot"),
        ("post", "/api/v1/auth/password/reset"),
        ("get", "/api/v1/health-consent"),
        ("post", "/api/v1/health-consent"),
        ("get", "/api/v1/ai-consent"),
        ("post", "/api/v1/ai-consent"),
        ("get", "/api/v1/account/me"),
        ("get", "/api/v1/account/profile"),
        ("put", "/api/v1/account/profile"),
        ("get", "/api/v1/account/calorie-target"),
        ("put", "/api/v1/account/goal-pace"),
        ("put", "/api/v1/account/language"),
        ("post", "/api/v1/support/messages"),
        ("post", "/api/v1/coach/messages"),
        ("get", "/api/v1/coach/history"),
        ("post", "/api/v1/coach/plan-confirmation"),
        ("delete", "/api/v1/account"),
        ("get", "/api/v1/nutrition/diary/today"),
        ("get", "/api/v1/nutrition/day-view"),
        ("get", "/api/v1/nutrition/plan"),
        ("put", "/api/v1/nutrition/plan"),
        ("post", "/api/v1/nutrition/plan/generate"),
        ("post", "/api/v1/nutrition/plan/meals/abc/log"),
        ("get", "/api/v1/nutrition/hydration"),
        ("put", "/api/v1/nutrition/hydration"),
        ("get", "/api/v1/nutrition/history"),
        ("get", "/api/v1/nutrition/supplements"),
        ("post", "/api/v1/nutrition/supplements"),
        ("patch", "/api/v1/nutrition/supplements/abc"),
        ("delete", "/api/v1/nutrition/supplements/abc"),
        ("get", "/api/v1/nutrition/capabilities"),
        ("post", "/api/v1/nutrition/menu/analyze"),
        ("post", "/api/v1/nutrition/menu/log"),
        ("get", "/api/v1/progress/summary"),
        ("get", "/api/v1/progress/weight-history?range=3m"),
        ("post", "/api/v1/progress/check-ins"),
        ("get", "/api/v1/progress/check-ins"),
        ("get", "/api/v1/progress/check-ins/42/evaluation?contract_version=1"),
        ("get", "/api/v1/today"),
        ("get", "/api/v1/today/guidance"),
        ("get", "/api/v1/training/preferences"),
        ("get", "/api/v1/training/plans/current"),
        ("get", "/api/v1/training/editor"),
        ("get", "/api/v1/training/exercise-catalog"),
        ("get", "/api/v1/training/exercise-families"),
        ("get", "/api/v1/training/private-exercises"),
        ("post", "/api/v1/training/private-exercises"),
        ("post", "/api/v1/training/editor/add"),
        ("get", "/api/v1/training/workouts/AAAAAAAAAAAAAAAAAAAAAAAA"),
        ("post", "/api/v1/training/sessions/AAAAAAAAAAAAAAAAAAAAAAAA/complete"),
        ("post", "/api/v1/training/sessions/AAAAAAAAAAAAAAAAAAAAAAAA/skip"),
        ("get", "/api/v1/training/workout-execution-capabilities"),
        ("get", "/api/v1/training/exercise-history-capabilities"),
        ("get", "/api/v1/training/exercises/ex_barbell_back_squat/performance-history"),
        ("post", "/api/v1/training/workout-sessions"),
        ("get", "/api/v1/training/workout-sessions/current"),
        ("get", "/api/v1/training/workout-sessions/abc"),
        ("get", "/api/v1/training/workout-sessions/abc/training-insight"),
        ("post", "/api/v1/training/workout-sessions/abc/resume"),
        ("put", "/api/v1/training/workout-sessions/abc/checkpoint"),
        ("post", "/api/v1/training/workout-sessions/abc/abandon"),
        ("post", "/api/v1/training/workout-sessions/abc/complete"),
        ("post", "/api/v1/training/workout-sessions/finish"),
    ):
        headers = post_headers if method in ("post", "put", "patch", "delete") else None
        assert getattr(client, method)(path, headers=headers).status_code == 404


@pytest.mark.parametrize(("keyring", "active_version"), [
    (None, None),
    ("not-json", "v1"),
    ('{"v1":"a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s"}', "v2"),
])
def test_enabled_startup_fails_without_valid_keyring(
        monkeypatch, keyring, active_version):
    monkeypatch.setenv("MOBILE_AUTH_ENABLED", "1")
    if keyring is None:
        monkeypatch.delenv("MOBILE_AUTH_DERIVATION_KEYRING", raising=False)
    else:
        monkeypatch.setenv("MOBILE_AUTH_DERIVATION_KEYRING", keyring)
    if active_version is None:
        monkeypatch.delenv(
            "MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", raising=False)
    else:
        monkeypatch.setenv(
            "MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", active_version)

    with pytest.raises(mobile_credentials.CredentialConfigurationError):
        _create_app()


def test_malformed_mobile_auth_enabled_value_fails_closed(monkeypatch):
    monkeypatch.setenv("MOBILE_AUTH_ENABLED", "true")

    with pytest.raises(mobile_credentials.CredentialConfigurationError):
        _create_app()


def test_enabled_startup_exposes_only_approved_mobile_routes(monkeypatch):
    monkeypatch.setenv("MOBILE_AUTH_ENABLED", "1")
    monkeypatch.setenv(
        "MOBILE_AUTH_DERIVATION_KEYRING", f'{{"v1":"{ROOT_WIRE}"}}')
    monkeypatch.setenv("MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", "v1")

    flask_app = _create_app()

    assert flask_app.config["MOBILE_AUTH_ENABLED"] is True
    assert _mobile_rules(flask_app) == {
        ("/api/v1/ai-consent", ("GET", "POST")),
        ("/api/v1/health-consent", ("GET", "POST")),
        ("/api/v1/subscription/purchase-context", ("GET",)),
        ("/api/v1/subscription/verify", ("POST",)),
        ("/api/v1/subscription/entitlement", ("GET",)),
        # MON-02-BE-02: Apple-signed intake, own flag (404 when OFF).
        ("/api/v1/subscription/apple-notifications", ("POST",)),
        ("/api/v1/ai/allowances", ("GET",)),
        # D1 Phase 2: read-only, owner-scoped receipt behind ledger flag.
        ("/api/v1/ai/actions/<feature>", ("GET",)),
        ("/api/v1/auth/login", ("POST",)),
        ("/api/v1/auth/refresh", ("POST",)),
        ("/api/v1/auth/logout", ("POST",)),
        # LP-01 native registration/verification. Pre-auth, on this blueprint
        # so they share its gate, envelope, no-store and 429 handler.
        ("/api/v1/auth/register", ("POST",)),
        ("/api/v1/auth/eligibility", ("POST",)),
        ("/api/v1/account/eligibility", ("GET", "POST")),
        ("/api/v1/auth/verify", ("POST",)),
        ("/api/v1/auth/verify/resend", ("POST",)),
        # LP-02 native password recovery. Pre-auth, same blueprint, gate,
        # envelope, no-store and 429 handler as registration.
        ("/api/v1/auth/password/forgot", ("POST",)),
        ("/api/v1/auth/password/reset", ("POST",)),
        ("/api/v1/account/me", ("GET",)),
        ("/api/v1/account/language", ("PUT",)),
        # Support MVP in-app Help & feedback (default OFF -> 404 before auth).
        ("/api/v1/support/messages", ("POST",)),
        # LP-03 native onboarding profile write, and its LP-12 read (the
        # prefill of that write; its own rule). Bearer-only, on this blueprint
        # so both share its gate, envelope, no-store and 429 handler.
        ("/api/v1/account/profile", ("PUT",)),
        ("/api/v1/account/profile", ("GET",)),
        # PD1 (#547) canonical daily calorie target read + goal-pace edit.
        # Bearer-only, health-consent gated like the profile.
        ("/api/v1/account/calorie-target", ("GET",)),
        ("/api/v1/account/goal-pace", ("PUT",)),
        # LP-11 native account deletion. Bearer-only, on this blueprint so it
        # shares its gate, envelope, no-store and 429 handler.
        ("/api/v1/account", ("DELETE",)),
        # Product analytics v2 (default OFF -> 404 before auth). Consent is
        # an independent optional purpose; events are strict observations.
        ("/api/v1/analytics/consent", ("GET",)),
        ("/api/v1/analytics/consent", ("PUT",)),
        ("/api/v1/analytics/events", ("POST",)),
        # Model L owner Settings (closed -> 404 before auth; health-safe).
        ("/api/v1/settings/product-analytics", ("GET",)),
        ("/api/v1/settings/product-analytics/objection", ("PUT",)),
        ("/api/v1/settings/product-analytics/notice-displayed", ("POST",)),
            # Sprint 9 backend prerequisite. Product routes live on this blueprint
            # too, so the allow-list keeps covering every /api/v1 route there is.
            ("/api/v1/nutrition/diary/today", ("GET",)),
            ("/api/v1/nutrition/foods/search", ("GET", "POST")),   # F5: POST {"q"}; GET ?concept
            ("/api/v1/nutrition/foods/fatsecret/<food_id>/servings", ("GET",)),
            ("/api/v1/nutrition/foods/barcode", ("GET",)),
            ("/api/v1/nutrition/logs", ("POST",)),
            ("/api/v1/nutrition/logs/<entry_token>", ("PATCH",)),
            ("/api/v1/nutrition/logs/<entry_token>", ("DELETE",)),
            # NUTR-PR7 native Nutrition closure. Each route is admitted by
            # name — never a /nutrition prefix — so accidental growth fails.
            ("/api/v1/nutrition/day-view", ("GET",)),
            ("/api/v1/nutrition/plan", ("GET",)),
            ("/api/v1/nutrition/plan", ("PUT",)),
            ("/api/v1/nutrition/plan/generate", ("POST",)),
            ("/api/v1/nutrition/plan/meals/<planned_meal_id>/log", ("POST",)),
            ("/api/v1/nutrition/hydration", ("GET",)),
            ("/api/v1/nutrition/hydration", ("PUT",)),
            ("/api/v1/nutrition/history", ("GET",)),
            ("/api/v1/nutrition/supplements", ("GET",)),
            ("/api/v1/nutrition/supplements", ("POST",)),
            ("/api/v1/nutrition/supplements/<supplement_token>", ("PATCH",)),
            ("/api/v1/nutrition/supplements/<supplement_token>", ("DELETE",)),
            # LP15-C native menu analysis (HTTPS URL in, bounded DTO out;
            # read-only). Admitted by exact path like every nutrition route.
            # V1.2 read-only Nutrition contract discovery.
            ("/api/v1/nutrition/capabilities", ("GET",)),
            ("/api/v1/nutrition/menu/analyze", ("POST",)),
            ("/api/v1/nutrition/menu/log", ("POST",)),
            ("/api/v1/pump-checks", ("POST",)),
            ("/api/v1/pump-checks", ("GET",)),
            ("/api/v1/pump-checks/<pump_check_token>", ("GET",)),
            ("/api/v1/pump-check-comparisons", ("POST",)),
            ("/api/v1/pump-check-comparisons/<comparison_id>", ("GET",)),
            # LP-04 canonical Progress summary read (spec J1). Bearer-only, on
            # this blueprint so it shares its gate, envelope, no-store and 429
            # handler; the same read model the web Progress page serves.
            ("/api/v1/progress/summary", ("GET",)),
            ("/api/v1/progress/weight-history", ("GET",)),
            # LP16-B native weekly check-in write + bounded history over the
            # LP16-A canonical service. Bearer-only, same gate/envelope/no-store.
            ("/api/v1/progress/check-ins", ("POST",)),
            ("/api/v1/progress/check-ins", ("GET",)),
            ("/api/v1/progress/check-ins/<int:check_in_id>/evaluation", ("GET",)),
            # LP-09 native Coach. Bearer-only transport over the web Coach
            # pipeline (same memory, grounding, quota bucket and provider);
            # on this blueprint for its gate, envelope and no-store.
            ("/api/v1/coach/messages", ("POST",)),
            ("/api/v1/coach/history", ("GET",)),
            # Adaptive Coach B2: deterministic Confirm/Cancel of the one
            # pending plan change. No model, no allowance; same gate/envelope.
            ("/api/v1/coach/plan-confirmation", ("POST",)),
            # Coach conversations Phase 1: list/new/open/delete of the owner's
            # own conversations; default-OFF FITX_COACH_CONVERSATIONS_ENABLED
            # (404 before auth while OFF), registered unconditionally.
            ("/api/v1/coach/conversations", ("GET",)),
            ("/api/v1/coach/conversations", ("POST",)),
            ("/api/v1/coach/conversations/<conversation_id>/open", ("POST",)),
            ("/api/v1/coach/conversations/<conversation_id>", ("DELETE",)),
            # Sprint 12 PR3. Canonical Today read; on this blueprint so it cannot
            # become an ungated parallel mobile surface.
            ("/api/v1/today", ("GET",)),
            # LP17-B1 Today Guidance read over the LP17 read model; additionally
            # behind default-OFF FITX_MOBILE_TODAY_GUIDANCE_ENABLED (GET 404
            # before auth while OFF), but registered unconditionally, so
            # admitted here.
            ("/api/v1/today/guidance", ("GET",)),
            ("/api/v1/training/preferences", ("GET",)),
            # TI-01B private catalog note, independently gated by P0 readiness.
            ("/api/v1/training/exercises/<exercise_id>/note", ("GET", "PUT")),
            ("/api/v1/training/plans", ("POST",)),
            # LP21 non-AI general first plan; no provider, no D1 gate.
            ("/api/v1/training/plans/general", ("POST",)),
            # PD2 training start: pure general preview, AI preview accept /
            # discard (no provider, no D1 gate) and the Skip decision. All
            # behind default-OFF FITX_TRAINING_START_PREVIEW_ENABLED (404
            # before auth while OFF), registered unconditionally.
            ("/api/v1/training/plans/general/preview", ("POST",)),
            ("/api/v1/training/plans/preview/accept", ("POST",)),
            ("/api/v1/training/plans/preview/discard", ("POST",)),
            ("/api/v1/training/start", ("GET",)),
            ("/api/v1/training/start", ("PUT",)),
            ("/api/v1/training/plans/replacement-proposals", ("POST",)),
            ("/api/v1/training/plans/replacement/confirm", ("POST",)),
            ("/api/v1/training/plans/current", ("GET",)),
            ("/api/v1/training/editor", ("GET",)),
            ("/api/v1/training/exercise-catalog", ("GET",)),
            ("/api/v1/training/exercise-families", ("GET",)),
            ("/api/v1/training/private-exercises", ("GET",)),
            ("/api/v1/training/private-exercises", ("POST",)),
            ("/api/v1/training/editor/<any(add,remove,replace,prescription,move,undo):operation>", ("POST",)),
            ("/api/v1/training/workouts/<workout_reference>", ("GET",)),
            # G4 (#530): one explicit answer for today's cardio session.
            ("/api/v1/training/sessions/<session_reference>/complete", ("POST",)),
            ("/api/v1/training/sessions/<session_reference>/skip", ("POST",)),
            # Mobile Training session contracts; behind
            # FITX_WORKOUT_SESSIONS_ENABLED at request time, but the ROUTES are
            # registered unconditionally, so they belong in this allow-list.
            # TI-00 negotiated execution capabilities, same auth/session gate.
            ("/api/v1/training/workout-execution-capabilities", ("GET",)),
            ("/api/v1/training/exercise-history-capabilities", ("GET",)),
            ("/api/v1/training/exercises/<exercise_id>/performance-history", ("GET",)),
            ("/api/v1/training/workout-sessions", ("POST",)),
            ("/api/v1/training/workout-sessions/current", ("GET",)),
            # TI-03 read-only Training Insight; additionally behind P1 readiness.
            ("/api/v1/training/workout-sessions/<session_reference>/training-insight",
             ("GET",)),
            ("/api/v1/training/workout-sessions/<session_reference>",
             ("GET",)),
            ("/api/v1/training/workout-sessions/<session_reference>/resume",
             ("POST",)),
            ("/api/v1/training/workout-sessions/<session_reference>/checkpoint",
             ("PUT",)),
            ("/api/v1/training/workout-sessions/<session_reference>/abandon",
             ("POST",)),
            ("/api/v1/training/workout-sessions/<session_reference>/complete",
             ("POST",)),
            ("/api/v1/training/workout-sessions/finish",
             ("POST",)),
        }


def test_derivation_readiness_runs_only_when_mobile_auth_enabled(monkeypatch):
    import app as app_package
    from app.services import mobile_auth

    calls = []
    monkeypatch.delenv("FITX_SKIP_DB_INIT", raising=False)
    monkeypatch.setattr(app_package, "init_database", lambda app: None)
    monkeypatch.setattr(
        mobile_auth, "validate_derivation_key_readiness",
        lambda: calls.append("readiness"))
    monkeypatch.setenv("MOBILE_AUTH_DERIVATION_KEYRING", "not-json")
    monkeypatch.delenv("MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", raising=False)
    monkeypatch.setenv("MOBILE_AUTH_ENABLED", "0")

    _create_app()
    assert calls == []

    monkeypatch.setenv("MOBILE_AUTH_ENABLED", "1")
    monkeypatch.setenv(
        "MOBILE_AUTH_DERIVATION_KEYRING", f'{{"v1":"{ROOT_WIRE}"}}')
    monkeypatch.setenv("MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", "v1")
    _create_app()
    assert calls == ["readiness"]


def test_disabled_weekly_maintenance_does_not_query_mobile_tables(monkeypatch):
    from app import cli
    from app.services import mobile_auth, session_store

    monkeypatch.setenv("MOBILE_AUTH_ENABLED", "0")
    monkeypatch.delenv("MOBILE_AUTH_DERIVATION_KEYRING", raising=False)
    monkeypatch.delenv("MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", raising=False)
    monkeypatch.setattr(cli, "run_weekly_rollover", lambda: "weekly-ok")
    monkeypatch.setattr(session_store, "purge_expired", lambda: 0)
    monkeypatch.setattr(
        mobile_auth, "purge_expired",
        lambda: (_ for _ in ()).throw(AssertionError("mobile tables unavailable")))
    flask_app = _create_app()

    result = flask_app.test_cli_runner().invoke(args=["weekly-reset"])

    assert result.exit_code == 0
    assert "cognito-sessions purged: 0" in result.output
    assert "mobile-auth-sessions purged: 0" in result.output


def test_web_auth_routes_cookies_and_csrf_match_in_both_gate_states(monkeypatch):
    apps = []
    for enabled in ("0", "1"):
        monkeypatch.setenv("MOBILE_AUTH_ENABLED", enabled)
        monkeypatch.setenv(
            "MOBILE_AUTH_DERIVATION_KEYRING", f'{{"v1":"{ROOT_WIRE}"}}')
        monkeypatch.setenv("MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION", "v1")
        apps.append(_create_app())

    disabled, enabled = apps
    disabled_web_rules = {
        (rule.rule, rule.endpoint, tuple(sorted(rule.methods)))
        for rule in disabled.url_map.iter_rules()
    }
    enabled_web_rules = {
        (rule.rule, rule.endpoint, tuple(sorted(rule.methods)))
        for rule in enabled.url_map.iter_rules()
        if not rule.endpoint.startswith("mobile_api.")
    }
    assert disabled_web_rules == enabled_web_rules
    for name in (
        "SESSION_COOKIE_HTTPONLY", "SESSION_COOKIE_SECURE",
        "SESSION_COOKIE_SAMESITE",
    ):
        assert disabled.config[name] == enabled.config[name]
    for flask_app in apps:
        client = flask_app.test_client()
        assert client.get("/login").status_code == 200
        assert client.post("/login", data={}).status_code == 403
