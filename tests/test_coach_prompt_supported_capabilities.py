"""Release 1.2.0 (founder GO 2026-12-23): Coach never claims a health integration.

The app has no Apple Health or Health Connect integration and the server builds
no daily-activity block, but the Coach prompt promised both. Every composition
that reaches a provider must now say the integrations do not exist.
"""
import ast
import itertools
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.prompts.system import (
    CAPABILITY_REQUEST_ORDER, COACH_SYSTEM_PROMPT, build_coach_system)
from app.services import ai_coach, coach_plan_tools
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


# ── Founder GO "FINAL COACH PROMPT ACCURACY REMEDIATION" (2026-12-23) ────────
# The prompt promises only what the Coach tool registry can do in 1.2.0.

BASE_TOOLS = {tool["name"] for tool in ai_coach._COACH_TOOL_DEFS}
PLAN_TOOLS = coach_plan_tools.PLAN_WRITE_TOOL_NAMES | {coach_plan_tools.READ_PLAN_TOOL}
REQUEST_TOOL = coach_plan_tools.capability_request.REQUEST_CAPABILITY_TOOL
ALL_TOOLS = (BASE_TOOLS | PLAN_TOOLS | coach_plan_tools.nutrition.TOOL_NAMES
             | ai_coach.RETIRED_COACH_TOOLS | {REQUEST_TOOL})
RETIRED_CLAIMS = (
    "HEM okuma HEM yazma", "manage_user_memory", "sakla/oku", "otomatik rapor sun",
    "Haftalık rapor günlerinde", "geçmiş metriklerini (kalori", "HER istekte",
    "statik besin tablosu")


def _publishable(options):
    names = BASE_TOOLS - {"manage_user_memory"}
    if options["plan_mutation_tools"]:
        names |= PLAN_TOOLS
    if options["capability_requests"]:
        names |= {REQUEST_TOOL}
    return names


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("options", COMPOSITIONS)
def test_every_composition_names_only_tools_it_can_be_given(language, options):
    prompt = build_coach_system(language, **options)
    named = {name for name in ALL_TOOLS if re.search(rf"\b{name}\b", prompt)}
    assert named and named <= _publishable(options), named - _publishable(options)
    # Every `x` the text calls a tool is a real one.
    assert set(re.findall(r"`(\w+)` arac", prompt)) <= named
    assert not [claim for claim in RETIRED_CLAIMS if claim in prompt]


def test_memory_tool_is_never_published_even_inside_a_coach_operation(monkeypatch):
    authority = SimpleNamespace(owner=1, feature="coach")
    monkeypatch.setattr(ai_coach.ai_consent, "current_operation", lambda: authority)
    monkeypatch.setattr(ai_coach.ai_consent, "qualified_coach_helpers",
                        lambda _authority: frozenset({"nutrition", "vision"}))
    assert ai_coach._qualified_composite_tool(1, "fetch_nutrition_and_stage_log")
    assert not ai_coach._qualified_composite_tool(1, "manage_user_memory")


def _line(start):
    line, = [x for x in COACH_SYSTEM_PROMPT.splitlines() if x.startswith(start)]
    return line


def test_each_unsupported_capability_is_denied():
    opening = COACH_SYSTEM_PROMPT.splitlines()[0]
    assert "doğrudan erişimin YOKTUR" in opening and "Sunulmayan bir aracın" in opening
    memory = _line("- Tercih, hedef, ekipman")
    assert "KAYDEDEMEZ ve GÜNCELLEYEMEZSİN" in memory
    assert "kaydettim" in memory.split("ASLA söyleme")[0]
    reports = _line("- Otomatik veya zamanlanmış rapor")
    assert "GÖNDEREMEZSİN" in reports and "vaat etme" in reports
    history = _line("- Geçmiş kalori, makro ve kilo")
    assert "SORGULAYAMAZSIN" in history and "bağlamda verilmiş" in history


def test_supported_context_logging_and_plan_tools_are_kept():
    for kept in ("[KULLANICI PROFİLİ & HAFIZA]", "[HAFTALIK CHECK-IN TRENDİ]",
                 "günlüğüne kaydettiği değerler", "dietary_restrictions", "banned_movements",
                 "`fetch_nutrition_and_stage_log`", "`confirm_and_commit_meal_log`",
                 "`stage_workout_log`", "`confirm_and_commit_workout_log`",
                 "`cancel_pending_log`", "`query_fitx_metrics`"):
        assert kept in COACH_SYSTEM_PROMPT, kept
    planned = build_coach_system("en", plan_mutation_tools=True)
    assert "`get_current_training_plan`" in planned
    assert "`propose_training_plan_changes`" in planned


def _calls(name):
    """(file, keyword names → source) of every ``name(...)`` construction in app/."""
    found = []
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == name:
                found.append((path.name, {k.arg: ast.unparse(k.value) for k in node.keywords}))
    return found


def test_the_metrics_line_matches_what_the_tool_reads():
    """If a writer changes, the tool may cover more: revisit the prompt line."""
    line = _line("- `query_fitx_metrics`")
    assert "su miktarı" in line and "İÇERMEZ" in line
    assert "kalori" not in line and "kilo" not in line
    # weight_kg reads WeeklyLog, written only by the retired website.
    assert [name for name, _ in _calls("WeeklyLog")] == ["tracking.py"]
    # volume_lifted sums WorkoutLog; a completed app workout writes volume 0.
    volumes = dict((name, kw["volume"]) for name, kw in _calls("WorkoutLog"))
    assert set(volumes) == {"ai_coach.py", "service.py"} and volumes["service.py"] == "0"
