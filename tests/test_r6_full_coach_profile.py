"""R6 full-Coach release profile (AXISAI-FULL-COACH-R6-RECOVERY-01).

The protected web and worker no longer prove "Coach plan tools always closed";
they prove "the loaded Coach state equals this revision's reviewed source
profile" (`scripts/r6_coach_attestation.py` PLAN_TOOLS_ACTIVE). Everything else
about R6 is unchanged: per-process attestation, fail-closed boot on any
mismatch, web/worker agreement, registration admission and the transaction's
deploy/rollback ordering.

The profile reaches each protected actor as a Compose literal of the SAME
revision (slot web + main worker), which outranks the shared `.env`. The shared
`.env` is never written by the release, so a previous revision recreated from
its own Compose file keeps its own (closed) profile: no ordering window exists
in which an older revision is restarted under the newer profile.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from flask import Flask

from scripts import r6_coach_attestation as coach
from scripts import web_slot_runtime as rt
from tests.test_r6_deploy_transaction import CAND, Recorder, host, tx

ROOT = Path(__file__).resolve().parents[1]
FLAG = "AI_COACH_PLAN_MUTATION_TOOLS_ENABLED"
HEADS = ["ad17de1e0001"]
IMAGE = "sha256:" + "3" * 64
STARTED = "2026-01-01T00:00:00.123456789Z"
_ABSENT = object()


# ── the profile is one reviewed source literal, bound everywhere ─────────────

def _compose(name):
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def test_profile_is_a_boolean_literal_of_this_revision():
    assert coach.PLAN_TOOLS_ACTIVE is True
    assert coach.VERSION == "r6-coach-profile-v2"
    assert coach.PROFILE_ENV == "1" and coach.PROFILE_EVENT == "true"


def test_slot_web_and_worker_compose_carry_the_profile_literal():
    slot_env = _compose("docker-compose.web-slot.yml")["services"]["web"]["environment"]
    worker_env = _compose("docker-compose.yml")["services"]["worker"]["environment"]
    assert slot_env[FLAG] == worker_env[FLAG] == coach.PROFILE_ENV
    assert (rt.COACH_PROFILE_KEY, rt.COACH_PROFILE_VALUE) == (FLAG, coach.PROFILE_ENV)
    assert FLAG in rt.SLOT_OWNED_ENVIRONMENT
    # Only the protected actors carry it; the legacy main web keeps .env.
    assert FLAG not in (_compose("docker-compose.yml")["services"]["web"].get("environment") or {})


CONVERSATIONS = "FITX_COACH_CONVERSATIONS_ENABLED"


def test_slot_web_and_worker_compose_carry_the_conversations_literal():
    """1.2.0 Option A: both actors that read coach_conversation_scope load the
    same Compose literal; .env never decides it. The literal does not carry
    AI_COACH_CONVERSATION_CONTEXT, which stays .env-controlled."""
    slot_env = _compose("docker-compose.web-slot.yml")["services"]["web"]["environment"]
    worker_env = _compose("docker-compose.yml")["services"]["worker"]["environment"]
    assert slot_env[CONVERSATIONS] == worker_env[CONVERSATIONS] == "1"
    assert CONVERSATIONS in rt.SLOT_OWNED_ENVIRONMENT
    assert CONVERSATIONS not in (
        _compose("docker-compose.yml")["services"]["web"].get("environment") or {})
    for env in (slot_env, worker_env):
        assert "AI_COACH_CONVERSATION_CONTEXT" not in env
    from app import feature_flags
    for raw, expected in (("1", True), ("0", False)):
        assert feature_flags.resolve_rollout_flags(
            {CONVERSATIONS: raw, "MOBILE_AUTH_ENABLED": "1"})[CONVERSATIONS] is expected


def test_registry_loads_the_compose_literal_as_the_exact_boolean():
    from app import feature_flags

    for raw, expected in (("1", True), ("0", False)):
        assert feature_flags.resolve_rollout_flags({FLAG: raw})[FLAG] is expected


# ── loaded actors: full profile boots, any mismatch fails closed ─────────────

def _protected(monkeypatch, role, value):
    from app import schema_safety
    from app.services import r6_runtime_admission as admission

    monkeypatch.setenv("R6_REGISTRATION_ADMISSION" if role == "web" else "R6_RUNTIME_ADMISSION",
                       "closed" if role == "web" else "required")
    monkeypatch.setattr(schema_safety, "verify_schema_ready", lambda app: HEADS)
    monkeypatch.setattr(admission, "process_identity", lambda: {"pid": 7, "start_ticks": 42})
    app = Flask(f"protected-{role}")
    app.config["BUILD_REVISION"] = CAND
    if value is not _ABSENT:
        app.config[FLAG] = value
    admission.install(app)
    arguments = ({"cached_worker_app": lambda: app, "worker_heads": HEADS}
                 if role == "worker" else {})
    return admission, app, arguments


@pytest.mark.parametrize("role", ["web", "worker"])
def test_full_coach_profile_boots_attests_and_publishes_the_tools(role, monkeypatch):
    from app.services.coach_plan_tools import executor

    admission, app, arguments = _protected(monkeypatch, role, True)
    assert app.extensions["r6_coach_containment"] is True
    assert app.extensions["r6_coach_plan_tools"] is True
    with app.app_context():
        assert executor.plan_mutation_tools_enabled() is True
        assert admission.coach_profile_proven() is True
    _, observe = admission.loaded_coach_proof(app, role, **arguments)
    proof = observe()
    assert (proof["flag"], proof["guard"], proof["version"]) == (True, True, coach.VERSION)
    assert coach.validate_process(proof, role=role, revision=CAND) == proof


@pytest.mark.parametrize("role", ["web", "worker"])
@pytest.mark.parametrize("value", [False, 0, 1, "1", "true", None, _ABSENT])
def test_mismatched_loaded_flag_fails_closed_before_serving(role, value, monkeypatch, tmp_path):
    from app.services.coach_plan_tools import executor

    admission, app, arguments = _protected(monkeypatch, role, value)
    with app.app_context():
        assert executor.plan_mutation_tools_enabled() is False
        assert admission.coach_profile_proven() is False
    with pytest.raises(RuntimeError, match="R6_COACH_PROFILE_REQUIRED"):
        admission.loaded_coach_proof(app, role, **arguments)
    if role == "web":
        # Registration stays closed even with an otherwise valid open receipt.
        receipt = tmp_path / "open.json"
        receipt.write_text(json.dumps({"boot": app.config["R6_ADMISSION_BOOT"],
                                       "revision": CAND}))
        monkeypatch.setattr(admission, "WEB_RECEIPT", str(receipt))
        with app.app_context():
            assert admission.is_open() is False
            app.config[FLAG] = True
            app.extensions["r6_coach_plan_tools"] = True
            assert admission.is_open() is True  # the same receipt, proven profile


@pytest.mark.parametrize("role", ["web", "worker"])
def test_a_closed_profile_revision_still_requires_its_own_value(role, monkeypatch):
    """Symmetry: a future revision whose reviewed profile is closed boots only
    with the flag False and refuses True. No value is trusted from .env."""
    from app.services.coach_plan_tools import executor

    monkeypatch.setattr(coach, "PLAN_TOOLS_ACTIVE", False)
    admission, app, arguments = _protected(monkeypatch, role, False)
    _, observe = admission.loaded_coach_proof(app, role, **arguments)
    assert (observe()["flag"], observe()["guard"]) == (False, False)
    admission, app, arguments = _protected(monkeypatch, role, True)
    with app.app_context():
        assert executor.plan_mutation_tools_enabled() is False
    with pytest.raises(RuntimeError, match="R6_COACH_PROFILE_REQUIRED"):
        admission.loaded_coach_proof(app, role, **arguments)


def test_web_and_worker_must_attest_the_same_profile():
    bound = coach.binding(CAND, "4" * 40, IMAGE, "blue", HEADS)

    def proof(role, value):
        return dict(version=coach.VERSION, role=role, revision=CAND, heads=HEADS[:],
                    boot=("b" if role == "web" else "c") * 64, pid=2 if role == "web" else 1,
                    start_ticks=41, flag=value, guard=value)

    def container(role):
        return [("1" if role == "web" else "2") * 64, IMAGE, STARTED, "running", "healthy",
                0, False]

    web = coach.bind_actor(proof("web", True), container("web"), container("web"), bound, "web")
    worker = coach.bind_actor(proof("worker", True), container("worker"), container("worker"),
                              bound, "worker")
    assert coach.fingerprint(bound, web, worker)
    for role in ("web", "worker"):
        for value in (False, None, 1):
            with pytest.raises(ValueError, match="PROCESS_UNPROVEN"):
                coach.bind_actor(proof(role, value), container(role), container(role), bound, role)
    with pytest.raises(ValueError, match="PROCESS_UNPROVEN"):  # a v1 containment proof
        coach.validate_process({**proof("web", False), "version": "r6-coach-containment-v1"},
                               role="web", revision=CAND)


def test_worker_startup_gate_uses_the_profile_proof():
    source = (ROOT / "worker.py").read_text(encoding="utf-8")
    assert "admission.coach_profile_proven()" in source
    assert "R6_COACH_PROFILE_REQUIRED" in source


# ── deployment and rollback ordering ─────────────────────────────────────────

def test_release_never_writes_the_shared_env(tmp_path):
    """The flag moves with each revision's Compose literal; .env stays 0."""
    source = (ROOT / "scripts" / "r6_deploy_transaction.py").read_text(encoding="utf-8")
    assert FLAG not in source
    ops = host(tmp_path, Recorder())
    before = (ops.deploy_dir / ".env").read_bytes()
    ops.worker_up("candidate", f"{tx.IMAGE_REPO}:{CAND}", CAND, 30)
    ops.worker_up("previous", f"{tx.IMAGE_REPO}:rollback", "p" * 40, 30)
    assert (ops.deploy_dir / ".env").read_bytes() == before
    for kind in ("candidate", "previous"):
        # The transaction's override never supplies a Coach value of its own.
        override = (ops.work / f"worker-{kind}.yml").read_text(encoding="utf-8")
        assert FLAG not in override


