"""R6-01B live proof: two web slots on one Docker host (disposable, CI only).

Runs only with FITX_R6_DOCKER_IT=1 on a disposable Docker host (the
`r6-slot-docker-integration` CI job). It builds the exact checked-out revision
the way the deploy path does (git archive + BUILD_REVISION), then reproduces
the production shape with the REAL docker-compose.yml:

    main project  (stands in for `fitness-coach`): legacy web + worker + redis,
                  plus a disposable postgres standing in for RDS
    slot projects axisai-web-blue / axisai-web-green, driven only through
                  scripts/web_slot_runtime.py

No production host, AWS service, provider or real account is touched.

    FITX_R6_DOCKER_IT=1 python -m pytest tests/test_r6_slot_docker_integration.py -v
"""
import base64
import json
import os
import re
import select
from secrets import token_hex
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from scripts import r6_coach_attestation as coach
from scripts import web_slot_runtime as rt

if os.environ.get("FITX_R6_DOCKER_IT") != "1":
    pytest.skip("set FITX_R6_DOCKER_IT=1 on a disposable Docker host",
                allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "web_slot_runtime.py"
MAIN = "r6bit-main"
NETWORK = f"{MAIN}_default"
OTHER_REV = "0" * 40
(CW_FILTER,) = [
    entry["filters"][0]["expression"] for entry in json.loads(
        (ROOT / "deploy/cloudwatch-agent/file_config.json").read_text())[
        "logs"]["logs_collected"]["files"]["collect_list"]
    if entry["log_group_name"] == "/axisai/app"]


def sh(*args, check=True, timeout=600, cwd=None, env=None):
    proc = subprocess.run(list(args), capture_output=True, text=True,
                          timeout=timeout, cwd=cwd, env=env)
    if check and proc.returncode != 0:
        raise AssertionError(f"{args} failed rc={proc.returncode}\n"
                             f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
    return proc


def helper(deploy, *args, main=MAIN, apple_files="0", analytics_journal="0", script=HELPER):
    proc = sh(sys.executable, str(script), "--deploy-dir", str(deploy),
              "--main-project", main, *args, check=False, timeout=900,
              env={**os.environ, rt.APPLE_FILES_SWITCH: apple_files,
                   rt.JOURNAL_SWITCH: analytics_journal})
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise AssertionError(f"helper output not JSON: {proc.stdout}\n{proc.stderr}")
    return proc.returncode, payload


def inspect(name_or_id):
    return json.loads(sh("docker", "inspect", name_or_id).stdout)[0]


def slot_container(slot):
    ids = sh("docker", "ps", "-aq", "--filter",
             f"label=com.docker.compose.project=axisai-web-{slot}").stdout.split()
    assert len(ids) == 1, ids
    return inspect(ids[0])


def http(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def wait_healthy(name, seconds=300):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        state = inspect(name)["State"]
        if (state.get("Health") or {}).get("Status") == "healthy":
            return
        assert state["Status"] == "running", (name, state)
        time.sleep(3)
    raise AssertionError(f"{name} never became healthy:\n"
                         + sh("docker", "logs", "--tail", "80", name, check=False).stderr)


def wait_port_released(deploy, slot):
    # Host HTTP probes can leave Linux TIME_WAIT sockets after removal.
    # Wait for the runtime's conservative bind gate to pass on its own.
    runtime = rt.SlotRuntime(deploy)
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        if runtime.port_available(slot):
            return
        time.sleep(2)
    raise AssertionError(f"removed slot {slot} did not release its port")


def schema_fingerprint():
    return sh("docker", "exec", f"{MAIN}-pg-1", "psql", "-U", "postgres", "-d",
              "fitx_it", "-Atc",
              "SELECT (SELECT string_agg(version_num, ',') FROM alembic_version) || '|' || "
              "(SELECT md5(string_agg(table_name || '.' || column_name || ':' || data_type, ',' "
              "ORDER BY table_name, column_name)) FROM information_schema.columns "
              "WHERE table_schema = 'public')").stdout.strip()


def json_log_lines(container):
    path = container["LogPath"]
    return sh("sudo", "-n", "head", "-c", "200000", path).stdout.splitlines()


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    revision = sh("git", "rev-parse", "HEAD", cwd=ROOT).stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{40}", revision)
    work = tmp_path_factory.mktemp("r6b")
    context = work / "context"
    context.mkdir()
    archive = work / "context.tar"
    sh("git", "archive", "--format=tar", revision, "-o", str(archive), cwd=ROOT)
    with tarfile.open(archive) as tar:
        tar.extractall(context, filter="data")
    image = f"axisai-web:{revision}"
    sh("docker", "build", "--build-arg", f"BUILD_REVISION={revision}", "-t", image,
       str(context), timeout=1200)

    deploy = work / "deploy"
    (deploy / "deploy/compose").mkdir(parents=True)
    main_text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert main_text.count("    build: .\n") == 2
    (deploy / "docker-compose.yml").write_text(main_text.replace(
        "    build: .\n", f"    image: {image}\n    pull_policy: never\n"), encoding="utf-8")
    (deploy / "docker-compose.it-db.yml").write_text(
        "services:\n"
        "  pg:\n"
        "    image: postgres:16-alpine\n"
        "    environment: {POSTGRES_PASSWORD: itpw, POSTGRES_DB: fitx_it}\n"
        "    healthcheck:\n"
        "      test: [\"CMD-SHELL\", \"pg_isready -U postgres\"]\n"
        "      interval: 2s\n      timeout: 3s\n      retries: 30\n"
        "  web:\n    depends_on: {pg: {condition: service_healthy}}\n"
        "  worker:\n    depends_on: {pg: {condition: service_healthy}}\n",
        encoding="utf-8")
    shutil.copy(ROOT / "docker-compose.web-slot.yml", deploy)
    for slot in ("blue", "green"):
        shutil.copy(ROOT / f"deploy/compose/web-slot-{slot}.yml", deploy / "deploy/compose")
    for overlay in (rt.APPLE_OVERLAY, rt.JOURNAL_OVERLAY):
        shutil.copy(ROOT / overlay, deploy / overlay)
    key = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
    (deploy / ".env").write_text("\n".join([
        "SECRET_KEY=r6b-ci-only-secret",
        "DATABASE_URL=postgresql://postgres:itpw@pg:5432/fitx_it",
        "REDIS_PASSWORD=r6bciredis",
        "REDIS_URL=redis://:r6bciredis@redis:6379/0",
        "OPENAI_API_KEY=sk-ci-unused",
        "BEDROCK_ENABLED=0", "S3_BUCKET_NAME=", "COGNITO_USER_POOL_ID=",
        "COGNITO_APP_CLIENT_ID=", "RESEND_API_KEY=", "LOGIN_FAIL_CLOSED=1",
        "MOBILE_AUTH_ENABLED=1",
        "MOBILE_AUTH_DERIVATION_KEYRING='{\"ci-v1\":\"" + key + "\"}'",
        "MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION=ci-v1",
        # Production's shared .env keeps the pre-profile value (FR-2). The slot
        # and worker Compose literals must outrank it for this revision.
        "AI_COACH_PLAN_MUTATION_TOOLS_ENABLED=0", ""]), encoding="utf-8")

    main = ["docker", "compose", "-p", MAIN, "--project-directory", str(deploy),
            "-f", str(deploy / "docker-compose.yml"),
            "-f", str(deploy / "docker-compose.it-db.yml")]
    try:
        sh(*main, "up", "-d", timeout=600)
        wait_healthy(f"{MAIN}-web-1")
        wait_healthy("fitx-redis")
        yield {"revision": revision, "deploy": deploy, "main": main, "image": image}
    finally:
        for slot in ("blue", "green"):
            sh("docker", "compose", "-p", f"axisai-web-{slot}", "down", "--timeout", "5",
               check=False)
        sh(*main, "down", "-v", "--timeout", "5", check=False)
        sh("docker", "rmi", "-f", image, f"axisai-web:{OTHER_REV}", check=False)


def test_image_fault_persists_across_docker_healthy_fresh_boots(stack, tmp_path):
    deploy = stack["deploy"]
    failed = "a" * 40
    tag = f"axisai-web:{failed}"
    source = (ROOT / "app/__init__.py").read_text(encoding="utf-8")
    branch = '        if request.args.get("deep") == "1" and _deep_health_allowed():\n'
    assert source.count(branch) == 1
    fault = branch + '            return {"status": "error"}, 503\n'
    (tmp_path / "fault.py").write_text(source.replace(branch, fault), encoding="utf-8")
    (tmp_path / "Dockerfile").write_text(
        f"FROM {stack['image']}\n"
        "USER root\n"
        f"RUN chmod 0644 /app/BUILD_REVISION && echo {failed} >/app/BUILD_REVISION"
        " && chmod 0444 /app/BUILD_REVISION\n"
        "COPY --chown=appuser:appuser fault.py /app/app/__init__.py\n"
        "USER appuser\n", encoding="utf-8")
    sh("docker", "build", "-t", tag, str(tmp_path))
    schema = schema_fingerprint()
    boots = []
    try:
        for _ in range(2):
            code, out = helper(deploy, "start", "--slot", "blue", "--revision", failed)
            assert code == 0 and out["action"] == "started", out
            initial = slot_container("blue")
            wait_healthy(initial["Id"])
            boot = inspect(initial["Id"])
            assert boot["Image"] == inspect(tag)["Id"]
            assert sh("docker", "exec", boot["Id"], "cat", "/app/BUILD_REVISION").stdout.strip() == failed
            shallow = sh("docker", "exec", boot["Id"], "python3", "-c",
                         "import urllib.request; print(urllib.request.urlopen("
                         "'http://127.0.0.1:5000/health', timeout=5).status)")
            assert shallow.stdout.strip() == "200"
            code, out = helper(deploy, "verify", "--slot", "blue", "--revision", failed)
            assert code == 4 and "in-container deep health never proved" in out["detail"], out
            boots.append((boot["Id"], boot["State"]["StartedAt"], boot["Image"]))
            code, out = helper(deploy, "remove", "--slot", "blue", "--expected-revision", failed)
            assert code == 0 and out["action"] == "removed", out
            wait_port_released(deploy, "blue")
        assert boots[0][0] != boots[1][0] and boots[0][1] != boots[1][1]
        assert boots[0][2] == boots[1][2] and schema_fingerprint() == schema
        code, out = helper(deploy, "start", "--slot", "blue", "--revision", stack["revision"])
        assert code == 0 and out["action"] == "started", out
        code, out = helper(deploy, "verify", "--slot", "blue", "--revision", stack["revision"])
        assert code == 0 and out["deep_health_revision"] == stack["revision"], out
        assert slot_container("blue")["Image"] != boots[0][2]
        assert schema_fingerprint() == schema
    finally:
        for revision in (failed, stack["revision"]):
            helper(deploy, "remove", "--slot", "blue", "--expected-revision", revision)
        sh("docker", "rmi", tag, check=False)
        wait_port_released(deploy, "blue")


def test_two_slot_runtime_end_to_end(stack):
    rev, deploy, main = stack["revision"], stack["deploy"], stack["main"]
    redis_before = inspect("fitx-redis")
    worker_before = inspect(f"{MAIN}-worker-1")
    legacy = inspect(f"{MAIN}-web-1")
    schema_before = schema_fingerprint()

    # ── failure cases first: each refused, nothing started ────────────────
    code, out = helper(deploy, "preflight", "--slot", "blue", "--revision", rev,
                       main="r6bit-absent")
    assert code == 3 and "does not exist" in out["detail"], out
    sh("docker", "tag", stack["image"], f"axisai-web:{OTHER_REV}")
    code, out = helper(deploy, "start", "--slot", "blue", "--revision", OTHER_REV)
    assert code == 3 and "different BUILD_REVISION" in out["detail"], out
    squatter = socket.socket()
    squatter.bind(("127.0.0.1", 5001))
    squatter.listen(1)
    try:
        code, out = helper(deploy, "start", "--slot", "blue", "--revision", rev)
        assert code == 3 and "already in use" in out["detail"], out
    finally:
        squatter.close()
    code, out = helper(deploy, "start", "--slot", "blue", "--revision", rev,
                       "--host-reserve-mib", "0")
    assert code == 2, out
    assert sh("docker", "ps", "-aq", "--filter",
              "label=com.docker.compose.project=axisai-web-blue").stdout.strip() == ""

    # ── candidate blue next to the serving legacy web ─────────────────────
    code, out = helper(deploy, "start", "--slot", "blue", "--revision", rev)
    assert code == 0 and out["action"] == "started", out
    assert out["admission"]["running_web_containers"] == 1
    code, out = helper(deploy, "verify", "--slot", "blue", "--revision", rev)
    assert code == 0 and out["deep_health_revision"] == rev, out
    code, out = helper(deploy, "start", "--slot", "blue", "--revision", rev)
    assert code == 0 and out["action"] == "already-running", out       # idempotent

    # A third web (legacy + blue + green) is outside the capacity contract.
    code, out = helper(deploy, "start", "--slot", "green", "--revision", rev)
    assert code == 3 and "too_many_running_web_containers" in out["detail"], out

    # R6-03 will retire the legacy web; emulate that, then run BOTH slots.
    sh(*main, "stop", "web")
    code, out = helper(deploy, "start", "--slot", "green", "--revision", rev)
    assert code == 0 and out["action"] == "started", out
    code, out = helper(deploy, "verify", "--slot", "green", "--revision", rev)
    assert code == 0, out

    blue, green = slot_container("blue"), slot_container("green")
    for slot, container, port in (("blue", blue, 5001), ("green", green, 5002)):
        labels = container["Config"]["Labels"]
        assert labels["com.docker.compose.service"] == "web"
        assert labels["com.docker.compose.project"] == f"axisai-web-{slot}"
        assert container["State"]["Health"]["Status"] == "healthy"
        assert container["HostConfig"]["PortBindings"] == {
            "5000/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]}
        assert container["HostConfig"]["Memory"] == 640 * 1024 * 1024
        assert container["Config"]["StopTimeout"] == 45
        env = dict(e.split("=", 1) for e in container["Config"]["Env"])
        assert env["FITX_STARTUP_MODE"] == "read-only"
        assert env["APP_REVISION"] == rev
        assert list(container["NetworkSettings"]["Networks"]) == [NETWORK]
        status, body = http(f"http://127.0.0.1:{port}/health")
        # limiter_storage "redis" = this slot reached the main project's redis.
        assert (status, body["status"], body["db"], body["limiter_storage"]) == (
            200, "ok", "ok", "redis")
        assert sh("docker", "exec", container["Id"], "cat",
                  "/app/BUILD_REVISION").stdout.strip() == rev
        # Representative mobile API through the slot's own loopback port.
        status, body = http(f"http://127.0.0.1:{port}/api/v1/account/me")
        assert status == 401 and body["error"]["code"] == "AUTH_SESSION_EXPIRED"
        status, body = http(f"http://127.0.0.1:{port}/api/v1/account/me",
                            {"Authorization": "Bearer r6b-not-a-credential"})
        assert status == 401 and body["error"]["code"] == "AUTH_SESSION_EXPIRED"
        # Slot logs keep the service identity the CloudWatch agent ships.
        lines = json_log_lines(container)
        assert lines and all(re.search(CW_FILTER, line) for line in lines)
        assert all(f'"com.docker.compose.project":"axisai-web-{slot}"' in line
                   for line in lines)
    assert blue["Name"] != green["Name"]

    # Slot boots changed no schema; Redis and worker were never recreated.
    assert schema_fingerprint() == schema_before
    for before in (redis_before, worker_before):
        now = inspect(before["Id"])
        assert now["State"]["StartedAt"] == before["State"]["StartedAt"]
        assert now["State"]["Status"] == "running"

    # ── --remove-orphans isolation, both directions ───────────────────────
    sh(*main, "up", "-d", "--remove-orphans", "--no-deps", "worker")
    for slot in ("blue", "green"):
        assert slot_container(slot)["State"]["Status"] == "running"
    assert inspect(redis_before["Id"])["State"]["StartedAt"] == \
        redis_before["State"]["StartedAt"]
    sh("docker", "compose", "-p", "axisai-web-green", "--project-directory", str(deploy),
       "-f", str(deploy / "docker-compose.web-slot.yml"),
       "-f", str(deploy / "deploy/compose/web-slot-green.yml"),
       "up", "-d", "--no-build", "--pull", "never", "--no-deps", "--no-recreate",
       "--remove-orphans", "web",
       env={**os.environ, "AXISAI_WEB_SLOT_REVISION": rev,
            "AXISAI_SHARED_NETWORK": NETWORK})
    assert slot_container("blue")["State"]["Status"] == "running"
    assert inspect(redis_before["Id"])["State"]["Status"] == "running"
    assert inspect(f"{MAIN}-worker-1")["State"]["Status"] == "running"
    assert inspect(legacy["Id"])["State"]["Status"] == "exited"   # untouched (stopped above)

    # ── removing the candidate leaves the active slot, Redis, worker ──────
    code, out = helper(deploy, "remove", "--slot", "green", "--expected-revision", OTHER_REV)
    assert code == 3, out                                          # wrong revision refused
    code, out = helper(deploy, "remove", "--slot", "green", "--expected-revision", rev)
    assert code == 0 and out["action"] == "removed", out
    assert sh("docker", "ps", "-aq", "--filter",
              "label=com.docker.compose.project=axisai-web-green").stdout.strip() == ""
    assert http("http://127.0.0.1:5001/health")[0] == 200
    assert slot_container("blue")["State"]["Health"]["Status"] == "healthy"
    assert sh("docker", "network", "inspect", NETWORK, check=False).returncode == 0
    assert inspect(redis_before["Id"])["State"]["StartedAt"] == \
        redis_before["State"]["StartedAt"]
    assert inspect(f"{MAIN}-worker-1")["State"]["Status"] == "running"
    volumes = sh("docker", "volume", "ls", "-q").stdout.split()
    assert f"{MAIN}_redis_data" in volumes


def test_stop_grace_lets_gunicorn_drain_instead_of_sigkill(stack):
    """Docker must send SIGTERM and wait; gunicorn exits on its own (code 0),
    well inside the 45 s grace, rather than being SIGKILLed (137)."""
    container = slot_container("blue")
    started = time.monotonic()
    sh("docker", "stop", container["Id"], timeout=120)
    elapsed = time.monotonic() - started
    state = inspect(container["Id"])["State"]
    assert state["ExitCode"] != 137 and not state["OOMKilled"], state
    assert elapsed < 45


def test_apple_files_in_real_blue_green_containers(stack, tmp_path):
    """Disposable Linux host only: real binds, appuser reads, root cannot write.

    Credentials are generated here; no Apple traffic or real credentials.
    Keep this after the default-OFF lifecycle above, which leaves blue stopped.
    """
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    rev, deploy = stack["revision"], stack["deploy"]
    previous = sh("git", "rev-parse", "HEAD^", cwd=ROOT).stdout.strip()
    if (sh("git", "rev-parse", "HEAD^:migrations", cwd=ROOT).stdout
            != sh("git", "rev-parse", "HEAD:migrations", cwd=ROOT).stdout):
        # The legacy web (this revision) already migrated the database, and a
        # read-only candidate correctly refuses a head outside its own graph,
        # so a parent with other migrations cannot be the second revision.
        # Use a local, never-pushed commit of this exact tree: a distinct
        # revision identity with exactly this revision's migration heads.
        ident = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
                 for field, value in (("NAME", "r6-it"), ("EMAIL", "r6-it@invalid"))}
        previous = sh("git", "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m",
                      "R6 IT schema-equivalent second revision", cwd=ROOT,
                      env={**os.environ, **ident}).stdout.strip()
    previous_context = tmp_path / "previous-context"
    previous_context.mkdir()
    previous_archive = tmp_path / "previous.tar"
    sh("git", "archive", "--format=tar", previous, "-o", str(previous_archive), cwd=ROOT)
    with tarfile.open(previous_archive) as tar:
        tar.extractall(previous_context, filter="data")
    previous_image = f"axisai-web:{previous}"
    sh("docker", "build", "--build-arg", f"BUILD_REVISION={previous}",
       "-t", previous_image, str(previous_context), timeout=1200)
    # Each revision runs from its OWN pinned slot Compose and helper, as in
    # production: the previous slot was started by the previous release from
    # its own context; the candidate never renders the previous revision. The
    # shared .env is one file (a link, never written) for both revisions.
    previous_deploy = tmp_path / "previous-deploy"
    (previous_deploy / "deploy/compose").mkdir(parents=True)
    for rel in (rt.BASE_FILE, rt.OVERLAY_TEMPLATE.format(slot="blue"),
                rt.OVERLAY_TEMPLATE.format(slot="green"), rt.APPLE_OVERLAY, rt.JOURNAL_OVERLAY):
        shutil.copy(previous_context / rel, previous_deploy / rel)
    (previous_deploy / ".env").symlink_to(deploy / ".env")
    previous_helper = previous_context / "scripts" / "web_slot_runtime.py"
    env_before = (deploy / ".env").read_bytes()
    # The profile each revision's own slot Compose binds (a pre-profile revision
    # carries no literal and loads the shared .env value, 0).
    previous_profile = (coach.PROFILE_ENV if rt.COACH_PROFILE_KEY in
                        (previous_context / rt.BASE_FILE).read_text(encoding="utf-8") else "0")
    profile = {previous: previous_profile, rev: coach.PROFILE_ENV}
    source = rt.APPLE_HOST_ROOT / rev
    previous_source = rt.APPLE_HOST_ROOT / previous
    # Never overwrite preexisting material, even on a mistakenly selected host.
    assert all(not p.exists() and not p.is_symlink() for p in (source, previous_source))
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "R6 synthetic only")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.DER))
    payloads = {"private-key.p8": key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
                "root-g2.cer": cert, "root-g3.cer": cert}
    for filename, data in payloads.items():
        (tmp_path / filename).write_bytes(data)

    def call(*args, mode="1"):
        return helper(deploy, *args, apple_files=mode)
    def own(slot_rev, *args, mode="1"):
        # The release that owns slot_rev, from its own pinned files.
        if slot_rev == previous:
            return helper(previous_deploy, *args, apple_files=mode, script=previous_helper)
        return call(*args, mode=mode)

    def install(filename, directory=source):
        sh("sudo", "-n", "install", "-o", "0", "-g",
           "10001" if filename == "private-key.p8" else "0", "-m",
           "0440" if filename == "private-key.p8" else "0444",
           str(tmp_path / filename), str(directory / filename))

    assert call("remove", "--slot", "blue", "--expected-revision", rev)[0] == 0
    wait_port_released(deploy, "blue")
    try:
        sh("sudo", "-n", "install", "-d", "-o", "0", "-g", "0", "-m", "0755", str(source))
        sh("sudo", "-n", "install", "-d", "-o", "0", "-g", "0", "-m", "0755", str(previous_source))
        for filename in payloads:
            install(filename, previous_source)
        # Missing and unreadable files fail before any container is created.
        assert call("start", "--slot", "blue", "--revision", rev)[0] == 3
        for filename in payloads:
            install(filename)
        sh("sudo", "-n", "chmod", "0400", str(source / "private-key.p8"))
        assert call("start", "--slot", "blue", "--revision", rev)[0] == 3
        sh("sudo", "-n", "rm", "--", str(source / "private-key.p8"))
        sh("sudo", "-n", "ln", "-s", str(tmp_path / "private-key.p8"), str(source / "private-key.p8"))
        assert call("start", "--slot", "blue", "--revision", rev)[0] == 3
        sh("sudo", "-n", "rm", "--", str(source / "private-key.p8"))
        install("private-key.p8")
        # A non-root writer cannot substitute a checked path before creation.
        attack = sh("python", "-c", "import os,sys; os.replace(sys.argv[1],sys.argv[2])",
                    str(tmp_path / "private-key.p8"), str(source / "private-key.p8"), check=False)
        assert attack.returncode != 0
        for slot, slot_rev in (("blue", previous), ("green", rev)):
            code, out = own(slot_rev, "start", "--slot", slot, "--revision", slot_rev)
            assert code == 0, out
            assert own(slot_rev, "verify", "--slot", slot, "--revision", slot_rev)[0] == 0
            # Mixed revisions: the candidate's runtime verifies BOTH slots.
            assert call("verify", "--slot", slot, "--revision", slot_rev)[0] == 0
            container = slot_container(slot)
            loaded = dict(item.split("=", 1) for item in container["Config"]["Env"] if "=" in item)
            assert loaded.get(rt.COACH_PROFILE_KEY) == profile[slot_rev]
            rt.SlotRuntime(deploy, environ={rt.APPLE_FILES_SWITCH: "1"})._validate_container_files(container, slot_rev)
            # Read every byte inside the real image as its default appuser;
            # parse the synthetic key and DER roots, printing no file data.
            probe = '''
import os
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import serialization
assert os.getuid() == 10001 and os.getgid() == 10001
key = Path(os.environ['APPLE_PRIVATE_KEY_PATH']).read_bytes()
serialization.load_pem_private_key(key, password=None)
for path in os.environ['APPLE_ROOT_CERTIFICATE_PATHS'].split(':'):
    x509.load_der_x509_certificate(Path(path).read_bytes())
print('synthetic-files-readable')
'''
            assert sh("docker", "exec", container["Id"], "python", "-c", probe).stdout.strip() == "synthetic-files-readable"
            # Read-only mount enforcement, even for container root.
            deny_write = '''
import errno
from pathlib import Path
for name in ('private-key.p8', 'root-g2.cer', 'root-g3.cer'):
    try:
        Path('/run/secrets/axisai/apple', name).open('wb')
    except OSError as exc:
        assert exc.errno == errno.EROFS
    else:
        raise AssertionError('writable credential mount')
'''
            sh("docker", "exec", "--user", "0", container["Id"], "python", "-c", deny_write)
            assert call("verify", "--slot", slot, "--revision", slot_rev, mode="0")[0] == 3
            assert call("verify", "--slot", slot, "--revision", slot_rev,
                        "--allow-existing-files", mode="0")[0] == 0
        # Candidate removal leaves the approved previous slot and its files.
        assert call("remove", "--slot", "green", "--expected-revision", rev)[0] == 0
        assert call("verify", "--slot", "blue", "--revision", previous,
                    "--allow-existing-files", mode="0")[0] == 0
        assert call("remove", "--slot", "blue", "--expected-revision", previous)[0] == 0
        wait_port_released(deploy, "blue")
        assert (deploy / ".env").read_bytes() == env_before
        # Malformed bytes pass metadata admission by design. Startup with
        # subscription flags OFF remains healthy; adapter initialization fails
        # closed locally before any Apple request. Health is not key validity.
        (tmp_path / "private-key.p8").write_bytes(b"R6 deliberately malformed synthetic key")
        install("private-key.p8")
        assert call("start", "--slot", "blue", "--revision", rev)[0] == 0
        assert call("verify", "--slot", "blue", "--revision", rev)[0] == 0
        malformed = '''
import os
from app.services.apple_subscriptions import AppleAdapter, SubscriptionError
config = dict(APPLE_SUBSCRIPTION_ENVIRONMENT='Sandbox', APPLE_BUNDLE_ID='synthetic.r6',
    APPLE_APP_ID=1, APPLE_MONTHLY_PRODUCT_ID='month', APPLE_ANNUAL_PRODUCT_ID='year',
    APPLE_SUBSCRIPTION_GROUP_ID='group', APPLE_KEY_ID='dummy', APPLE_ISSUER_ID='dummy',
    APPLE_PRIVATE_KEY_PATH=os.environ['APPLE_PRIVATE_KEY_PATH'],
    APPLE_ROOT_CERTIFICATE_PATHS=os.environ['APPLE_ROOT_CERTIFICATE_PATHS'].split(':'))
try:
    AppleAdapter(config)
except SubscriptionError as exc:
    assert (exc.code, exc.status) == ('SUBSCRIPTION_NOT_CONFIGURED', 503)
else:
    raise AssertionError('malformed key accepted')
print('malformed-key-fails-closed')
'''
        assert sh("docker", "exec", slot_container("blue")["Id"], "python", "-c", malformed).stdout.strip() == "malformed-key-fails-closed"
    finally:
        for slot in ("blue", "green"):
            call("remove", "--slot", slot, "--expected-revision", rev)
        call("remove", "--slot", "blue", "--expected-revision", previous)
        # Delete only the exact synthetic revision directories created above.
        sh("sudo", "-n", "rm", "-rf", "--", str(source), str(previous_source))
        sh("docker", "rmi", previous_image, check=False)


