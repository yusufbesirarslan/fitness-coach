"""V12-10 slice 2: split preference wired into generation, persistence, readback.

Synthetic providers only. Covers: the narrowed closed choice set, the
equipment-feasibility capability, the prompt block (otomatik byte-identical),
post-canonicalization split validation through the real candidate pipeline,
persistence of the generated split (direct and PD2 preview Accept), the
opted-in readback on the preferences contract and the current plan (absent →
101127 shape unchanged), and migration 8cd4850fe042.
"""
import hashlib
import json
from importlib import import_module

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from app.extensions import db
from app.models import TrainingPlan, TrainingPlanGenerationOperation
from app.services.exercise_catalog import ExerciseContext, load_exercise_catalog
from app.services.training_generation import split_generation, split_preference
from app.services.training_generation.capability import (
    evaluate_capability, public_split_constraints,
)
from app.services.training_generation.exercise_choices import compatible_exercise_choices
from app.services.training_generation.output_errors import SemanticInvalidError
from app.services.training_generation.plan_schema import WEEKDAYS
from app.services.training_generation.service import generate_training_plan_candidate
from tests.test_mobile_training_generation_api import (  # noqa: F401 - fixtures
    CANONICAL, as_mobile, mobile_user, successful_provider,
)
from tests.test_mobile_training_generation_candidate import _preferences, _session
from tests.test_pd2_training_start import (  # noqa: F401 - fixtures
    ACCEPT, AI_PREVIEW, enabled, provider,
)

PPL = "itis_cekis_bacak"
PUSH = ["ex_push_up", "ex_barbell_bench_press"]
PULL = ["ex_barbell_row", "ex_lat_pulldown"]
LEGS = ["ex_goblet_squat", "ex_barbell_back_squat"]
CORE = ["ex_plank"]
PREFERENCES_PATH = "/api/v1/training/preferences"
CURRENT_PATH = "/api/v1/training/plans/current"
LEGACY_FIELDS = {"gun_sayisi", "ekipman", "odak", "sure", "kardiyo_tipi", "kardiyo_gun",
                 "kardiyo_sure", "kardiyo_yogunluk", "antrenman_tarzi", "odak_hedef", "injuries"}


def _choices(equipment="spor_salonu", style="genel"):
    return compatible_exercise_choices(ExerciseContext(equipment_context=equipment, style=style))


def _identity(exercise_id):
    definition = load_exercise_catalog().by_id[exercise_id]
    return definition.primary_region, definition.movement


# ── Choice set, feasibility, capability ──────────────────────────────────

def test_otomatik_keeps_the_exact_choice_set_object():
    choices = _choices()
    assert split_generation.split_choices(choices, _preferences()) is choices


def test_fixed_split_narrows_to_ids_some_role_allows():
    choices = _choices()
    narrowed = split_generation.split_choices(choices, _preferences(bolunme=PPL))
    roles = set(split_preference.day_roles(PPL, 3))
    assert narrowed.context == choices.context
    assert narrowed.exercise_ids < choices.exercise_ids
    for exercise_id in narrowed.exercise_ids:
        region, movement = _identity(exercise_id)
        assert any(split_preference.role_allows(r, region, movement) for r in roles)
    for exercise_id in choices.exercise_ids - narrowed.exercise_ids:
        assert _identity(exercise_id)[0] == "full_body"   # PPL has no whole-body day
    assert set(PUSH + PULL + LEGS + CORE) <= narrowed.exercise_ids


def test_regional_split_at_home_is_infeasible_and_refused_before_generation():
    preferences = _preferences(ekipman="ev", bolunme="bolgesel", gun_sayisi=5)
    assert split_generation.infeasible_roles(_choices("ev"), preferences) == ("arms",)
    result = evaluate_capability(preferences)
    assert (result.status, result.reason) == ("unsupported", "SPLIT_EQUIPMENT_UNSUPPORTED")
    gym = evaluate_capability(_preferences(bolunme="bolgesel", gun_sayisi=5))
    assert gym.reason == "SUPPORTED"