def test_previous_worker_is_recreated_from_its_own_revisions_compose(tmp_path):
    recorder = Recorder()
    ops = host(tmp_path, recorder)
    calls = recorder.calls
    ops.worker_up("previous", f"{tx.IMAGE_REPO}:rollback", "p" * 40, 30)
    compose = calls[-1][calls[-1].index("-f") + 1]
    assert compose == str(ops.work / "previous-compose.yml")
    source = (ROOT / "scripts" / "r6_deploy_transaction.py").read_text(encoding="utf-8")
    assert 'f"{self.previous_commit}:docker-compose.yml"' in source


def _docker_compose():
    import shutil
    exe = shutil.which("docker")
    if not exe or subprocess.run([exe, "compose", "version"], capture_output=True).returncode:
        return None
    return exe


def _rendered_worker_flag(exe, directory, compose, override, key=FLAG):
    # REDIS_PASSWORD is a required interpolation of the unrelated redis service.
    environ = {"PATH": os.environ.get("PATH", ""), "REDIS_PASSWORD": "synthetic"}
    result = subprocess.run(
        [exe, "compose", "--project-directory", str(directory), "-p", "fitness-coach",
         "-f", str(compose), "-f", str(override), "config", "--format", "json", "worker"],
        capture_output=True, text=True, check=True, env=environ)
    return json.loads(result.stdout)["services"]["worker"]["environment"].get(key)