def test_revision_bound_pass_is_immutable_and_read_only_in_exact_image(stack):
    revision, image = stack['revision'], stack['image']
    proof = '''
import os, pathlib
p=pathlib.Path('/usr/local/libexec/axisai-apple-pass')
assert p.read_bytes() == pathlib.Path('/app/scripts/apple_release_pass.py').read_bytes()
assert p.stat().st_uid == 0 and p.stat().st_mode & 0o222 == 0
assert os.geteuid() == 10001
try:
    p.write_bytes(b'invalid')
except PermissionError:
    pass
else:
    raise AssertionError('runner writable')
print('immutable-pass-proven')
'''
    assert sh('docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python', image,
              '-c', proof).stdout.strip() == 'immutable-pass-proven'
    # Current schema + flags OFF: no credential/Apple I/O required for readiness.
    command = [*stack['main'], 'run', '--rm', '--no-deps', '-T',
               '-e', 'APP_REVISION=' + revision, '-e', 'FITX_STARTUP_MODE=read-only',
               '-e', 'FITX_SKIP_DB_INIT=0', '-e', 'APPLE_NOTIFICATIONS_ENABLED=0',
               '-e', 'APPLE_SUBSCRIPTIONS_ENABLED=0', '--entrypoint', 'python', 'web',
               '/usr/local/libexec/axisai-apple-pass', revision, '25', '--check']
    assert sh(*command).stdout.strip().splitlines()[-1] == 'APPLE_RELEASE_PASS=READY'
    command[-3] = 'a' * 40
    assert sh(*command, check=False).returncode != 0


