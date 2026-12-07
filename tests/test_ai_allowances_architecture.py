"""Structural gates for MON-02-BE-03A noninterference."""
import ast
from pathlib import Path

from app.feature_flags import FLAGS_BY_KEY

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "app/services/ai_allowances"
# Financial writes still belong only to service.py; approved domain seams use
# execution.py. Native Training keeps exactly its original allowance adapter.
ALLOWED_IMPORTERS = {
    "app/__init__.py", "app/config.py", "app/services/ai_launch.py", "app/blueprints/mobile_ai_allowances.py", "app/blueprints/mobile_menu.py",
    "app/blueprints/coach.py", "app/cli.py", "app/services/mobile_training_generation/allowance.py",
    "app/services/ai_coach.py", "app/services/ai_nutrition.py", "app/services/ai_pipeline.py",
    "app/services/ai_provider_call.py", "app/services/menu_analysis.py", "app/services/menu_extract.py",
    "app/services/memory_manager.py", "app/services/mobile_pump_checks/service.py",
    "app/services/mobile_pump_check_comparisons/service.py", "app/services/nutrition_native/plan.py",
    "app/services/nutrition_plan_generation.py", "app/services/premium.py",
    "app/services/training_generation/service.py", "app/services/training_plan_replacement/generation.py",
    "app/services/training_plan_replacement/service.py", "app/services/plan_mutation/service.py",
    "app/services/workout_completion/service.py",
    # #547 F-TCQA-01: the native Coach route marks its own spend-refusal
    # answer (``execution.answer_spend_refusal``); #547 F-FSRQ-01 adds ONLY
    # ``execution.record_refused_before_reservation`` (both pinned below).
    "app/blueprints/mobile_coach.py",
}


def _python(root):
    return [p for p in root.rglob("*.py") if "__pycache__" not in p.parts]


def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            yield node.module, [a.name for a in node.names]
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, []


def test_only_qualified_domain_seams_import_allowance_execution():
    importers = set()
    for path in _python(ROOT / "app") + _python(ROOT / "fitx_mcp"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith("app/services/ai_allowances/"):
            continue
        for module, names in _imports(ast.parse(path.read_text(encoding="utf-8"))):
            if module.startswith("app.services.ai_allowances") or (
                    module == "app.services" and "ai_allowances" in names):
                importers.add(rel)
    assert importers == ALLOWED_IMPORTERS


def test_native_coach_route_uses_only_the_spend_answer_marker_and_refusal_receipt():
    source = (ROOT / "app/blueprints/mobile_coach.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = [(m, n) for m, n in _imports(tree) if "ai_allowances" in m or "ai_allowances" in n]
    assert imported and set(map(lambda i: (i[0], tuple(i[1])), imported)) == {
        ("app.services.ai_allowances", ("execution",))}
    used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name) and node.value.id == "allowance_execution"}
    assert used == {"answer_spend_refusal", "record_refused_before_reservation"}


def test_legacy_quota_shim_uses_execution_readiness_and_never_writes_ledger():
    source = (ROOT / "app/services/premium.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert "from app.services.ai_allowances import execution" in source
    assert not any(module.endswith("ai_allowances.service") for module, _ in _imports(tree))
    assert "AiAllowanceBucket" not in source and "AiUsageReservation" not in source


def test_ledger_never_reads_legacy_premium_env_or_logs():
    banned_names = {"is_premium", "user_metadata", "environ", "getenv", "logger", "logging", "print"}
    for path in _python(PACKAGE):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        banned = banned_names - ({"logger"} if path.name == "execution.py" else set())
        assert not (banned & (names | attrs)), path.name
        assert not any(m in ("os", "logging") for m, _ in _imports(tree)), path.name


def test_only_source_installer_constructs_policy():
    """Approved quantities have one source installer, never an env/client channel."""
    constructors = []
    for path in _python(ROOT / "app"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))
                    and getattr(node.func, "id", getattr(node.func, "attr", None)) in (
                        "AllowancePolicy", "ScopePolicy", "CampaignPolicy")):
                constructors.append(path.relative_to(ROOT).as_posix())
    assert constructors == ["app/services/ai_allowances/launch_policy.py"] * 5
    config = ast.parse((ROOT / "app/config.py").read_text(encoding="utf-8"))
    writes = [node for node in ast.walk(config) if isinstance(node, ast.Assign)
              and any(isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                      and t.slice.value == "AI_ALLOWANCE_POLICY" for t in node.targets)]
    assert len(writes) == 1
    value = writes[0].value
    assert isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
    assert value.func.id == "installed_policy" and not value.args and not value.keywords
    # Only reviewed source can install the founder-approved finite values.
    launch = ast.parse((PACKAGE / "launch_policy.py").read_text(encoding="utf-8"))
    approved = [n for n in launch.body if isinstance(n, ast.AnnAssign)
                and isinstance(n.target, ast.Name) and n.target.id == "APPROVED_POLICY"]
    assert len(approved) == 1 and isinstance(approved[0].value, ast.Name)
    assert approved[0].value.id == "LAUNCH_V1_POLICY"
    from app.services.ai_allowances.launch_policy import LAUNCH_V1_POLICY
    assert LAUNCH_V1_POLICY.refund_unusable_results is True


def test_rollout_flag_is_registered_dark():
    flag = FLAGS_BY_KEY["AI_ALLOWANCE_LEDGER_ENABLED"]
    assert flag.default is False and flag.lifecycle == "shipped_dark"
    assert set(flag.depends_on) == {"MOBILE_AUTH_ENABLED", "APPLE_SUBSCRIPTIONS_ENABLED"}


def test_route_is_flag_gated_outside_authentication():
    tree = ast.parse((ROOT / "app/blueprints/mobile_ai_allowances.py").read_text(encoding="utf-8"))
    view = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "ai_allowances_read")
    decorators = [ast.unparse(d) for d in view.decorator_list]
    assert decorators == ["bp.get('/ai/allowances')", "_rollout_gated", "require_mobile_auth"]
    reads = {n.attr for n in ast.walk(view) if isinstance(n, ast.Attribute)}
    assert not reads & {"args", "json", "form", "headers", "values", "get_json", "cookies"}