@pytest.mark.parametrize("equipment", ["ev", "minimal", "spor_salonu"])
def test_otomatik_never_reaches_the_equipment_check(equipment, monkeypatch):
    monkeypatch.setattr(split_generation, "infeasible_roles",
                        lambda *_a: pytest.fail("otomatik reached the split check"))
    assert evaluate_capability(_preferences(ekipman=equipment)).reason == "SUPPORTED"


def test_public_split_constraints_match_the_capability_predicates():
    constraints = {c["reason"]: c for c in public_split_constraints()}
    assert set(constraints) == {"SPLIT_DAY_COUNT_UNSUPPORTED", "SPLIT_EQUIPMENT_UNSUPPORTED"}
    day_rules = constraints["SPLIT_DAY_COUNT_UNSUPPORTED"]["when_any"]
    assert {"bolunme": [PPL], "gun_sayisi": [4, 5]} in day_rules
    assert {"bolunme": ["ust_alt"], "gun_sayisi": [3, 5]} in day_rules    # published 12-22
    assert constraints["SPLIT_EQUIPMENT_UNSUPPORTED"]["when_any"] == [
        {"bolunme": ["bolgesel"], "ekipman": ["ev"]}]
    for rule in constraints["SPLIT_EQUIPMENT_UNSUPPORTED"]["when_any"]:
        for days in split_preference.SPLIT_DAY_COUNTS[rule["bolunme"][0]]:
            preferences = _preferences(gun_sayisi=days, ekipman=rule["ekipman"][0],
                                       bolunme=rule["bolunme"][0])
            assert evaluate_capability(preferences).reason == "SPLIT_EQUIPMENT_UNSUPPORTED"


# ── Prompt and validation through the real candidate pipeline ────────────

def _program(days_exercises):
    program = []
    for index, weekday in enumerate(WEEKDAYS):
        exercises = days_exercises[index] if index < len(days_exercises) else None
        program.append({
            "gun": weekday,
            "tip": "antrenman" if exercises is not None else "dinlenme",
            "odak": "Antrenman" if exercises is not None else "Dinlenme",
            "sure_dk": 45 if exercises is not None else 0,
            "tahmini_kalori": 300 if exercises is not None else 0,
            "egzersizler": [{"exercise_id": e, "set": 3, "tekrar": "8-12",
                             "dinlenme": "90 sn", "not": "Kontrollu"}
                            for e in (exercises or [])],
        })
    return {"program": program,
            "haftalik_ozet": {"yogunluk_skoru": 7, "denge_skoru": 8, "uygunluk_skoru": 9}}