def test_apple_orphan_inspection_uses_the_real_docker_top_contract(stack, tmp_path):
    # Run 40996042888: dockerd refuses `docker top` ps output without a PID column.
    sys.path.insert(0, str(ROOT / "scripts"))
    import r6_deploy_transaction as tx
    scheduler = tx._load_sibling("apple_release_scheduler")
    ids = sh("docker", "ps", "-q", "--no-trunc").stdout.split()
    assert ids
    old = sh("docker", "top", ids[0], "-eo", "args", check=False)
    assert old.returncode != 0 and "PID field" in old.stderr
    assert sh("docker", "top", ids[0], "-eo", "pid,args").stdout.split()[:2] == ["PID", "COMMAND"]
    deploy = tmp_path / "deploy"
    (deploy / "context").mkdir(parents=True)
    ops = tx.HostOps(deploy_dir=deploy, context_dir=deploy / "context", work_dir=tmp_path,
                     main_project=MAIN, deploy_sha=stack["revision"], previous_commit=OTHER_REV,
                     python=sys.executable, environ={"PATH": os.environ["PATH"]},
                     control_plane_files=())
    scheduler.no_surviving_passes()
    assert ops.control_plane_mismatches(30) == []
    orphan = sh("docker", "run", "-d", "--rm", "--network", "none", "--entrypoint", "python",
                stack["image"], "-c", "import time; time.sleep(300)", scheduler.MARKER).stdout.strip()
    try:
        with pytest.raises(scheduler.Refused, match="PREVIOUS_RECONCILIATION_STILL_RUNNING"):
            scheduler.no_surviving_passes()
        assert ops.control_plane_mismatches(30) == [
            "Apple scheduler ownership/source/execution unproven (PREVIOUS_RECONCILIATION_STILL_RUNNING)"]
    finally:
        sh("docker", "rm", "-f", orphan, check=False)


