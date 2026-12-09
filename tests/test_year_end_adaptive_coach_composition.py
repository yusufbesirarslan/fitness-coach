"""Year-end full-product activation: AI_ADAPTIVE_PLAN_CONTEXT + plan-change tools.

Both switches go ON in one release (founder D2=ON). The adaptive authority says
"never override volume/intensity decisions"; the plan-change policy accepts an
explicit user edit ("setleri 4 yap"). The combined prompt states the precedence
once; the three other compositions stay byte-identical to the shipped ones.
"""
from app.prompts import system


def _shipped(language, adaptive, tools):
    prompt = system.ADAPTIVE_COACH_SYSTEM_PROMPT if adaptive else system.COACH_SYSTEM_PROMPT
    if adaptive:
        prompt += "\n\n" + system.COACH_PUBLIC_RESPONSE_POLICY
    if tools:
        prompt += "\n\n" + system.PLAN_MUTATION_POLICY
    return prompt + "\n\n" + system.COACH_LANG_DIRECTIVE[system.coach_lang(language)]


def test_other_compositions_are_unchanged():
    for language in ("tr", "en"):
        for adaptive, tools in ((False, False), (False, True), (True, False)):
            assert system.build_coach_system(
                language, adaptive_plan_context=adaptive, plan_mutation_tools=tools,
            ) == _shipped(language, adaptive, tools)


def test_combined_composition_states_edit_precedence_once():
    for language in ("tr", "en"):
        prompt = system.build_coach_system(
            language, adaptive_plan_context=True, plan_mutation_tools=True)
        assert prompt.count(system.ADAPTIVE_EDIT_PRECEDENCE) == 1
        policy_at = prompt.index(system.PLAN_MUTATION_POLICY)
        assert prompt.index(system.ADAPTIVE_EDIT_PRECEDENCE) > policy_at
        assert prompt.endswith(system.COACH_LANG_DIRECTIVE[language])
        # The adaptive authority itself is unchanged.
        assert prompt.startswith(system.ADAPTIVE_COACH_SYSTEM_PROMPT)


def test_precedence_never_grants_proactive_edits():
    text = system.ADAPTIVE_EDIT_PRECEDENCE
    assert "AÇIKÇA" in text and "onay kapısı" in text
    assert "TEK BAŞINA plan düzenleme yetkisi VERMEZ" in text
