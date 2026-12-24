from tests.health_consent_support import domain_statements
import json
import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import (
    Activity, CoachConversation, FeedItem, NutritionPlan, PumpCheck,
    TrainingPlan, TrainingPlanGenerationOperation, User, UserQuestProgress,
    UserSession, WorkoutLog, WorkoutSession,
)
from app.services import mobile_auth
from app.services import premium
from app.services.ai_gate import BlockingConcurrencyLimit
from app.services.mobile_training_generation import (
    GenerationInProgress, GenerationPersistenceUnavailable,
)
from app.services.mobile_training_generation import service as generation_service
from app.services.training_generation.output_errors import GenerationUnavailableError


POST_PATH = "/api/v1/training/plans"
CURRENT_PATH = "/api/v1/training/plans/current"
CANONICAL = {
    "gun_sayisi": 3,
    "ekipman": "spor_salonu",
    "odak": "tum_vucut",
    "sure": 45,
    "kardiyo_tipi": "yok",
    "kardiyo_gun": 0,
    "kardiyo_sure": 20,
    "kardiyo_yogunluk": "orta",
    "antrenman_tarzi": "genel",
    "odak_hedef": "genel",
    "injuries": "",
}
WEEKDAYS = [
    "Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar",
]


def _document(exercise_count=1):
    days = []
    for index, weekday in enumerate(WEEKDAYS):
        workout = index in (0, 2, 4)
        days.append({
            "gun": weekday,
            "tip": "antrenman" if workout else "dinlenme",
            "odak": "Full body" if workout else "Recovery",
            "sure_dk": 45 if workout else 0,
            "tahmini_kalori": 300 if workout else 0,
            "egzersizler": [{
                "exercise_id": "ex_barbell_back_squat",
                "isim": "Barbell Back Squat",
                "set": 3,
                "tekrar": "8-10",
                "dinlenme": "90 sn",
                "not": "Controlled",
            } for _ in range(exercise_count)] if workout else [],
        })
    return {
        "program": days,
        "haftalik_ozet": {
            "toplam_antrenman_gun": 3,
            "toplam_tahmini_kalori": 900,
            "yogunluk_skoru": 8,
            "denge_skoru": 8,
            "uygunluk_skoru": 8,
        },
        "exercise_context": {
            "equipment_context": "spor_salonu",
            "cardio_type": "yok",
            "style": "genel",
            "catalog_version": "2026.07",
        },
    }


def _provider_document(exercise_id):
    """PR B provider shape: a chosen catalog ID, no name, no persisted context."""
    document = _document()
    del document["exercise_context"]
    for day in document["program"]:
        for exercise in day["egzersizler"]:
            del exercise["isim"]
            exercise["exercise_id"] = exercise_id
    return document


@pytest.fixture
def mobile_user(make_user):
    user = make_user("training-generation-mobile")
    user.profile_complete = True  # onboarded = flag + canonical session (LP-03)
    db.session.add(UserSession(
        user_id=user.id, goal="fit", fitness_level="beginner",
        current_activity="active", tdee=2400))
    db.session.commit()
    return user


@pytest.fixture
def as_mobile(monkeypatch):
    def headers(user, key=None):
        monkeypatch.setattr(
            mobile_auth,
            "authenticate_access",
            lambda raw: mobile_auth.MobilePrincipal(
                user, SimpleNamespace(id=1), {"sub": user.cognito_sub}),
        )
        result = {"Authorization": "Bearer opaque-training-access"}
        if key is not None:
            result["Idempotency-Key"] = key
        return result
    return headers


@pytest.fixture
def successful_provider(monkeypatch):
    calls = []

    def candidate(user, last_session, preferences, chat_fn, **kwargs):
        calls.append("candidate")
        chat_fn()
        return SimpleNamespace(document=_document(), overall_score=8.5)

    monkeypatch.setattr(generation_service, "generate_training_plan_candidate", candidate)
    monkeypatch.setattr(
        "app.blueprints.mobile_training._heavy_chat", lambda **kwargs: "unused")
    return calls


