"""Preflight: authorization document + effective runtime report must agree.

Nothing here contacts staging; it validates documents the authorized
operator steps produce (inspect_runtime.py output) against the founder's
authorization. Every mismatch is a refusal.
"""
import datetime
import re

SCOPE_ID = "V12-T1-SCOPE-B"
SHA = re.compile(r"^[0-9a-f]{40}$")
REQUIRED_AUTH = ("scope", "candidate_sha", "base_url", "ceiling", "accounts", "heavy_model",
                 "light_model", "server_limits", "utc_date", "window_end_utc",
                 "approval_record", "nutrition_generation_request")


def check_authorization(auth, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    problems = [f"authorization missing {k}" for k in REQUIRED_AUTH if k not in auth]
    if problems:
        return problems
    if auth["scope"] != SCOPE_ID:
        problems.append("authorization is not for Scope B (Tier 1)")
    if not SHA.match(str(auth["candidate_sha"])):
        problems.append("candidate_sha must be 40 lowercase hex")
    if auth["ceiling"] != 400:
        problems.append("ceiling must be exactly 400")
    accounts = auth["accounts"]
    if len(accounts) != 7 or len(set(accounts)) != 7:
        problems.append("exactly 7 distinct synthetic accounts are required")
    if now.date().isoformat() != auth["utc_date"]:
        problems.append("run must start on the authorized UTC date")
    end = datetime.datetime.fromisoformat(auth["window_end_utc"].replace("Z", "+00:00"))
    if end.date().isoformat() != auth["utc_date"]:
        problems.append("window must end on the same UTC date (daily spend counters)")
    if now >= end:
        problems.append("authorized window has ended")
    return problems


def check_runtime(report, auth):
    """Effective settings read inside the running web container."""
    problems = []

    def expect(name, actual, wanted):
        if actual != wanted:
            problems.append(f"{name}: effective {actual!r}, required {wanted!r}")

    expect("revision", report.get("revision"), auth["candidate_sha"])
    expect("routing", report.get("routing"), "claude55")
    expect("heavy_model", report.get("heavy_model"), auth["heavy_model"])
    expect("light_model", report.get("light_model"), auth["light_model"])
    expect("bedrock_enabled", report.get("bedrock_enabled"), True)
    expect("bedrock_max_retries", report.get("bedrock_max_retries"), 0)
    expect("openai_max_retries", report.get("openai_max_retries"), 0)
    expect("max_attempts", report.get("max_attempts"), {"bedrock": 1, "openai": 1})
    expect("ai_recovery_enabled", report.get("ai_recovery_enabled"), False)
    expect("spend_guard_enabled", report.get("spend_guard_enabled"), True)
    expect("spend_guard_redis_configured", report.get("spend_guard_redis_configured"), True)
    expect("coach_tool_loop_cap", report.get("coach_tool_loop_cap"), 5)
    expect("ai_chat_quota_enabled", report.get("ai_chat_quota_enabled"), False)
    limits = report.get("spend_limits") or {}
    for key, wanted in auth["server_limits"].items():
        expect(f"spend_limits[{key}]", limits.get(key), wanted)
    heavy_day = limits.get("global/heavy/d")
    light_day = limits.get("global/light/d")
    if not isinstance(heavy_day, int) or not isinstance(light_day, int) or light_day <= 0 \
            or heavy_day <= 0 or heavy_day + light_day > auth["ceiling"]:
        problems.append("server heavy/day + light/day must be positive and <= the ceiling "
                        "(a 0 limit means UNLIMITED in ai_spend_guard)")
    flags = report.get("flags_env") or {}
    expect("AI_COACH_PLAN_MUTATION_TOOLS_ENABLED", flags.get("AI_COACH_PLAN_MUTATION_TOOLS_ENABLED"), "1")
    # ai_launch.require_runtime / allowance readiness: without all of these the
    # server answers 403 to EVERY Coach turn (local rehearsal 2026-12-19).
    for name in ("AI_ALLOWANCE_LEDGER_ENABLED", "AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED",
                 "AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED", "ACCOUNT_ELIGIBILITY_ENABLED",
                 "MOBILE_AUTH_ENABLED"):
        expect(name, flags.get(name), "1")
    if flags.get("AI_MEMORY_ENABLED") == "1":
        problems.append("AI_MEMORY_ENABLED must be off (history replay)")
    if flags.get("AI_COACH_CONVERSATION_CONTEXT") == "1":
        problems.append("AI_COACH_CONVERSATION_CONTEXT must be off (history replay)")
    if not report.get("soft_error_texts"):
        problems.append("soft_error_texts missing (reply_kept cannot be scored)")
    return problems


def check_allowances(remaining, turns, seeded):
    """remaining: {account: {feature: n}}; turns/seeded: {account: int} needed."""
    problems = []
    for account, features in sorted(remaining.items()):
        if features.get("coach", 0) < turns[account]:
            problems.append(f"{account}: {features.get('coach', 0)} Coach turns left, "
                            f"{turns[account]} needed")
        if features.get("nutrition_generation", 0) < seeded.get(account, 0):
            problems.append(f"{account}: no Nutrition plan generation left")
    return problems


def check_equivalence(states):
    """states: {account: transport.equivalence(account)} — all must match."""
    problems = []
    reference = None
    for account, state in sorted(states.items()):
        if state["history"][1] not in (0,):
            problems.append(f"{account}: Coach history not empty")
        if not state["nutrition_present"]:
            problems.append(f"{account}: no saved Nutrition plan")
        key = (state["consent"], state["training"])
        if reference is None:
            reference = key
        elif key != reference:
            problems.append(f"{account}: consent/Training state differs from the first account")
    return problems