def test_real_compose_binds_candidate_profile_and_keeps_previous_on_env(tmp_path):
    """Rendered with the shared .env at production's value (0): the candidate
    worker loads 1, a pre-profile revision's worker loads 0 (bootable)."""
    exe = _docker_compose()
    if not exe:
        pytest.skip("docker compose CLI unavailable")
    (tmp_path / ".env").write_text(f"{FLAG}=0\n{CONVERSATIONS}=0\nSECRET_KEY=never-rendered\n",
                                   encoding="utf-8")
    candidate = tmp_path / "docker-compose.yml"
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    candidate.write_text(text, encoding="utf-8")
    worker = _compose("docker-compose.yml")["services"]["worker"]
    pre_profile = yaml.safe_load(text)
    pre_profile["services"]["worker"].pop("environment")
    previous = tmp_path / "previous-compose.yml"
    previous.write_text(yaml.safe_dump(pre_profile), encoding="utf-8")
    assert worker["environment"] == {FLAG: coach.PROFILE_ENV, CONVERSATIONS: "1"}
    ops = host(tmp_path, Recorder())
    for kind in ("candidate", "previous"):
        ops.worker_up(kind, f"{tx.IMAGE_REPO}:{CAND}", CAND, 30)
        (tmp_path / f"worker-{kind}.yml").write_text(
            (ops.work / f"worker-{kind}.yml").read_text(encoding="utf-8"), encoding="utf-8")
    assert _rendered_worker_flag(exe, tmp_path, candidate, tmp_path / "worker-candidate.yml") == "1"
    assert _rendered_worker_flag(exe, tmp_path, previous, tmp_path / "worker-previous.yml") == "0"
    for compose, override, expected in ((candidate, "worker-candidate.yml", "1"),
                                        (previous, "worker-previous.yml", "0")):
        assert _rendered_worker_flag(exe, tmp_path, compose, tmp_path / override,
                                     key=CONVERSATIONS) == expected