def test_post_requires_bearer_and_browser_cookie_cannot_authorize(
        client, mobile_user):
    missing = client.post(
        POST_PATH, json=CANONICAL, headers={"Idempotency-Key": "generation-key-1"})
    with client.session_transaction() as session:
        session["_user_id"] = str(mobile_user.id)
        session["_fresh"] = True
    cookie = client.post(
        POST_PATH, json=CANONICAL, headers={"Idempotency-Key": "generation-key-1"})

    assert missing.status_code == cookie.status_code == 401
    assert missing.json["error"]["code"] == "AUTH_SESSION_EXPIRED"
    assert missing.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    ("body", "key", "status", "code"),
    [
        (CANONICAL, None, 400, "TRAINING_PLAN_INVALID_IDEMPOTENCY_KEY"),
        (CANONICAL, "short", 400, "TRAINING_PLAN_INVALID_IDEMPOTENCY_KEY"),
        ({**CANONICAL, "unknown": 1}, "generation-key-2", 422,
         "TRAINING_PLAN_INVALID_REQUEST"),
        ({**CANONICAL, "sure": "45"}, "generation-key-3", 422,
         "TRAINING_PLAN_INVALID_REQUEST"),
        ({**CANONICAL, "kardiyo_gun": 1}, "generation-key-4", 422,
         "TRAINING_PLAN_CONFLICTING_PREFERENCES"),
        ({**CANONICAL, "antrenman_tarzi": "crossfit"}, "generation-key-5", 422,
         "TRAINING_PLAN_INVALID_REQUEST"),
        ({**CANONICAL, "antrenman_tarzi": "powerlifting", "ekipman": "ev"},
         "generation-key-6", 422, "TRAINING_PLAN_UNSUPPORTED_CONFIGURATION"),
    ],
)
@pytest.mark.usefixtures("synthetic_ai_layer")
def test_post_rejects_invalid_contract_before_provider(
        client, mobile_user, as_mobile, monkeypatch, body, key, status, code):
    monkeypatch.setattr(
        generation_service, "generate_training_plan_candidate",
        lambda *args, **kwargs: pytest.fail("provider path reached"))

    response = client.post(POST_PATH, json=body, headers=as_mobile(mobile_user, key))

    assert response.status_code == status
    assert response.json["error"]["code"] == code
    assert TrainingPlanGenerationOperation.query.count() == 0


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_replacement_rejects_a_removed_style_before_provider(
        client, mobile_user, as_mobile, monkeypatch):
    monkeypatch.setattr(
        "app.services.training_plan_replacement.generation.generate_proposal",
        lambda *args, **kwargs: pytest.fail("proposal path reached"))
    monkeypatch.setattr(
        "app.blueprints.mobile_training._heavy_chat",
        lambda **kwargs: pytest.fail("provider path reached"))

    response = client.post(
        "/api/v1/training/plans/replacement-proposals",
        json={**CANONICAL, "antrenman_tarzi": "crossfit"},
        headers=as_mobile(mobile_user, "replacement-key-1"))

    assert response.status_code == 422
    assert response.json["error"]["code"] == "TRAINING_PLAN_INVALID_REQUEST"
    assert response.json["error"]["retryable"] is False
    assert TrainingPlanGenerationOperation.query.count() == 0