def test_coach_proof_uses_live_gunicorn_and_cached_rq_on_the_same_schema(stack):
    revision, deploy, main = stack["revision"], stack["deploy"], stack["main"]
    worker_name = "r6bit-coach-proof-worker"
    mismatched_name = "r6bit-coach-mismatched-worker"
    wait_port_released(deploy, "blue")

    def probe(cid, role, *, expected=True):
        run = sh("docker", "exec", cid, "python3", "-I",
                 "/app/scripts/r6_coach_attestation.py", role, revision, token_hex(16),
                 check=False)
        assert (run.returncode == 0) is expected, run.stderr
        if expected:
            proof = json.loads(run.stdout)
            assert proof["flag"] is proof["guard"] is coach.PLAN_TOOLS_ACTIVE is True
            assert proof["role"] == role and proof["revision"] == revision
            return proof

    try:
        code, out = helper(deploy, "start", "--slot", "blue", "--revision", revision)
        assert code == 0 and out["action"] == "started", out
        web_id = slot_container("blue")["Id"]
        wait_healthy(web_id)
        sh(*main, "stop", "worker")
        sh(*main, "run", "--no-deps", "-d", "--name", worker_name,
           "-e", "R6_RUNTIME_ADMISSION=required", "-e", f"APP_REVISION={revision}", "worker")
        wait_healthy(worker_name)
        worker_id = inspect(worker_name)["Id"]
        assert inspect(web_id)["Image"] == inspect(worker_id)["Image"]
        web, worker = probe(web_id, "web"), probe(worker_id, "worker")
        assert web["heads"] == worker["heads"] and web["boot"] != worker["boot"]
        assert probe(worker_id, "worker") == worker
        probe(worker_id, "web", expected=False)

        # Replace only the Gunicorn child. The Docker identity stays put; the
        # attested application boot and its live /proc identity must change.
        sh("docker", "exec", web_id, "python3", "-c",
           "import os,signal,sys; os.kill(int(sys.argv[1]), signal.SIGTERM)", str(web["pid"]))
        deadline = time.monotonic() + 45
        while True:
            result = sh("docker", "exec", web_id, "python3", "-I",
                        "/app/scripts/r6_coach_attestation.py", "web", revision, token_hex(16),
                        check=False)
            if result.returncode == 0:
                replacement = json.loads(result.stdout)
                if replacement["boot"] != web["boot"]:
                    break
            assert time.monotonic() < deadline, "new web application boot unproven"
            time.sleep(1)
        assert replacement["pid"] != web["pid"]
        assert replacement["heads"] == worker["heads"]
        assert probe(worker_id, "worker") == worker

        # A protected worker whose loaded flag differs from the reviewed
        # profile never starts consuming work: it exits before its heartbeat.
        sh("docker", "rm", "-f", worker_name, check=False)
        sh(*main, "run", "--no-deps", "-d", "--name", mismatched_name,
           "-e", "R6_RUNTIME_ADMISSION=required", "-e", f"APP_REVISION={revision}",
           "-e", "AI_COACH_PLAN_MUTATION_TOOLS_ENABLED=0", "worker")
        deadline = time.monotonic() + 90
        while inspect(mismatched_name)["State"]["Running"]:
            assert time.monotonic() < deadline, "mismatched protected worker kept running"
            time.sleep(1)
        assert inspect(mismatched_name)["State"]["ExitCode"] != 0
        logs = sh("docker", "logs", mismatched_name, check=False)
        assert "R6_COACH_WORKER_STARTUP_UNPROVEN" in logs.stdout + logs.stderr
    finally:
        sh("docker", "rm", "-f", worker_name, check=False)
        sh("docker", "rm", "-f", mismatched_name, check=False)
        sh(*main, "up", "-d", "--no-deps", "worker")
        helper(deploy, "remove", "--slot", "blue", "--expected-revision", revision)
        wait_port_released(deploy, "blue")



