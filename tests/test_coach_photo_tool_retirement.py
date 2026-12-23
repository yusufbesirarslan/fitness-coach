"""Founder GO "COACH PHOTO TOOL RETIREMENT" (2026-12-23).

The Coach photo tool (``analyze_gym_photo``) took an object key from the
model, read the owner's stored photo, sent it to a vision model under the
Coach grant and recorded today's workout. The 1.2.0 Coach client shares no
image, and the Coach permission text does not cover Pump Check photos.

The tool is DELETED, not switched off. It has no definition, executor,
privacy projection or system-prompt line. A stale or forged call is refused
before any consent, storage, provider or database work. Standalone Pump Check
analysis and comparison are unchanged.
"""
import ast
import json
from pathlib import Path

import pytest

from app.extensions import db
from app.models import PumpCheck, WorkoutCompletionDay, WorkoutLog, WorkoutSession
from app.services import ai_coach, ai_consent

ROOT = Path(__file__).resolve().parents[1]
TOOL = "analyze_gym_photo"


def _names(defs):
    return {tool.get("name") or tool["function"]["name"] for tool in defs}


def test_the_photo_tool_is_deleted_not_switched_off():
    assert ai_coach.RETIRED_COACH_TOOLS == frozenset({TOOL})
    assert TOOL not in _names(ai_coach._COACH_TOOL_DEFS)
    assert TOOL not in _names(ai_coach.COACH_TOOLS)
    assert TOOL not in _names(ai_coach.COACH_TOOLS_ANTHROPIC)
    assert TOOL not in ai_coach._UNQUALIFIED_D1_TOOLS
    for gone in ("_tool_analyze_gym_photo", "_parse_photo_validation", "_reward_fields",
                 "_bedrock_validate_image", "s3_helper"):
        assert not hasattr(ai_coach, gone), gone


def test_no_source_can_publish_or_run_it():
    """The name survives only as the refusal constant; no code reads a photo for Coach."""
    for path in sorted((ROOT / "app").rglob("*.py")):
        text = path.read_text()
        if TOOL in text:
            assert path == ROOT / "app" / "services" / "ai_coach.py", path
    source = (ROOT / "app" / "services" / "ai_coach.py").read_text()
    tree = ast.parse(source)
    literals = [node for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and node.value == TOOL]
    assert len(literals) == 1  # RETIRED_COACH_TOOLS only
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    for forbidden in ("s3_helper", "_bedrock_validate_image", "get_object_bytes"):
        assert forbidden not in names and forbidden not in attributes, forbidden
    privacy = (ROOT / "app" / "services" / "coach_privacy.py").read_text()
    assert TOOL not in privacy


def test_no_prompt_tells_the_model_about_a_photo_tool():
    for path in sorted((ROOT / "app" / "prompts").rglob("*.py")):
        text = path.read_text()
        assert TOOL not in text, path
        assert "S3 anahtar" not in text, path


def test_a_vision_qualified_coach_operation_publishes_no_photo_tool(app, make_user, monkeypatch):
    """The launched Coach policy still lists vision; the deletion is what closes it."""
    from app.services.ai_spend_guard import subject_scope
    from app.services.ai_consent_disclosures import LAUNCH_VERSIONS
    assert "vision" in ai_consent.POLICIES[LAUNCH_VERSIONS["coach.conversation"]].nested_features
    owner = make_user("coach-photo-retired").id
    authority = ai_consent.OperationAuthority(owner, "coach", 1, "synthetic")
    monkeypatch.setattr(ai_consent, "current_operation", lambda: authority)
    monkeypatch.setattr(ai_consent, "qualified_coach_helpers",
                        lambda operation: ("nutrition", "vision"))
    with subject_scope(owner):
        published = _names(ai_coach._coach_tool_defs_for_call(owner))
    assert "fetch_nutrition_and_stage_log" in published  # qualification is real
    assert TOOL not in published


def _forbid(monkeypatch, target, name):
    def refuse(*args, **kwargs):
        raise AssertionError(f"retired Coach photo tool reached {name}")
    monkeypatch.setattr(target, name, refuse)


@pytest.mark.parametrize("arguments", [
    "own_key", "foreign_key", "empty", "malformed"])
@pytest.mark.parametrize("in_operation", [False, True])
def test_a_forged_call_reads_no_photo_and_changes_nothing(app, make_user, monkeypatch,
                                                          arguments, in_operation):
    import s3_helper
    from app.services import ai, gamification, workout_completion
    from app.services.workout_completion import service as completion_service
    user = make_user(f"forged-photo-{arguments}-{in_operation}")
    owner = user.id
    payload = {
        "own_key": json.dumps({"s3_key": f"pump-checks/{owner}/2026/12/x.jpg"}),
        "foreign_key": json.dumps({"s3_key": f"pump-checks/{owner + 1}/2026/12/x.jpg"}),
        "empty": "{}",
        "malformed": "{not json",
    }[arguments]
    for target, name in ((s3_helper, "get_object_bytes"), (s3_helper, "is_enabled"),
                         (s3_helper, "media_type_for_key"), (ai, "_bedrock_validate_image"),
                         (ai_consent, "authorize_operation"), (ai_consent, "fence"),
                         (workout_completion, "complete_workout"),
                         (completion_service, "complete_workout"),
                         (gamification, "award_xp"), (gamification, "log_activity")):
        _forbid(monkeypatch, target, name)
    monkeypatch.setattr(ai_coach, "BEDROCK_ENABLED", True)
    monkeypatch.setattr(ai_coach, "_anthropic", object())

    if in_operation:
        monkeypatch.setattr(ai_consent, "qualified_coach_helpers",
                            lambda operation: ("nutrition", "vision"))
        with ai_consent.operation_scope(ai_consent.OperationAuthority(owner, "coach", 1, "synthetic")):
            raw = ai_coach._dispatch_coach_tool(owner, TOOL, payload)
    else:
        raw = ai_coach._dispatch_coach_tool(owner, TOOL, payload)

    assert json.loads(raw) == {"status": "unavailable", "message": "Tool unavailable."}
    from app.services import coach_privacy
    assert json.loads(coach_privacy.tool_result(TOOL, raw, user_id=owner)) == {"status": "error"}
    db.session.rollback()
    for model in (PumpCheck, WorkoutCompletionDay, WorkoutLog, WorkoutSession):
        assert model.query.filter_by(user_id=owner).count() == 0, model.__name__


def test_standalone_pump_check_vision_is_unchanged():
    """The retirement touches Coach only: Pump Check keeps its own route and grant."""
    from app.services import ai_launch
    from app.services.ai_consent_disclosures import LAUNCH_VERSIONS
    assert ai_launch.NATIVE_ENDPOINTS["mobile_api.create_pump_check"] == "vision"
    assert ai_consent.BINDINGS["vision"][0] == "pump_check.analysis"
    assert LAUNCH_VERSIONS["pump_check.analysis"] == "d1-closure02-pump-check-candidate"