def test_post_rejects_oversized_body_in_the_mobile_envelope(
        app, client, mobile_user, as_mobile, monkeypatch):
    app.config["MAX_CONTENT_LENGTH"] = 512
    monkeypatch.setattr(
        generation_service, "generate_training_plan_candidate",
        lambda *args, **kwargs: pytest.fail("provider path reached"))

    response = client.post(
        POST_PATH, json={**CANONICAL, "injuries": "x" * 1024},
        headers=as_mobile(mobile_user, "generation-key-oversized"))

    assert response.status_code == 413
    assert response.json["error"]["code"] == "REQUEST_TOO_LARGE"
    assert response.json["error"]["retryable"] is False


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_post_success_equals_immediate_get_current(
        client, mobile_user, as_mobile, successful_provider):
    headers = as_mobile(mobile_user, "generation-key-success")

    created = client.post(POST_PATH, json=CANONICAL, headers=headers)
    current = client.get(CURRENT_PATH, headers=as_mobile(mobile_user))

    assert created.status_code == 201
    assert created.json == current.json
    assert created.headers["Idempotency-Replayed"] == "false"
    assert created.headers["Cache-Control"] == "no-store"
    assert successful_provider == ["candidate"]
    serialized = json.dumps(created.json)
    assert "training_plan_id" not in serialized
    assert "user_id" not in serialized


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_response_loss_retry_is_exact_replay_without_provider(
        client, mobile_user, as_mobile, successful_provider, monkeypatch):
    headers = as_mobile(mobile_user, "generation-key-replay")
    first = client.post(POST_PATH, json=CANONICAL, headers=headers)
    monkeypatch.setattr(
        generation_service, "generate_training_plan_candidate",
        lambda *args, **kwargs: pytest.fail("provider called on replay"))

    replay = client.post(POST_PATH, json=CANONICAL, headers=headers)

    assert replay.status_code == 201
    assert replay.json == first.json
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert TrainingPlan.query.count() == 1


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_invalid_identity_native_failure_is_durable_and_new_key_can_recover(
        app, client, mobile_user, as_mobile, monkeypatch):
    """PR A pinned this with an unresolved provider NAME. Under PR B a
    name-only provider payload is schema-invalid (and takes the bounded
    repair turn), so the terminal exercise-authority failure on the first
    completion is now an unknown ID. Every durable-failure property PR A
    pinned is asserted unchanged; only the public code moves."""
    app.config["AI_PLAN_QUOTA_ENABLED"] = True
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        exercise_id = (
            "ex_invented_laser_row" if len(calls) == 1 else "ex_barbell_back_squat")
        return json.dumps(_provider_document(exercise_id))

    monkeypatch.setattr("app.blueprints.mobile_training._heavy_chat", complete)
    failed_headers = as_mobile(mobile_user, "unresolved-first-key")
    first = client.post(POST_PATH, json=CANONICAL, headers=failed_headers)

    assert first.status_code == 422
    assert first.json["error"]["code"] == (
        "TRAINING_PLAN_GENERATION_EXERCISE_IDENTITY_INVALID")
    assert first.json["error"]["retryable"] is False
    assert len(calls) == 1
    db.session.expire_all()  # read the committed failure, not a pending identity-map copy
    failed = TrainingPlanGenerationOperation.query.one()
    assert failed.status == "FAILED"
    assert failed.error_code == "TRAINING_PLAN_GENERATION_EXERCISE_IDENTITY_INVALID"
    assert failed.error_http_status == 422
    assert failed.error_retryable is False
    assert failed.candidate_plan_data is None
    assert failed.candidate_score is None
    assert failed.training_plan_id is None
    assert failed.quota_reserved is False
    assert premium.remaining_ai_plans(
        db.session.get(User, mobile_user.id), "training") == 1
    assert TrainingPlan.query.count() == 0
    current = client.get(CURRENT_PATH, headers=as_mobile(mobile_user))
    assert current.status_code == 200
    assert current.json == {"plan": None}

    replay = client.post(POST_PATH, json=CANONICAL, headers=failed_headers)
    assert replay.status_code == 422
    for field in ("code", "message", "retryable"):
        assert replay.json["error"][field] == first.json["error"][field]
    assert len(calls) == 1
    assert TrainingPlan.query.count() == 0

    fresh = client.post(
        POST_PATH, json=CANONICAL,
        headers=as_mobile(mobile_user, "unresolved-second-key"))
    assert fresh.status_code == 201
    assert len(calls) == 2
    assert TrainingPlan.query.count() == 1
    assert premium.remaining_ai_plans(
        db.session.get(User, mobile_user.id), "training") == 0
    assert [op.status for op in TrainingPlanGenerationOperation.query.order_by(
        TrainingPlanGenerationOperation.id).all()] == ["FAILED", "SUCCEEDED"]
    assert fresh.json["plan"]["days"][0]["exercises"][0]["exercise_id"] == (
        "ex_barbell_back_squat")


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_exercise_identity_diagnostic_is_bounded_correlated_and_private(
        client, mobile_user, as_mobile, monkeypatch, caplog):
    """PR A's privacy pin, re-expressed for the ID contract: same event,
    same seven fixed fields; the provider-chosen ID is never logged."""
    raw_name = "ex_leak_generated_exercise_id"
    prompt = "LEAK_PROMPT_TEXT"
    injury = "LEAK_INJURY_TEXT"
    key = "LEAK_IDEMPOTENCY_KEY"
    token = "LEAK_AUTH_TOKEN"
    response_text = json.dumps(_provider_document(raw_name)).replace(
        "Controlled", "LEAK_MODEL_RESPONSE_CONTENT")
    monkeypatch.setattr(
        "app.services.training_generation.service.build_training_prompt",
        lambda *args, **kwargs: prompt)
    monkeypatch.setattr(
        "app.blueprints.mobile_training._heavy_chat",
        lambda **kwargs: response_text)
    headers = as_mobile(mobile_user, key)
    headers["Authorization"] = f"Bearer {token}"

    with caplog.at_level(logging.INFO, logger="app"):
        result = client.post(
            POST_PATH, json={**CANONICAL, "injuries": injury}, headers=headers)

    assert result.status_code == 422
    events = [record.getMessage() for record in caplog.records
              if "[TRAINING] exercise_resolution_failed " in record.getMessage()]
    assert len(events) == 1
    fields = dict(part.split("=", 1) for part in events[0].split()[2:])
    assert set(fields) == {
        "code", "category", "request_id", "catalog_version",
        "equipment", "cardio_type", "completion_count",
    }
    assert fields == {
        "code": "TRAINING_PLAN_GENERATION_EXERCISE_IDENTITY_INVALID",
        "category": "unknown_id",
        "request_id": result.json["error"]["request_id"],
        "catalog_version": "3",
        "equipment": "spor_salonu",
        "cardio_type": "yok",
        "completion_count": "1",
    }
    assert any(
        f"request id={fields['request_id']} " in record.getMessage()
        for record in caplog.records)
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for sentinel in (raw_name, prompt, injury, key, token,
                     "LEAK_MODEL_RESPONSE_CONTENT", response_text):
        assert sentinel not in logged


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_post_existing_plan_refuses_replacement(
        client, mobile_user, as_mobile, successful_provider):
    db.session.add(TrainingPlan(
        user_id=mobile_user.id, plan_data=json.dumps(_document()), score=8))
    db.session.commit()

    response = client.post(
        POST_PATH, json=CANONICAL,
        headers=as_mobile(mobile_user, "generation-key-existing"))

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_PLAN_REPLACEMENT_REFUSED"
    assert successful_provider == []


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_post_fingerprint_conflict_is_409_without_second_provider(
        client, mobile_user, as_mobile, successful_provider, monkeypatch):
    headers = as_mobile(mobile_user, "generation-key-conflict")
    assert client.post(POST_PATH, json=CANONICAL, headers=headers).status_code == 201
    monkeypatch.setattr(
        generation_service, "generate_training_plan_candidate",
        lambda *args, **kwargs: pytest.fail("provider called on conflict"))

    response = client.post(
        POST_PATH, json={**CANONICAL, "sure": 60}, headers=headers)

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_PLAN_IDEMPOTENCY_CONFLICT"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_provider_unavailable_is_safe_503_and_replays_failure_not_retryable(
        client, mobile_user, as_mobile, monkeypatch):
    calls = []

    def fail(*args, **kwargs):
        calls.append("provider")
        raise GenerationUnavailableError("secret provider detail")

    monkeypatch.setattr(generation_service, "generate_training_plan_candidate", fail)
    headers = as_mobile(mobile_user, "generation-key-provider-fail")
    first = client.post(POST_PATH, json=CANONICAL, headers=headers)
    second = client.post(POST_PATH, json=CANONICAL, headers=headers)

    assert first.status_code == second.status_code == 503
    for field in ("code", "message", "retryable"):
        assert first.json["error"][field] == second.json["error"][field]
    assert first.json["error"]["code"] == "TRAINING_PLAN_GENERATION_UNAVAILABLE"
    # The key is consumed: a new logical attempt (new key) is the recovery.
    assert first.json["error"]["retryable"] is False
    assert "secret" not in json.dumps(first.json)
    assert calls == ["provider"]


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_post_is_owner_scoped_even_when_users_share_a_key(
        client, mobile_user, make_user, as_mobile, successful_provider):
    other = make_user("training-generation-other")
    other.profile_complete = True  # onboarded = flag + canonical session (LP-03)
    db.session.add(UserSession(user_id=other.id, goal="fit", fitness_level="beginner"))
    db.session.commit()
    key = "generation-key-shared"

    first = client.post(POST_PATH, json=CANONICAL, headers=as_mobile(mobile_user, key))
    second = client.post(POST_PATH, json=CANONICAL, headers=as_mobile(other, key))

    assert first.status_code == second.status_code == 201
    assert TrainingPlan.query.count() == 2
    assert TrainingPlanGenerationOperation.query.count() == 2


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_today_converges_from_no_plan_to_the_canonical_generated_plan(
        client, mobile_user, as_mobile, successful_provider):
    headers = as_mobile(mobile_user)
    before = client.get("/api/v1/today", headers=headers)

    created = client.post(
        POST_PATH, json=CANONICAL,
        headers=as_mobile(mobile_user, "generation-key-today"))
    after = client.get("/api/v1/today", headers=as_mobile(mobile_user))

    assert before.status_code == after.status_code == 200
    assert created.status_code == 201
    assert before.json["today"]["plan"]["exists"] is False
    assert before.json["today"]["status"] == "no_plan"
    assert after.json["today"]["plan"]["exists"] is True
    assert after.json["today"]["status"] != "no_plan"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_generation_writes_only_the_plan_and_operation(
        client, mobile_user, as_mobile, successful_provider):
    protected_models = (
        WorkoutSession, WorkoutLog, PumpCheck, UserQuestProgress, Activity,
        CoachConversation, FeedItem, NutritionPlan,
    )
    before = {model: model.query.count() for model in protected_models}
    weekly_xp = mobile_user.weekly_xp

    response = client.post(
        POST_PATH, json=CANONICAL,
        headers=as_mobile(mobile_user, "generation-key-side-effects"))

    assert response.status_code == 201
    assert {model: model.query.count() for model in protected_models} == before
    assert db.session.get(type(mobile_user), mobile_user.id).weekly_xp == weekly_xp