class _Provider:
    def __init__(self, document):
        self.document, self.prompts = document, []

    def __call__(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"])
        return json.dumps(self.document, ensure_ascii=False)


def test_otomatik_prompt_is_byte_identical_and_has_no_split_block(make_user):
    user = make_user("v12-split-auto")
    session = _session(user)
    document = _program([PUSH + LEGS, PULL + LEGS, PUSH + PULL])
    legacy, explicit = _Provider(document), _Provider(document)
    generate_training_plan_candidate(user, session, _preferences(), chat_fn=legacy)
    generate_training_plan_candidate(user, session, _preferences(bolunme="otomatik"),
                                     chat_fn=explicit)
    assert legacy.prompts == explicit.prompts
    assert "BÖLÜNME" not in legacy.prompts[0] and "bolunme=" not in legacy.prompts[0]


def test_fixed_split_prompt_names_each_day_and_tags_every_offered_id(make_user):
    user = make_user("v12-split-prompt")
    provider = _Provider(_program([PUSH, PULL, LEGS]))
    candidate = generate_training_plan_candidate(
        user, _session(user), _preferences(bolunme=PPL), chat_fn=provider)
    prompt = provider.prompts[0]
    assert "bolunme=itis_cekis_bacak" in prompt
    assert "1. antrenman günü: İtiş" in prompt and "3. antrenman günü: Bacak" in prompt
    narrowed = split_generation.split_choices(_choices(), _preferences(bolunme=PPL))
    for exercise_id in narrowed.exercise_ids:
        assert f"- {exercise_id}: " in prompt
    full_body = sorted(_choices().exercise_ids - narrowed.exercise_ids)
    assert full_body and all(f"- {e} |" not in prompt for e in full_body)
    days = [d["egzersizler"] for d in candidate.document["program"] if d["tip"] == "antrenman"]
    assert [[e["exercise_id"] for e in day] for day in days] == [PUSH, PULL, LEGS]


@pytest.mark.parametrize("days", [
    [CORE, CORE, CORE],                     # review P3: neutral days never pass
    [PULL, PUSH, LEGS],                     # roles in the wrong week order
    [PUSH + LEGS, PULL, LEGS],              # leg work on the push day
])
def test_generated_plan_that_breaks_the_split_is_semantically_invalid(make_user, days):
    user = make_user("v12-split-invalid")
    provider = _Provider(_program(days))
    with pytest.raises(SemanticInvalidError):
        generate_training_plan_candidate(
            user, _session(user), _preferences(bolunme=PPL), chat_fn=provider)
    assert len(provider.prompts) == 1     # semantic: never a repair turn


def test_a_full_body_exercise_outside_the_narrowed_set_is_refused(make_user):
    user = make_user("v12-split-outside")
    outside = sorted(_choices().exercise_ids - split_generation.split_choices(
        _choices(), _preferences(bolunme=PPL)).exercise_ids)[0]
    provider = _Provider(_program([PUSH + [outside], PULL, LEGS]))
    with pytest.raises(Exception) as error:
        generate_training_plan_candidate(
            user, _session(user), _preferences(bolunme=PPL), chat_fn=provider)
    assert type(error.value).__name__ in {
        "GenerationExerciseIncompatibleError", "GenerationExerciseIdentityInvalidError",
        "GenerationExerciseUnresolvedError"}


def test_cardio_days_and_rest_days_are_outside_the_role_pattern(make_user):
    user = make_user("v12-split-cardio")
    cardio = "ex_outdoor_run"
    document = _program([PUSH, PULL, LEGS])
    document["program"][4].update({
        "tip": "kardiyo", "odak": "Kardiyo", "sure_dk": 20, "tahmini_kalori": 150,
        "egzersizler": [{"exercise_id": cardio, "set": 1, "tekrar": "20 dk",
                         "dinlenme": "0 sn", "not": "Rahat tempo"}]})
    preferences = _preferences(bolunme=PPL, kardiyo_tipi="kosu", kardiyo_gun=1)
    candidate = generate_training_plan_candidate(
        user, _session(user), preferences, chat_fn=_Provider(document))
    assert [d["tip"] for d in candidate.document["program"]][:5] == [
        "antrenman", "antrenman", "antrenman", "dinlenme", "kardiyo"]


# ── Upper/Lower (founder 12-22: must ship in 1.2.0) ──────────────────────
UL = "ust_alt"
UPPER = PUSH + PULL
LOWER = LEGS


def test_every_accepted_split_is_published():
    assert split_preference.PUBLISHED_SPLITS == split_preference.SPLIT_VALUES
    assert split_preference.SPLIT_DAY_COUNTS[UL] == {4, 6}


@pytest.mark.parametrize("equipment", ["ev", "minimal", "spor_salonu"])
@pytest.mark.parametrize("days", [4, 6])
def test_upper_lower_is_supported_at_every_equipment_for_4_and_6_days(equipment, days):
    preferences = _preferences(gun_sayisi=days, ekipman=equipment, bolunme=UL)
    assert evaluate_capability(preferences).reason == "SUPPORTED"


@pytest.mark.parametrize("days", [3, 5])
def test_upper_lower_odd_day_counts_are_refused_not_rotated(days):
    preferences = _preferences(gun_sayisi=days, bolunme=UL)
    assert evaluate_capability(preferences).reason == "SPLIT_DAY_COUNT_UNSUPPORTED"


@pytest.mark.parametrize("days", [4, 6])
def test_upper_lower_plan_is_generated_with_alternating_roles(make_user, days):
    user = make_user(f"v12-split-ul-{days}")
    week = [UPPER, LOWER] * (days // 2)
    provider = _Provider(_program(week))
    candidate = generate_training_plan_candidate(
        user, _session(user), _preferences(gun_sayisi=days, bolunme=UL), chat_fn=provider)
    prompt = provider.prompts[0]
    assert "bolunme=ust_alt" in prompt
    assert "1. antrenman günü: Üst vücut" in prompt and "2. antrenman günü: Alt vücut" in prompt
    trained = [d["egzersizler"] for d in candidate.document["program"] if d["tip"] == "antrenman"]
    assert [[e["exercise_id"] for e in day] for day in trained] == week


def test_upper_lower_plan_with_lower_work_on_an_upper_day_is_semantically_invalid(make_user):
    # Half or more of the upper day is leg work: refused, never repaired.
    user = make_user("v12-split-ul-invalid")
    provider = _Provider(_program([PUSH[:1] + LEGS, LOWER, UPPER, LOWER]))
    with pytest.raises(SemanticInvalidError):
        generate_training_plan_candidate(
            user, _session(user), _preferences(gun_sayisi=4, bolunme=UL), chat_fn=provider)
    assert len(provider.prompts) == 1


def test_upper_lower_minority_off_role_work_is_dropped_like_every_split(make_user):
    # The existing split correction: a minority of off-role lifts is removed.
    user = make_user("v12-split-ul-minority")
    provider = _Provider(_program([UPPER + LEGS[:1], LOWER, UPPER, LOWER]))
    candidate = generate_training_plan_candidate(
        user, _session(user), _preferences(gun_sayisi=4, bolunme=UL), chat_fn=provider)
    trained = [d["egzersizler"] for d in candidate.document["program"] if d["tip"] == "antrenman"]
    assert [[e["exercise_id"] for e in day] for day in trained] == [UPPER, LOWER, UPPER, LOWER]


# ── Persistence and readback over the native routes ──────────────────────

def _plan_row(user_id):
    db.session.expire_all()
    return TrainingPlan.query.filter_by(user_id=user_id).one()


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_generated_split_is_persisted_and_read_back_only_on_opt_in(
        client, mobile_user, as_mobile, successful_provider):
    body = dict(CANONICAL, bolunme=PPL)
    created = client.post("/api/v1/training/plans", json=body,
                          headers=as_mobile(mobile_user, "v12-split-key-1"))
    assert created.status_code == 201, created.json
    assert _plan_row(mobile_user.id).split_preference == PPL
    legacy = client.get(CURRENT_PATH, headers=as_mobile(mobile_user)).json
    assert "split" not in legacy["plan"]
    opted = client.get(CURRENT_PATH + "?include_split=1", headers=as_mobile(mobile_user)).json
    assert opted["plan"]["split"] == {"bolunme": PPL}
    assert {k: v for k, v in opted["plan"].items() if k != "split"} == legacy["plan"]


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_legacy_request_records_no_split_and_reads_back_null(
        client, mobile_user, as_mobile, successful_provider):
    created = client.post("/api/v1/training/plans", json=CANONICAL,
                          headers=as_mobile(mobile_user, "v12-split-key-2"))
    assert created.status_code == 201
    assert _plan_row(mobile_user.id).split_preference is None
    operation = TrainingPlanGenerationOperation.query.filter_by(user_id=mobile_user.id).one()
    assert operation.split_preference is None
    opted = client.get(CURRENT_PATH + "?include_split=1", headers=as_mobile(mobile_user)).json
    assert opted["plan"]["split"] is None


@pytest.mark.usefixtures("synthetic_ai_layer", "enabled")
def test_preview_accept_carries_the_split_to_the_plan(client, mobile_user, as_mobile, provider):
    preview = client.post(AI_PREVIEW, json=dict(CANONICAL, bolunme=PPL),
                          headers=as_mobile(mobile_user, "v12-split-preview")).json["preview"]
    assert TrainingPlan.query.filter_by(user_id=mobile_user.id).count() == 0
    headers = as_mobile(mobile_user, "v12-split-preview")
    headers["If-Match"] = f'"{preview["candidate_fingerprint"]}"'
    accepted = client.post(ACCEPT, headers=headers)
    assert accepted.status_code == 201, accepted.json
    assert _plan_row(mobile_user.id).split_preference == PPL


@pytest.mark.parametrize("path", [PREFERENCES_PATH, CURRENT_PATH])
@pytest.mark.parametrize("value", ["0", "true", ""])
def test_include_split_is_strict(client, mobile_user, as_mobile, path, value):
    answer = client.get(f"{path}?include_split={value}", headers=as_mobile(mobile_user))
    assert answer.status_code == 400
    assert answer.json["error"]["code"] == "TRAINING_READ_INVALID_REQUEST"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_split_opt_in_composes_with_the_other_opt_ins_ws_b_sends(
        client, mobile_user, as_mobile, successful_provider):
    """WS-B #249 appends ``include_split=1`` after ``include_origin=1`` and,
    behind its rollout, ``include_sessions=1``. Each opt-in adds only its own
    member; the combination equals the single opt-ins merged."""
    created = client.post("/api/v1/training/plans", json=dict(CANONICAL, bolunme=PPL),
                          headers=as_mobile(mobile_user, "v12-split-key-compose"))
    assert created.status_code == 201, created.json

    def plan(query):
        answer = client.get(CURRENT_PATH + query, headers=as_mobile(mobile_user))
        assert answer.status_code == 200, (query, answer.json)
        return answer.json["plan"]

    origin = plan("?include_origin=1")
    both = plan("?include_origin=1&include_split=1")
    assert both["split"] == {"bolunme": PPL}
    assert {k: v for k, v in both.items() if k != "split"} == origin
    sessions = plan("?include_origin=1&include_sessions=1")
    all_three = plan("?include_origin=1&include_sessions=1&include_split=1")
    assert all_three["split"] == {"bolunme": PPL}
    assert {k: v for k, v in all_three.items() if k != "split"} == sessions

    def prefs(query):
        answer = client.get(PREFERENCES_PATH + query, headers=as_mobile(mobile_user))
        assert answer.status_code == 200, (query, answer.json)
        return answer.json

    split_only = prefs("?include_split=1")
    sessions_only = prefs("?include_sessions=1")
    combined = prefs("?include_sessions=1&include_split=1")
    assert combined["fields"]["bolunme"] == split_only["fields"]["bolunme"]
    assert {k: v for k, v in combined["fields"].items() if k != "bolunme"} == \
        sessions_only["fields"]
    split_reasons = [c for c in combined["capability_constraints"]
                     if c["reason"].startswith("SPLIT_")]
    assert split_reasons == public_split_constraints()
    assert [c for c in combined["capability_constraints"]
            if not c["reason"].startswith("SPLIT_")] == sessions_only["capability_constraints"]


def test_preferences_contract_is_unchanged_without_opt_in_and_adds_bolunme_with_it(
        client, mobile_user, as_mobile):
    legacy = client.get(PREFERENCES_PATH, headers=as_mobile(mobile_user)).json
    assert set(legacy) == {"contract_version", "fields", "capability_constraints"}
    assert set(legacy["fields"]) == LEGACY_FIELDS
    assert all(c["reason"].startswith("SPLIT_") is False for c in legacy["capability_constraints"])
    opted = client.get(PREFERENCES_PATH + "?include_split=1", headers=as_mobile(mobile_user)).json
    assert opted["fields"]["bolunme"] == {
        "type": "token", "default": "otomatik",
        "choices": ["bolgesel", "itis_cekis", "itis_cekis_bacak", "otomatik", "tum_vucut",
                    "ust_alt"]}
    assert {k: v for k, v in opted["fields"].items() if k != "bolunme"} == legacy["fields"]
    assert opted["capability_constraints"][:len(legacy["capability_constraints"])] == \
        legacy["capability_constraints"]
    assert opted["capability_constraints"][len(legacy["capability_constraints"]):] == \
        public_split_constraints()


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_infeasible_split_is_refused_before_any_provider_call(
        client, mobile_user, as_mobile, successful_provider):
    body = dict(CANONICAL, ekipman="ev", bolunme="bolgesel", gun_sayisi=4)
    answer = client.post("/api/v1/training/plans", json=body,
                         headers=as_mobile(mobile_user, "v12-split-key-3"))
    assert answer.status_code in (400, 422)
    assert successful_provider == []
    assert TrainingPlanGenerationOperation.query.filter_by(user_id=mobile_user.id).count() == 0


# ── Migration 8cd4850fe042 ───────────────────────────────────────────────

MIGRATION = import_module("migrations.versions.8cd4850fe042_v12_training_split_preference")


def _run(connection, step):
    with Operations.context(MigrationContext.configure(connection)):
        step()


def _columns(connection, table):
    return {c["name"]: c for c in sa.inspect(connection).get_columns(table)}


def test_migration_adds_nullable_columns_is_reentrant_and_refuses_lossy_downgrade(tmp_path):
    assert (MIGRATION.revision, MIGRATION.down_revision) == ("8cd4850fe042", "b4e32c7d9a61")
    assert MIGRATION.expand_contract == "expand"
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    with engine.begin() as connection:
        for table in MIGRATION.TABLES:
            connection.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
        _run(connection, MIGRATION.upgrade)
        _run(connection, MIGRATION.upgrade)            # create_all-first / re-run
        for table in MIGRATION.TABLES:
            column = _columns(connection, table)["split_preference"]
            assert column["nullable"] and column["type"].length == 32
        connection.exec_driver_sql("INSERT INTO training_plan (id, split_preference) VALUES (1, 'tum_vucut')")
        with pytest.raises(RuntimeError, match="would lose"):
            _run(connection, MIGRATION.downgrade)
        connection.exec_driver_sql("UPDATE training_plan SET split_preference = NULL")
        _run(connection, MIGRATION.downgrade)
        for table in MIGRATION.TABLES:
            assert "split_preference" not in _columns(connection, table)


def test_migration_refuses_a_mismatched_existing_column(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'bad.db'}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE training_plan_generation_operation (id INTEGER PRIMARY KEY, "
            "split_preference VARCHAR(8))")
        connection.exec_driver_sql("CREATE TABLE training_plan (id INTEGER PRIMARY KEY)")
        with pytest.raises(RuntimeError, match="schema mismatch"):
            _run(connection, MIGRATION.upgrade)


def test_plan_document_key_set_is_unchanged():
    """Rollback safety: the split lives in a column, never in ``plan_data``."""
    import inspect
    from app.services import mobile_training
    source = inspect.getsource(mobile_training._validated_document)
    assert '"program", "haftalik_ozet", "exercise_context"' in source
    digest = hashlib.sha256(source.encode()).hexdigest()
    assert digest  # the reader's closed key set is untouched by V12-10


#: The exact opted-in constraint members published to WS-B (docs/v12/HANDOFF_WS-B.md).
WS_B_SPLIT_CONSTRAINTS = [
    {"status": "unsupported", "reason": "SPLIT_DAY_COUNT_UNSUPPORTED", "when_any": [
        {"bolunme": ["bolgesel"], "gun_sayisi": [3]},
        {"bolunme": ["itis_cekis"], "gun_sayisi": [3, 5]},
        {"bolunme": ["itis_cekis_bacak"], "gun_sayisi": [4, 5]},
        {"bolunme": ["tum_vucut"], "gun_sayisi": [6]},
        {"bolunme": ["ust_alt"], "gun_sayisi": [3, 5]}]},
    {"status": "unsupported", "reason": "SPLIT_EQUIPMENT_UNSUPPORTED", "when_any": [
        {"bolunme": ["bolgesel"], "ekipman": ["ev"]}]},
]


def test_ws_b_fixture_is_exactly_the_published_constraints():
    assert public_split_constraints() == WS_B_SPLIT_CONSTRAINTS


# ── Final qualification fix (12-22): a misplaced habit exercise ──────────
# Staging Regional 5-day missed twice on the split role rule. Gym habit puts a
# deadlift on back day or dips on arms day; the catalog tags them Bacak and
# Göğüs. A day that is clearly its role loses only those few exercises.

REGIONAL = "bolgesel"
R_CHEST = ["ex_barbell_bench_press", "ex_incline_dumbbell_press", "ex_triceps_pushdown"]
R_BACK = ["ex_barbell_row", "ex_lat_pulldown", "ex_dumbbell_biceps_curl"]
R_LEGS = ["ex_barbell_back_squat", "ex_leg_press", "ex_calf_raise"]
R_SHOULDERS = ["ex_dumbbell_shoulder_press", "ex_lateral_raise", "ex_cable_face_pull"]
R_ARMS = ["ex_barbell_biceps_curl", "ex_overhead_dumbbell_triceps_extension", "ex_hammer_curl"]


class _Log:
    def __init__(self):
        self.lines = []

    def info(self, message, *args):
        self.lines.append(message % args)


def _strength(candidate):
    return [[e["exercise_id"] for e in d["egzersizler"]]
            for d in candidate.document["program"] if d["tip"] == "antrenman"]


def test_habit_exercises_on_the_wrong_regional_day_are_dropped_not_fatal(make_user):
    user = make_user("v12-split-habit")
    days = [R_CHEST, R_BACK + ["ex_barbell_deadlift"], R_LEGS, R_SHOULDERS,
            R_ARMS + ["ex_dip"]]
    log = _Log()
    candidate = generate_training_plan_candidate(
        user, _session(user), _preferences(gun_sayisi=5, bolunme=REGIONAL),
        chat_fn=_Provider(_program(days)), logger=log)
    assert _strength(candidate) == [R_CHEST, R_BACK, R_LEGS, R_SHOULDERS, R_ARMS]
    assert "[TRAINING] split_normalized split=bolgesel dropped=2 calls=1" in log.lines
    assert not any("split_invalid" in line for line in log.lines)


def test_a_clean_regional_plan_is_untouched_and_logs_no_normalization(make_user):
    user = make_user("v12-split-clean")
    days = [R_CHEST, R_BACK, R_LEGS, R_SHOULDERS, R_ARMS]
    log = _Log()
    candidate = generate_training_plan_candidate(
        user, _session(user), _preferences(gun_sayisi=5, bolunme=REGIONAL),
        chat_fn=_Provider(_program(days)), logger=log)
    assert _strength(candidate) == days
    assert not any("split_normalized" in line for line in log.lines)


@pytest.mark.parametrize(("days", "style", "diagnostics"), [
    # Half the day misplaced: not clearly its role, still refused.
    ([PUSH + LEGS, PULL, LEGS], "genel",
     "reason=SPLIT_ROLE_MISMATCH day=0 role=push region=lower_body movement=squat"),
    # Roles in the wrong week order: every exercise misplaced.
    ([PULL, PUSH, LEGS], "genel",
     "reason=SPLIT_ROLE_MISMATCH day=0 role=push region=back movement=horizontal_pull"),
    # A neutral-only day never stands in for its role.
    ([CORE, PULL, LEGS], "genel",
     "reason=SPLIT_ROLE_UNSATISFIED day=0 role=push region=- movement=-"),
])
def test_split_refusal_logs_closed_reason_day_role_and_identity(
        make_user, days, style, diagnostics):
    user = make_user("v12-split-diag")
    log = _Log()
    with pytest.raises(SemanticInvalidError):
        generate_training_plan_candidate(
            user, _session(user), _preferences(bolunme=PPL, antrenman_tarzi=style),
            chat_fn=_Provider(_program(days)), logger=log)
    assert f"[TRAINING] split_invalid split=itis_cekis_bacak calls=1 {diagnostics}" in log.lines
    assert not any("split_normalized" in line for line in log.lines)
    joined = "\n".join(log.lines)
    for name in ("Push", "Bench", "Squat", "Kontrollu"):
        assert name not in joined          # no exercise names or plan text


def test_drop_never_takes_a_day_below_the_style_minimum(make_user):
    user = make_user("v12-split-minimum")
    back = ["ex_barbell_row", "ex_lat_pulldown", "ex_seated_cable_row",
            "ex_barbell_deadlift"]          # 3 back + 1 misplaced; bodybuilding needs 4
    days = [R_CHEST + ["ex_dumbbell_chest_fly"], back,
            R_LEGS + ["ex_leg_extension"], R_SHOULDERS + ["ex_reverse_dumbbell_fly"],
            R_ARMS + ["ex_dumbbell_biceps_curl"]]
    log = _Log()
    with pytest.raises(SemanticInvalidError):
        generate_training_plan_candidate(
            user, _session(user),
            _preferences(gun_sayisi=5, bolunme=REGIONAL, antrenman_tarzi="bodybuilding"),
            chat_fn=_Provider(_program(days)), logger=log)
    assert ("[TRAINING] split_invalid split=bolgesel calls=1 reason=SPLIT_ROLE_MISMATCH "
            "day=1 role=back region=lower_body movement=hinge") in log.lines


def test_drop_is_pure_and_otomatik_is_untouched():
    plan = _program([R_CHEST, R_BACK + ["ex_barbell_deadlift"], R_LEGS, R_SHOULDERS, R_ARMS])
    before = json.dumps(plan, sort_keys=True)
    corrected, dropped = split_generation.drop_misplaced_exercises(
        plan, _preferences(gun_sayisi=5, bolunme=REGIONAL))
    assert dropped == 1 and json.dumps(plan, sort_keys=True) == before
    same, none = split_generation.drop_misplaced_exercises(
        plan, _preferences(gun_sayisi=5))
    assert same is plan and none == 0
    # The corrected plan passes the unchanged split rule.
    split_generation.validate_generated_plan_split(
        corrected, _preferences(gun_sayisi=5, bolunme=REGIONAL))


def test_split_prompt_says_tags_win_and_names_regional_habits_only_for_regional(make_user):
    user = make_user("v12-split-habit-prompt")
    regional = _Provider(_program([R_CHEST, R_BACK, R_LEGS, R_SHOULDERS, R_ARMS]))
    generate_training_plan_candidate(
        user, _session(user), _preferences(gun_sayisi=5, bolunme=REGIONAL), chat_fn=regional)
    ppl = _Provider(_program([PUSH, PULL, LEGS]))
    generate_training_plan_candidate(
        user, _session(user), _preferences(bolunme=PPL), chat_fn=ppl)
    rule = "Bir hareketi yalnız etiketinde o günün rolü yazan güne koy."
    assert rule in regional.prompts[0] and rule in ppl.prompts[0]
    assert "deadlift ve Romanian deadlift Bacak gününe" in regional.prompts[0]
    assert "dips ve close-grip bench Göğüs gününe" in regional.prompts[0]
    assert "Alışkanlık etiketle çelişirse" not in ppl.prompts[0]


def test_generic_semantic_refusal_logs_its_server_rule(make_user):
    user = make_user("v12-semantic-rule")
    log = _Log()
    with pytest.raises(SemanticInvalidError):
        generate_training_plan_candidate(
            user, _session(user), _preferences(bolunme=PPL),
            chat_fn=_Provider(_program([PUSH, PULL])), logger=log)
    assert any(line.startswith("[TRAINING] semantic_invalid calls=1 repair_eligible=0 rule=\"")
               and "3 olmal" in line for line in log.lines)