def test_deploy_proof_event_and_reader_carry_the_profile():
    from scripts import r6_coach_acceptance as acceptance

    def log(fields):
        events = [f"adult-registration-open revision={CAND}",
                  f"release-committed revision={CAND} route=blue",
                  f"coach-containment-proven digest={'f' * 64} version={coach.VERSION} " + fields,
                  f"release-complete route=blue revision={CAND}"]
        return "\n".join(f"2026-01-01T00:00:00Z r6-deploy: {e}" for e in events)

    full = "web_flag=true web_guard=true worker_flag=true worker_guard=true"
    assert acceptance.deployment_digest(log(full), CAND, "blue") == "f" * 64
    with pytest.raises(ValueError):
        acceptance.deployment_digest(log(full.replace("true", "false")), CAND, "blue")
    source = (ROOT / "scripts" / "r6_deploy_transaction.py").read_text(encoding="utf-8")
    assert "coach.PROFILE_EVENT for field in coach.PROFILE_EVENT_FIELDS" in source


# ── product boundary unchanged by the profile ────────────────────────────────

def test_capability_registry_and_confirm_all_are_unchanged():
    """Source pins: the suite's conftest closes the live registry for tests."""
    source = (ROOT / "app/services/coach_capabilities.py").read_text(encoding="utf-8")
    assert ('APPROVED_VERSIONS = MappingProxyType({\n'
            '    TRAINING_PLAN_WRITE: frozenset({"d1-closure03-coach-training-plan-candidate-r3"}),\n'
            '    NUTRITION_PLAN_ACCESS: frozenset({"d1-closure03-coach-nutrition-plan-candidate-r2"}),\n'
            '})') in source
    assert "\nDIRECT_APPLY_VERSIONS = frozenset()\n" in source
    assert "\nCONFIRM_ALL_PLAN_MUTATIONS = True\n" in source


def test_protected_profile_still_needs_the_users_capability(app, monkeypatch):
    """The open guard publishes nothing without the turn's own capability."""
    from app.services import ai_consent, coach_plan_tools
    from app.services import r6_runtime_admission as admission
    from app.services.coach_plan_tools import executor

    monkeypatch.setitem(app.config, FLAG, True)
    saved = {k: app.extensions.get(k, _ABSENT) for k in ("r6_coach_containment",
                                                          "r6_coach_plan_tools")}
    admission.latch_coach_profile(app)
    try:
        with app.test_request_context():
            assert executor.plan_mutation_tools_enabled() is True
            with ai_consent.operation_scope(ai_consent.OperationAuthority(
                    7, "coach", 5, "d1-closure02-coach-candidate-r2")):
                assert executor.training_write_authority(7) is None
                assert coach_plan_tools.published_plan_tool_defs(7) == ()
                payload = coach_plan_tools.execute_plan_tool(
                    7, "update_training_plan_prescription",
                    {"day": "Pazartesi", "exercise": "Squat", "sets": 4})
                assert payload["error"] == "CAPABILITY_DISABLED"
    finally:
        for key, value in saved.items():
            if value is _ABSENT:
                app.extensions.pop(key, None)
            else:
                app.extensions[key] = value