@pytest.mark.parametrize(
    ("error", "code", "retry_after"),
    [
        (GenerationInProgress(), "TRAINING_PLAN_GENERATION_IN_PROGRESS", "15"),
        (GenerationPersistenceUnavailable(),
         "TRAINING_PLAN_PERSISTENCE_UNAVAILABLE", None),
    ],
)
@pytest.mark.usefixtures("synthetic_ai_layer")
def test_command_contention_and_persistence_failures_use_safe_mobile_envelopes(
        client, mobile_user, as_mobile, monkeypatch, error, code, retry_after):
    monkeypatch.setattr(
        "app.blueprints.mobile_training.generate_and_persist",
        lambda *args, **kwargs: (_ for _ in ()).throw(error))

    response = client.post(
        POST_PATH, json=CANONICAL,
        headers=as_mobile(mobile_user, f"generation-key-{code.lower()}"))

    assert response.status_code == error.http_status
    assert response.json["error"]["code"] == code
    assert response.json["error"]["retryable"] is error.retryable
    assert response.headers.get("Retry-After") == retry_after


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_provider_capacity_rejection_is_retryable_and_refunds_fresh_claim(
        client, mobile_user, as_mobile, successful_provider, monkeypatch):
    @contextmanager
    def reject_capacity():
        raise BlockingConcurrencyLimit("secret capacity detail")
        yield

    monkeypatch.setattr(
        "app.blueprints.mobile_training.blocking_concurrency_slot",
        reject_capacity)

    response = client.post(
        POST_PATH, json=CANONICAL,
        headers=as_mobile(mobile_user, "generation-key-capacity"))

    assert response.status_code == 503
    assert response.json["error"]["code"] == "TRAINING_PLAN_GENERATION_BUSY"
    assert response.json["error"]["retryable"] is True
    assert response.headers["Retry-After"] == "15"
    assert TrainingPlanGenerationOperation.query.count() == 0
    assert TrainingPlan.query.count() == 0


