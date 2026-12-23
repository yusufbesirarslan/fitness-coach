"""Release 1.2.0: with in-chat offers closed (#646), an owner without the Coach
plan editing grant is told where to grant it, only for an explicit request.

The pointer block is composed into the system prompt only while offers are
closed, the Training write capability is missing yet grantable this turn, and
no plan tools or request enum apply. A granted owner, a confirm/cancel turn,
offers reopened, or the flag off all keep the prompt unchanged.
"""
from app.prompts import system
from app.services import ai_coach
from app.services.coach_plan_tools import capability_request as request_tool
from tests.test_coach_capability_offers_closed import _granted_training, _missing_training
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    OWNER, coach_turn, flag_on,
)

POINTER = system.PLAN_EDIT_SETTINGS_POINTER


def test_the_pointer_names_the_shipped_settings_path_in_both_languages():
    assert "Ayarlar → Gizlilik ve veriler → Yapay zekâ paylaşım izinleri → Koç plan düzenleme" in POINTER
    assert "Settings → Privacy & data → AI sharing permissions → Coach plan editing" in POINTER


def test_the_composition_is_unchanged_without_the_pointer():
    for lang in ("tr", "en"):
        assert POINTER not in system.build_coach_system(lang)
        assert system.build_coach_system(lang) == system.build_coach_system(
            lang, plan_edit_settings_pointer=False)


def test_plan_tools_or_a_request_enum_win_over_the_pointer():
    with_tools = system.build_coach_system(
        "en", plan_mutation_tools=True, plan_edit_settings_pointer=True)
    with_enum = system.build_coach_system(
        "en", capability_requests=("training_plan_write",), plan_edit_settings_pointer=True)
    assert POINTER not in with_tools and POINTER not in with_enum
    assert POINTER in system.build_coach_system("en", plan_edit_settings_pointer=True)


def test_a_missing_grant_gets_the_pointer_while_offers_are_closed(
        app, flag_on, coach_turn, monkeypatch):
    _missing_training(monkeypatch)
    with coach_turn():
        assert ai_coach._plan_edit_settings_pointer(OWNER) is True
        assert POINTER in ai_coach._build_bedrock_system("", "en", user_id=OWNER)


def test_reopened_offers_use_the_request_tool_not_the_pointer(
        app, flag_on, coach_turn, monkeypatch):
    _missing_training(monkeypatch)
    monkeypatch.setattr(request_tool, "CAPABILITY_OFFERS_OPEN", True)
    with coach_turn():
        assert ai_coach._plan_edit_settings_pointer(OWNER) is False
        assert POINTER not in ai_coach._build_bedrock_system("", "en", user_id=OWNER)


def test_a_granted_owner_gets_no_pointer(app, flag_on, coach_turn, monkeypatch):
    _granted_training(monkeypatch)
    with coach_turn():
        assert ai_coach._plan_edit_settings_pointer(OWNER) is False
        assert POINTER not in ai_coach._build_bedrock_system("", "en", user_id=OWNER)


def test_no_owner_or_flag_off_gets_no_pointer(app, coach_turn, monkeypatch):
    _missing_training(monkeypatch)
    with coach_turn():
        assert ai_coach._plan_edit_settings_pointer(None) is False
        assert ai_coach._plan_edit_settings_pointer(OWNER) is False


def test_a_fault_answers_false(app, flag_on, coach_turn, monkeypatch):
    _missing_training(monkeypatch)

    def boom(_owner):
        raise RuntimeError("unreadable")

    monkeypatch.setattr(request_tool, "missing", boom)
    with coach_turn():
        assert ai_coach._plan_edit_settings_pointer(OWNER) is False
