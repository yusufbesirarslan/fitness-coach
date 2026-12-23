"""Release 1.2.0 (founder GO 2026-12-23): Coach never claims a health integration.

The app has no Apple Health or Health Connect integration and the server builds
no daily-activity block, but the Coach prompt promised both. Every composition
that reaches a provider must now say the integrations do not exist.
"""
import itertools
import re
from pathlib import Path

import pytest

from app.prompts.system import (
    CAPABILITY_REQUEST_ORDER, COACH_SYSTEM_PROMPT, build_coach_system)
from app.services import ai_coach
from app.services.prompt_builder import build_bedrock_system, build_openai_messages

APP = Path(__file__).resolve().parents[1] / "app"
INTEGRATION = re.compile(
    r"apple health|apple sağlık|healthkit|health connect|google fit|apple watch", re.IGNORECASE)
RULE = next(line for line in COACH_SYSTEM_PROMPT.splitlines() if INTEGRATION.search(line))
COMPOSITIONS = [
    dict(adaptive_plan_context=adaptive, plan_mutation_tools=tools,
         capability_requests=requests, plan_edit_settings_pointer=pointer)
    for adaptive, tools, requests, pointer in itertools.product(
        (False, True), (False, True), ((), CAPABILITY_REQUEST_ORDER), (False, True))]


def test_the_rule_denies_both_integrations_and_the_activity_data():
    assert "Apple Health" in RULE and "Health Connect" in RULE and "1.2.0" in RULE
    assert "entegrasyonu YOKTUR" in RULE
    assert "adım, mesafe veya yakılan kalori verisi sana sağlanmaz" in RULE
    for claim in ("mevcut olduğunu", "bağlanabileceğini", "senkronize ettiğini", "yakında geleceğini"):
        assert claim in RULE.split("ASLA söyleme")[0]


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("options", COMPOSITIONS)
def test_every_composition_carries_only_the_denial(language, options):
    prompts = (
        build_coach_system(language, **options),
        build_bedrock_system("", language, **options),
        build_bedrock_system("ctx", language, prompt_cache=True, **options)[0]["text"],
        build_openai_messages(language, "", [], "q", **options)[0]["content"],
    )
    for prompt in prompts:
        assert [line for line in prompt.splitlines() if INTEGRATION.search(line)] == [RULE]
        assert "GÜNLÜK AKTİVİTE" not in prompt


def test_no_tool_description_names_a_health_integration():
    assert not INTEGRATION.search(repr(ai_coach._COACH_TOOL_DEFS))


def test_no_other_model_facing_source_names_one():
    """Prompts, context builders and tools: the denial is the only mention."""
    sources = [*(APP / "prompts").glob("*.py"), *(APP / "services").glob("coach*.py"),
               *(APP / "services" / "coach_plan_tools").glob("*.py"),
               *(APP / "services").glob("*context*.py"), APP / "services" / "ai_coach.py"]
    hits = [line for path in sources
            for line in path.read_text(encoding="utf-8").splitlines() if INTEGRATION.search(line)]
    assert hits == [RULE]