@pytest.mark.parametrize("exercise_count", [1, 20])
@pytest.mark.usefixtures("synthetic_ai_layer")
def test_success_has_bounded_constant_sql_cost_without_exercise_n_plus_one(
        client, mobile_user, as_mobile, monkeypatch, exercise_count):
    def candidate(user, last_session, preferences, chat_fn, **kwargs):
        chat_fn()
        return SimpleNamespace(
            document=_document(exercise_count), overall_score=8.5)

    monkeypatch.setattr(
        generation_service, "generate_training_plan_candidate", candidate)
    monkeypatch.setattr(
        "app.blueprints.mobile_training._heavy_chat", lambda **kwargs: "unused")
    # The canonical generator is stubbed here; stub its now-precomputed inputs
    # too. Real feature preparation is covered by canonical generation tests.
    monkeypatch.setattr(generation_service, "build_features", lambda *a: None)
    statements = []

    def record(conn, cursor, statement, params, context, many):
        statements.append(" ".join(statement.split()))

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        response = client.post(
            POST_PATH, json=CANONICAL,
            headers=as_mobile(
                mobile_user, f"generation-key-sql-{exercise_count}"))
    finally:
        event.remove(db.engine, "before_cursor_execute", record)

    assert response.status_code == 201
    # The paired prospective schedule facts add one owner/date lookup and
    # one batched INSERT. The same bound applies for one or twenty exercises.
    assert len(domain_statements(statements)) <= 23, statements
    operation_lookups = [
        sql for sql in statements
        if "FROM training_plan_generation_operation" in sql
    ]
    assert operation_lookups
    assert any(
        "user_id" in sql and "idempotency_key" in sql
        for sql in operation_lookups
    )


@pytest.mark.parametrize("recipient", ["openai", "bedrock"])
def test_d1_no_implicit_authorization(app, make_user, monkeypatch, recipient):
    # No ALLOW fixture, including through imported/inherited fixtures.
    from consent_projection_support import assert_default_deny_at_sdk
    assert_default_deny_at_sdk(app, make_user, monkeypatch, recipient)