def test_b10_journal_uses_one_luks2_inode_and_lock_across_web_and_worker(stack, tmp_path):
    rev, deploy, main = stack["revision"], stack["deploy"], stack["main"]
    worker = f"{MAIN}-worker-1"
    mount = rt.JOURNAL_PATH
    journal = f"{mount}/journal.jsonl"

    def slot(action, color, *, bind="0", extra=()):
        return helper(deploy, action, "--slot", color, "--revision", rev,
                      *extra, analytics_journal=bind)

    def sudo(*args, check=True):
        return sh("sudo", "-n", *args, check=check)

    def refused_before_start():
        code, payload = slot("preflight", "blue", bind="1")
        assert code == 3 and "journal" in payload["detail"], payload

    assert not Path(rt.JOURNAL_DEVICE).exists()
    assert sh("mountpoint", "-q", mount, check=False).returncode != 0
    sudo("install", "-d", "-o", "0", "-g", "0", "-m", "0000", mount)
    refused_before_start()
    sh("docker", "exec", worker, "python", "-c",
       "import os,sys; sys.exit(os.access(sys.argv[1], os.W_OK))", mount)

    disk = tmp_path / "disposable-journal.img"
    with disk.open("wb") as handle:
        handle.truncate(48 * 1024 * 1024)
    keyfile = tmp_path / "synthetic-key"
    keyfile.touch(mode=0o600)
    keyfile.write_bytes(os.urandom(32))
    loop = sudo("losetup", "--find", "--show", str(disk)).stdout.strip()
    probe = None
    try:
        code, out = slot("start", "green")
        assert code == 0 and out["action"] == "started", out
        code, out = slot("verify", "green", bind="1", extra=("--allow-existing-files",))
        assert code == 0 and out["action"] == "verified", out

        sudo("mkfs.ext4", "-q", loop)
        sudo("mount", "-o", "rw,nodev,nosuid,noexec", loop, mount)
        try:
            refused_before_start()
        finally:
            sudo("umount", mount)

        sudo("modprobe", "dm_crypt")
        sudo("cryptsetup", "luksFormat", "--batch-mode", "--type", "luks2",
             "--pbkdf", "pbkdf2", "--iter-time", "10", "--key-file", str(keyfile), loop)
        sudo("cryptsetup", "open", "--type", "luks2", "--key-file", str(keyfile),
             loop, rt.JOURNAL_DM_NAME)
        sudo("mkfs.ext4", "-q", rt.JOURNAL_DEVICE)
        sudo("mount", "-o", "rw,nodev,nosuid,noexec", rt.JOURNAL_DEVICE, mount)
        sudo("chown", "10001:10001", mount)
        sudo("chmod", "0700", mount)
        sudo("install", "-m", "0600", "-o", "10001", "-g", "10001", "/dev/null", journal)
        assert rt.journal_device_id() == os.stat(mount).st_dev

        code, out = slot("start", "blue", bind="1")
        assert code == 0 and out["action"] == "started", out
        code, out = slot("verify", "blue", bind="1")
        assert code == 0 and out["action"] == "verified", out
        code, out = slot("verify", "green", bind="1", extra=("--allow-existing-files",))
        assert code == 0 and out["action"] == "verified", out

        sh(*main, "up", "-d", "--no-deps", "--force-recreate", "worker")
        wait_healthy(worker)
        web = slot_container("blue")["Id"]
        inode = ["stat", "-c", "%d:%i", journal]
        assert sh("docker", "exec", web, *inode).stdout == sh("docker", "exec", worker, *inode).stdout
        probe = subprocess.Popen(
            ["docker", "exec", "-i", web, "python", "-c",
             "import fcntl,sys; f=open(sys.argv[1],'r+'); "
             "fcntl.flock(f,fcntl.LOCK_EX); print('locked',flush=True); sys.stdin.read(1)", journal],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert select.select([probe.stdout], [], [], 20)[0] and probe.stdout.readline().strip() == "locked"
        busy = sh("docker", "exec", worker, "python", "-c",
                  "import fcntl,sys\nf=open(sys.argv[1],'r+')\n"
                  "try: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"
                  "except BlockingIOError: print('blocked')\n", journal)
        assert busy.stdout.strip() == "blocked"
        probe.communicate(input="q", timeout=20)
        assert probe.returncode == 0
    finally:
        if probe and probe.poll() is None:
            probe.communicate(input="q", timeout=20)
        for color in ("green", "blue"):
            helper(deploy, "remove", "--slot", color, "--expected-revision", rev)
        sh(*main, "stop", "worker", check=False)
        if sh("mountpoint", "-q", mount, check=False).returncode == 0:
            sudo("umount", mount)
        if Path(rt.JOURNAL_DEVICE).exists():
            sudo("cryptsetup", "close", rt.JOURNAL_DM_NAME)
        sudo("losetup", "--detach", loop)
