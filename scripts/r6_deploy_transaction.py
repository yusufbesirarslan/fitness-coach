#!/usr/bin/env python3
"""R6-03A: the exact-SHA blue/green production release transaction.

``scripts/production_deploy.sh`` (C) proves the outer lock, the controller's
authority, the candidate's currency on ``origin/main`` and its ancestry, then
materializes ``git archive DEPLOY_SHA`` into a private context directory and
runs THIS file from that context. Nothing in here is reached by a command that
failed those proofs.

The historical transaction (every arrow is a gate):

    baseline: canonical route status (legacy|blue|green), control-plane
      parity, serving revision proven from the running container, exact
      worker baseline (immutable image ID), Redis identity
    -> migration overlap gate (static, BEFORE any database I/O)
    -> exact image axisai-web:<DEPLOY_SHA> from the git-archive context,
       baked BUILD_REVISION proven with `docker run --network none`
    -> exact previous worker image pinned as rollback material
    -> release-prepare exactly once (the only DB mutation)
    -> candidate slot: web_slot_runtime.py start (admission) + verify
    -> immediate re-verify + route re-read (must still be the previous route)
    -> route switch through the root helper only
    -> post-switch proof: route, candidate, public /health, anonymous mobile
       ingress envelope
    -> worker -> exact candidate image (worker only; Redis/web untouched)
    -> checkout -> DEPLOY_SHA
    == COMMIT POINT ==
    -> bounded drain of the old backend (kernel socket observation)
    -> retirement of the old backend (legacy container or previous slot)
    -> housekeeping (warnings only; never rolls a committed release back)

Any failure before the commit point rolls back in the order route, previous
web proof, exact previous worker, candidate removal, checkout. A backend is
only ever removed once the route is PROVEN to point elsewhere. Database
migrations are never rolled back (expand-only by the gate).

ADULT CUTOVER: any candidate graph carrying ad17de1e0001 takes the additional
fail-closed admission path. After image/floor admission, remove/prove the old
web absent BEFORE release-prepare. Its port stays empty. Slot web registration
starts closed with a boot-bound local latch. Route/public proof and worker
replacement occur while that latch is CLOSED. Prove nginx old-generation
retirement, unchanged all-origin configuration, exact adult web/worker,
deletion-table/sequence ACLs, pooled UTC and full fence/floor before checkout
and registration reopening. Crossing the closure boundary disables ALL old
route/worker restoration, even on uncertain migration completion. Failures
keep the candidate and close its latch, report incomplete recovery, and require
the existing separately authorized recovery path. This path intentionally
interrupts web availability; it is not the historical overlap-safe rollout.

FORWARD RECOVERY (``--mode forward-recovery``; R6-R1-28). release-prepare
moves the schema past the previous revision, whose read-only boot then refuses
(``not_at_head``): once its processes die, the previous web can never be
re-verified, so the normal baseline above refuses every later run and no
protected deployment could restore service. Recovery without a same-head
receipt changes two gates:

* baseline proves the route, control plane, checkout, slot identities, worker
  identity and Redis, but tolerates a previous web/worker that cannot be
  proven (it records whether they were). Anything foreign is still refused;
* the live database must PROVE the post-migration state before release-prepare:
  every current Alembic head belongs to the candidate's reviewed graph and at
  least one is outside the previous revision's graph. Otherwise nothing past
  the image build happens (Green died before migration: a normal run is the
  path, never this one).

An unchanged adult graph can also have an outage after closure. Before
attempting closure on a slot-to-slot release, record exact live heads and
persist the cutover identity in Git metadata. A protected same-head retry
requires that pending receipt, the same live head set as the archived graph,
and the originally built image. It finishes closure and replays preparation
only if preparation was never durably proven. A committed receipt requires
a successor release.

It is reachable only through the protected workflow with an exact
``forward-recovery:<sha>:<run id>:<attempt>`` authorization (scripts/
deploy_control.py) and resumes any partial state the evidence names (candidate
already routed, stale candidate container, worker already replaced). When the
previous state was not proven, a failure NEVER routes back to it, restarts the
previous worker or removes the candidate: the old writer stays dead and the
result is exit 2 with the exact remaining state.

Exit codes: 0 committed and retired; 1 failed and the previous serving state
is proven; 2 failed and the previous serving state is NOT proven (manual
action, details on stderr); 3 committed but the old backend was not retired;
64 invalid invocation; 70 invalid timing contract.

Production constants (helper path, mapping path, image names) are module
constants. Tests build ``Transaction`` / ``HostOps`` in-process with fakes; the
command line can only ever use the production defaults.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import signal
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field, replace
from functools import wraps
from pathlib import Path, PurePosixPath
from typing import Callable, Optional
from urllib.parse import urlsplit, urlunsplit

SCRIPTS_DIR = Path(__file__).resolve().parent


def _load_sibling(name):
    """Load a sibling module by path. The engine runs under ``python3 -I``,
    which keeps the script directory off sys.path on purpose."""
    spec = importlib.util.spec_from_file_location(
        f"_r6_sibling_{name}", SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contract = _load_sibling("deploy_contract")
repair = _load_sibling("r6_repair_handoff")
coach = _load_sibling("r6_coach_attestation")

# â”€â”€ Identity contract â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
ROUTE_STATES = ("legacy", "blue", "green")
# Deterministic candidate rule. There is no slot input anywhere.
CANDIDATE_SLOT = {"legacy": "blue", "blue": "green", "green": "blue"}
# Cross-checked against the helper's own `status` backend before anything is
# trusted; tests pin these to deploy/nginx/web-slots.conf and the slot runtime.
ROUTE_BACKENDS = {"legacy": "127.0.0.1:5000", "blue": "127.0.0.1:5001",
                  "green": "127.0.0.1:5002"}
ROUTE_HELPER = "/usr/local/sbin/axisai-switch-web-slot"
ROUTE_COMMAND = ("sudo", "-n", ROUTE_HELPER)
ROUTE_MAPPING = "/etc/axisai/web-slots.conf"
# Installed privileged route authority vs. the candidate's repository bytes.
CONTROL_PLANE_FILES = (
    (ROUTE_HELPER, "scripts/axisai_switch_web_slot.py"),
    (ROUTE_MAPPING, "deploy/nginx/web-slots.conf"),
)
IMAGE_REPO = "axisai-web"
WORKER_ROLLBACK_REPO = "axisai-worker-rollback"
MOBILE_INGRESS_PATH = "/api/v1/account/me"
MOBILE_INGRESS_CODE = "AUTH_SESSION_EXPIRED"
SLOT_RUNTIME = "scripts/web_slot_runtime.py"
RELEASE_PREPARE_SERVICE = "release-prepare"
RELEASE_PREPARE_MEMORY = "640m"
LEGACY_STOP_GRACE_SECONDS = 45     # = the slot stop grace (gunicorn 30 s + 15 s)
WORKER_POLL_SECONDS = 5
PUBLIC_PROBE_DELAY_SECONDS = 5
PUBLIC_PROBE_ATTEMPTS = 12
INGRESS_PROBE_ATTEMPTS = 6
HTTP_TIMEOUT_SECONDS = 5
BUILD_CACHE_KEEP_BYTES = 4294967296
COMMAND_KILL_GRACE_SECONDS = 2
_SHA = re.compile(r"[0-9a-f]{40}")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")

# PRIV-K6 rollback gate, Layer B (release admission). Layer A -- the database
# completion-authority fence (migration d7e3a9c1f5b8) -- holds completion
# safety whatever this file does; this layer keeps the pipeline from SERVING,
# restoring or activating an image below the durable completion capability
# floor (availability and read correctness), and raises the floor only after
# the old backend is proven retired.
CAPABILITY = "workout_completion_claims_v1"
# Each capability names the migration that implements it. A declaration in a
# tree that lacks its implementation is refused, never trusted.
CAPABILITY_IMPLEMENTATION = {CAPABILITY: "d7e3a9c1f5b8"}
CAPABILITY_SOURCE = "release/completion-capabilities"
CAPABILITY_IMAGE_PATH = "/app/COMPLETION_CAPABILITIES"
CAPABILITY_FLOOR_PREFIX = "completion-floor: "
CAPABILITY_FLOOR_SERVICE = "completion-floor"
CAPABILITY_PROBE_SECONDS = 60
# Forward recovery records (never requires) the previous web. Its proof gets a
# bounded share of the baseline step so a dying web that never turns healthy
# cannot starve the worker/Redis identity proofs that follow.
RECOVERY_PREVIOUS_WEB_PROBE_SECONDS = 25
COACH_FINAL_PROOF_RESERVE_SECONDS = 45
ADULT_MIGRATION = "ad17de1e0001"
_FLOOR_STATES = {"raised", "absent"}
_FENCE_STATES = {"verified", "absent", "invalid"}

# R6-R1-28 forward recovery. The mode is never inferred: the protected
# controller passes it only for an exact run-attempt authorization.
MODES = ("normal", "forward-recovery", *repair.MODES)
SCHEMA_HEADS_PREFIX = "schema-heads: "
SCHEMA_HEADS_SERVICE = "schema-heads"
SAME_HEAD_RECEIPT = "axisai-r6-same-head.json"
_REVISION_ID = re.compile(r"[0-9a-z_]{1,64}")

EXIT_OK = 0
EXIT_ROLLED_BACK = 1
EXIT_ROLLBACK_INCOMPLETE = 2
EXIT_COMMITTED_RESIDUE = 3
EXIT_USAGE = 64
EXIT_CONTRACT = 70

_DEEP_PROBE_CODE = (
    "import json,urllib.request\n"
    "r=urllib.request.urlopen('http://127.0.0.1:5000/health?deep=1',timeout=5)\n"
    "p=json.load(r)\n"
    "f=p.get('flags')\n"
    "print(json.dumps({'http':r.status,'status':p.get('status'),"
    "'revision':p.get('revision'),'eligibility_enforced':"
    "f.get('ACCOUNT_ELIGIBILITY_ENABLED') if isinstance(f,dict) else None}))\n"
)


class StepFailed(Exception):
    """A gate refused. The transaction rolls back from the recorded state."""


class OpError(Exception):
    """A host operation failed or returned something that proves nothing."""


class PreparationCleanupUnproven(OpError):
    """The one-off migrator may still be running; recovery is incomplete."""


class DeadlineExhausted(StepFailed):
    pass


@dataclass(frozen=True)
class Container:
    id: str
    image_id: str
    status: str
    health: Optional[str]
    started_at: str
    app_revision: Optional[str]
    labels: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Route:
    state: str
    backend: str


@dataclass(frozen=True)
class SameHeadReceipt:
    previous: str
    candidate: str
    old_slot: str
    image: str
    prepared: bool = False
    committed: bool = False

    @classmethod
    def parse(cls, payload):
        if not isinstance(payload, dict) or set(payload) != {
                "previous", "candidate", "old_slot", "image", "prepared", "committed"}:
            raise ValueError("invalid receipt fields")
        record = cls(**payload)
        if (not _SHA.fullmatch(record.previous) or not _SHA.fullmatch(record.candidate)
                or record.previous == record.candidate or record.old_slot not in ("blue", "green")
                or not _IMAGE_ID.fullmatch(record.image) or type(record.prepared) is not bool
                or type(record.committed) is not bool or (record.committed and not record.prepared)):
            raise ValueError("invalid receipt identity")
        return record


# â”€â”€ Migration overlap gate (pure; static; no database) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _module_literal(tree, name):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            if isinstance(node.value, ast.Constant):
                return node.value.value
            return None
    return None


def _revisions_with_digests(versions_dir, expand_contract):
    found = {}
    for path in sorted(Path(versions_dir).glob("*.py")):
        raw = path.read_bytes()
        revision = _module_literal(ast.parse(raw.decode("utf-8")), "revision")
        if not isinstance(revision, str) or not revision:
            raise OpError(f"{path.name}: revision is not a module literal")
        if revision in found:
            raise OpError(f"duplicate migration revision {revision}")
        found[revision] = (path, expand_contract.normalized_digest(raw))
    return found


def classify_migration_delta(previous_dir, candidate_dir, expand_contract):
    """Classify every migration the candidate adds over the previous revision.

    Returns ``(delta, problems)``; ``delta`` maps revision -> classification.
    The candidate must pass the repository gate as a whole. Each delta
    migration must then be overlap-safe:

    * declared ``expand`` (rules already enforced by the gate)       -> safe
    * declared ``contract``                                          -> REFUSE
    * a pre-contract historical migration the previous revision never
      ran: it carries no declaration, so it must pass the SAME expand rules
      on its own source (``downgrade`` excluded)                     -> safe/REFUSE
    * anything else (undeclared, unparsable)                         -> REFUSE

    A migration the previous revision has that the candidate lost, or whose
    bytes the candidate changed, is refused too: shipped history is immutable.
    """
    problems = []
    scan = expand_contract.scan(versions_dir=Path(candidate_dir))
    for name, found in sorted(scan["violations"].items()):
        problems += [f"{name}: {problem}" for problem in found]
    previous = _revisions_with_digests(previous_dir, expand_contract)
    candidate = _revisions_with_digests(candidate_dir, expand_contract)
    for revision in sorted(set(previous) - set(candidate)):
        problems.append(f"{revision}: removed by the candidate")
    for revision in sorted(set(previous) & set(candidate)):
        if previous[revision][1] != candidate[revision][1]:
            problems.append(f"{revision}: modified after it shipped")
    delta = {}
    for revision in sorted(set(candidate) - set(previous)):
        declared = scan["classes"].get(revision)
        if declared == expand_contract.EXPAND:
            delta[revision] = "expand"
        elif declared == expand_contract.CONTRACT:
            delta[revision] = "contract"
            problems.append(f"{revision}: contract migration cannot overlap two "
                            "serving revisions")
        elif declared == "historical":
            path = candidate[revision][0]
            visitor = expand_contract._Scope()
            visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
            if visitor.problems:
                delta[revision] = "historical-unsafe"
                problems += [f"{revision}: {p}" for p in visitor.problems]
            else:
                delta[revision] = "historical-expand"
        else:
            delta[revision] = "unclassified"
            problems.append(f"{revision}: not classified as overlap-safe")
    return delta, problems


# â”€â”€ Host operations (all side effects live here) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def parse_capability_manifest(text):
    """Strict grammar: one known token per line, newline-terminated, no blank
    line, no duplicate. Returns a frozenset, or None when it is malformed."""
    if not isinstance(text, str) or not text.endswith("\n"):
        return None
    tokens = text[:-1].split("\n")
    if (not tokens or any(t not in CAPABILITY_IMPLEMENTATION for t in tokens)
            or len(set(tokens)) != len(tokens)):
        return None
    return frozenset(tokens)


def parse_schema_heads(payload):
    """The validated ``schema-heads`` answer as a non-empty frozenset of
    revision ids, or None (unknown, missing table, malformed)."""
    if (not isinstance(payload, dict) or payload.get("result") != "ok"
            or payload.get("has_table") is not True):
        return None
    current = payload.get("current")
    if (not isinstance(current, list) or not current
            or not all(isinstance(r, str) and _REVISION_ID.fullmatch(r) for r in current)
            or len(set(current)) != len(current)):
        return None
    return frozenset(current)


def release_prepare_container_name(revision):
    return f"axisai-release-prepare-{revision[:12]}"


def parse_floor_status(payload):
    """The validated ``completion-floor status`` answer, or None (unknown)."""
    if not isinstance(payload, dict) or payload.get("result") != "ok":
        return None
    if (payload.get("capability") != CAPABILITY
            or payload.get("floor") not in _FLOOR_STATES
            or payload.get("fence") not in _FENCE_STATES
            or not isinstance(payload.get("claims_present"), bool)):
        return None
    return {key: payload[key] for key in ("floor", "fence", "claims_present")}


def _bounded_run(argv, timeout, env=None, cwd=None):
    """One external command in its own process group, hard-bounded.

    On timeout the whole group gets SIGTERM, then SIGKILL after a short
    grace: a docker CLI child must not outlive the budget that started it."""
    if timeout <= 0:
        raise OpError(f"{argv[0]}: no time left")
    try:
        proc = subprocess.Popen(
            list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, cwd=cwd, start_new_session=True)
    except OSError as exc:
        raise OpError(f"{argv[0]} unavailable: {type(exc).__name__}") from exc
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        for sig, grace in ((signal.SIGTERM, COMMAND_KILL_GRACE_SECONDS),
                           (signal.SIGKILL, None)):
            try:
                os.killpg(proc.pid, sig)
            except OSError:
                pass
            try:
                proc.communicate(timeout=grace)
                break
            except subprocess.TimeoutExpired:
                continue
        raise OpError(f"{argv[0]} {argv[1] if len(argv) > 1 else ''} "
                      f"timed out after {int(timeout)}s")
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _http_get(url, timeout):
    """Anonymous GET: no credentials, no cookies, no Authorization."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "axisai-deploy-probe", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(65536)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(65536)


def _host_operation(func):
    """Sequential commands in one host operation share one monotonic cutoff."""
    @wraps(func)
    def bounded(self, *args, **kwargs):
        timeout = kwargs.get("timeout", args[-1] if args else None)
        previous = self._command_deadline
        deadline = self.clock() + timeout
        self._command_deadline = min(previous, deadline) if previous is not None else deadline
        try:
            return func(self, *args, **kwargs)
        finally:
            self._command_deadline = previous
    return bounded


class HostOps:
    """Real host operations. Every method takes a hard timeout (seconds)."""

    def __init__(self, *, deploy_dir, context_dir, work_dir, main_project, deploy_sha,
                 previous_commit, run=_bounded_run, http_get=_http_get,
                 route_command=ROUTE_COMMAND, control_plane_files=CONTROL_PLANE_FILES,
                 trusted_uid=0, python=None, environ=None):
        self.deploy_dir = Path(deploy_dir)
        self.context = Path(context_dir)
        self.work = Path(work_dir)
        self.trusted_uid = trusted_uid
        self.main = main_project
        self.deploy_sha = deploy_sha
        self.previous_commit = previous_commit
        self._run = run
        self.clock = time.monotonic
        self._command_deadline = None
        self._http_get = http_get
        self.route_command = tuple(route_command)
        self.control_plane_files = tuple(control_plane_files)
        self.python = python or sys.executable
        self.environ = dict(os.environ if environ is None else environ)
        self.network = f"{main_project}_default"
        self.coach_web = None
        self.coach_pair = None

    # plumbing
    def _command(self, argv, timeout, env=None):
        if self._command_deadline is not None:
            timeout = min(timeout, self._command_deadline - self.clock())
        # subprocess timeout is followed by a bounded kill grace; reserve both.
        timeout -= COMMAND_KILL_GRACE_SECONDS
        if timeout <= 0:
            raise OpError(f"{argv[0]}: operation deadline exhausted")
        return self._run(argv, timeout, env)

    def _ok(self, argv, timeout, what):
        rc, out, err = self._command(argv, timeout, self.environ)
        if rc != 0:
            raise OpError(f"{what} failed (exit {rc}): {err.strip()[-300:]}")
        return out

    def _docker(self, timeout, *args, what=None):
        return self._ok(["docker", *args], timeout, what or f"docker {args[0]}")

    def _compose(self, timeout, compose_file, override, *args):
        return self._docker(
            timeout, "compose", "--project-directory", str(self.deploy_dir),
            "-p", self.main, "-f", str(compose_file), "-f", str(override), *args,
            what=f"docker compose {args[0]}")

    # workspace
    def _receipt_path(self, timeout):
        directory = Path(self._ok(["git", "-C", str(self.deploy_dir), "rev-parse",
                                  "--absolute-git-dir"], timeout, "Git metadata path").strip())
        if not directory.is_absolute():
            raise OSError("Git metadata directory is not absolute")
        metadata = directory.lstat()
        if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid not in (0, os.geteuid())
                or metadata.st_mode & 0o022):
            raise OSError("unsafe Git metadata directory")
        return directory / SAME_HEAD_RECEIPT

    def _read_receipt(self, path):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as source:
                metadata = os.fstat(source.fileno())
                if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                        or stat.S_IMODE(metadata.st_mode) != 0o600 or metadata.st_nlink != 1
                        or metadata.st_size > 4096):
                    raise ValueError("unsafe receipt metadata")
                raw = source.read(4097)
                payload = json.loads(raw)
                if isinstance(payload, dict) and "repair_handoff_v1" in payload:
                    return repair.RepairReceipt.parse(payload, SameHeadReceipt.parse)
                if len(raw) > 1024:
                    raise ValueError("oversized same-head receipt")
                return SameHeadReceipt.parse(payload)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as exc:
            raise OpError("same-head receipt unreadable or invalid") from exc

    def read_same_head_receipt(self, timeout):
        try:
            return self._read_receipt(self._receipt_path(timeout))
        except OSError as exc:
            raise OpError("same-head receipt directory unavailable") from exc

    def _write_receipt(self, path, record):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                payload = record.payload() if isinstance(record, repair.RepairReceipt) else asdict(record)
                json.dump(payload, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError as exc:
            raise OpError("could not persist same-head receipt") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def write_same_head_receipt(self, record, timeout):
        try:
            self._write_receipt(self._receipt_path(timeout), record)
        except OSError as exc:
            raise OpError("same-head receipt directory unavailable") from exc

    def archive_repair_receipt(self, record, timeout):
        path = self._receipt_path(timeout).with_name(f"axisai-r6-repair-{record.stage.revision}.json")
        archived = self._read_receipt(path)
        if archived is None:
            self._write_receipt(path, record)
        elif archived != record:
            raise OpError("existing repair archive differs from the committed receipt")

    @_host_operation
    def repair_source_identity(self, stage, previous, timeout):
        """All source objects are exact Git objects obtained by the protected wrapper."""
        def git(*args):
            return self._ok(["git", "-C", str(self.deploy_dir), *args], timeout,
                            "repair source identity").strip()

        git("merge-base", "--is-ancestor", previous, stage.failed)
        git("merge-base", "--is-ancestor", stage.failed, stage.revision)
        if (git("rev-parse", "--verify", f"{stage.failed}^{{tree}}") != stage.failed_tree
                or git("rev-parse", "--verify", f"{stage.revision}^{{tree}}") != stage.tree):
            raise OpError("repair tree differs from the authorized source")
        trees = {git("rev-parse", "--verify", f"{rev}:migrations")
                 for rev in (previous, stage.failed, stage.revision)}
        if len(trees) != 1 or not _SHA.fullmatch(next(iter(trees))):
            raise OpError("repair requires identical migration trees")

    def use_recovery_previous(self, previous, timeout):
        self._ok(["git", "-C", str(self.deploy_dir), "merge-base", "--is-ancestor",
                  previous, self.deploy_sha], timeout, "same-head recovery ancestry")
        self.previous_commit = previous

    @_host_operation
    def prepare_workspace(self, timeout):
        """Fill the private work dir (a sibling of the archive context, never
        inside it, so nothing here can enter the image build): the previous
        revision's Compose file and migrations, plus a `.env` link (never a
        copy) so Compose resolves env_file the same from here or the checkout."""
        try:
            (self.work / ".env").symlink_to(self.deploy_dir / ".env")
            previous = self._ok(["git", "-C", str(self.deploy_dir), "show",
                                 f"{self.previous_commit}:docker-compose.yml"],
                                timeout, "git show previous docker-compose.yml")
            (self.work / "previous-compose.yml").write_text(previous, encoding="utf-8")
            archive = self.work / "previous-migrations.tar"
            self._ok(["git", "-C", str(self.deploy_dir), "archive", "--format=tar",
                      "-o", str(archive), self.previous_commit, "migrations/versions"],
                     timeout, "git archive previous migrations")
            with tarfile.open(archive) as tar:
                tar.extractall(self.work / "previous", filter="data")
        except (OSError, tarfile.TarError) as exc:
            raise OpError(f"workspace preparation failed: {exc}") from exc

    def link_context_env(self, timeout):
        """After the image is built: the slot runtime and Compose read
        `.env` relative to the context. A link, so no secret is copied."""
        link = self.context / ".env"
        try:
            if link.exists() or link.is_symlink():
                raise OpError(f"{link} already exists in the archive context")
            link.symlink_to(self.deploy_dir / ".env")
        except OSError as exc:
            raise OpError(f"context .env link failed: {exc}") from exc

    def migration_delta(self, timeout):
        expand_contract = _load_sibling("migration_expand_contract")
        try:
            return classify_migration_delta(
                self.work / "previous" / "migrations" / "versions",
                self.context / "migrations" / "versions", expand_contract)
        except (OSError, SyntaxError, ValueError, UnicodeError) as exc:
            raise OpError(f"migration delta unreadable: {exc}") from exc


    # route authority (the helper is the only reader and writer)
    def _route(self, args, timeout):
        rc, out, err = self._command([*self.route_command, *args], timeout, self.environ)
        lines = [line for line in out.splitlines() if line.strip()]
        fields = {}
        if len(lines) == 1:
            for token in lines[0].split(" "):
                key, sep, value = token.partition("=")
                if not sep or key in fields:
                    fields = {}
                    break
                fields[key] = value
        return rc, fields, err.strip()[-500:]

    def route_status(self, timeout):
        rc, fields, err = self._route(["status"], timeout)
        if rc != 0 or fields.get("op") != "status" or fields.get("result") != "ok":
            raise OpError(f"route status unproven (exit {rc}, "
                          f"result={fields.get('result')}): {err}")
        return Route(fields.get("state", ""), fields.get("backend", ""))

    def route_switch(self, target, timeout):
        rc, fields, err = self._route(["switch", target], timeout)
        if rc != 0 or fields.get("result") != "switched" or fields.get("to") != target:
            raise OpError(f"route switch to {target} failed (exit {rc}, "
                          f"result={fields.get('result')}): {err}")
        return fields

    def control_plane_mismatches(self, timeout):
        problems = []
        for installed, repo_rel in self.control_plane_files:
            try:
                status = os.lstat(installed)
                with open(installed, "rb") as handle:
                    installed_bytes = handle.read()
            except OSError as exc:
                problems.append(f"{installed}: unreadable ({exc.strerror})")
                continue
            if (not stat.S_ISREG(status.st_mode) or status.st_uid != self.trusted_uid
                    or status.st_mode & 0o022):
                problems.append(f"{installed}: not a root-owned, non-writable file")
            candidate = (self.context / repo_rel).read_bytes()
            if hashlib.sha256(installed_bytes).digest() != hashlib.sha256(candidate).digest():
                problems.append(f"{installed} differs from the candidate's {repo_rel}")
        # The existing outer lock is exclusive here. An orphan daemon-side
        # Docker exec must be absent before any schema preparation, even when
        # this deployment opts out of new Apple credential transport.
        scheduler = _load_sibling("apple_release_scheduler")
        def run(argv, timeout=10, pass_fds=()):
            rc, out, _err = self._command(argv, min(timeout, 10), self.environ)
            if rc:
                raise scheduler.Refused("SCHEDULER_INSPECTION_FAILED")
            return out.strip()
        try:
            scheduler.no_surviving_passes(run)
            if (self.environ.get("AXISAI_WEB_SLOT_APPLE_FILES", "0") == "1"
                    or Path(scheduler.INSTALLED).exists()):
                scheduler.installed(self.context, self.deploy_dir, run, self.trusted_uid)
        except scheduler.Refused as exc:
            # Closed refusal codes only; never command output or file content.
            code = str(exc) if re.fullmatch(r"[A-Z_]{1,64}", str(exc)) else "REFUSED"
            problems.append(f"Apple scheduler ownership/source/execution unproven ({code})")
        except (OSError, ValueError) as exc:
            problems.append("Apple scheduler ownership/source/execution unproven "
                            f"({type(exc).__name__})")
        return problems

    # git
    def checkout_head(self, timeout):
        return self._ok(["git", "-C", str(self.deploy_dir), "rev-parse", "--verify",
                         "HEAD^{commit}"], timeout, "git rev-parse").strip()

    def checkout_reset(self, revision, timeout):
        self._ok(["git", "-C", str(self.deploy_dir), "reset", "--hard", revision],
                 timeout, "git reset --hard")

    # containers
    def _inspect(self, ids, timeout):
        if not ids:
            return []
        try:
            raw = json.loads(self._docker(timeout, "inspect", *ids))
        except ValueError as exc:
            raise OpError("docker inspect returned invalid JSON") from exc
        found = []
        for item in raw:
            config = item.get("Config") or {}
            state = item.get("State") or {}
            env = dict(entry.split("=", 1) for entry in config.get("Env") or []
                       if "=" in entry)
            found.append(Container(
                id=item.get("Id", ""), image_id=item.get("Image", ""),
                status=state.get("Status", ""),
                health=(state.get("Health") or {}).get("Status"),
                started_at=state.get("StartedAt", ""),
                app_revision=env.get("APP_REVISION"),
                labels=dict(config.get("Labels") or {})))
        return found

    @_host_operation
    def _service(self, service, timeout):
        ids = self._docker(
            timeout, "ps", "-a", "--filter", f"label=com.docker.compose.project={self.main}",
            "--filter", f"label=com.docker.compose.service={service}",
            "--format", "{{.ID}}").split()
        return [c for c in self._inspect(ids, timeout)
                if c.labels.get("com.docker.compose.oneoff") != "True"]

    def main_web(self, timeout):
        return self._service("web", timeout)

    def worker(self, timeout):
        return self._service("worker", timeout)

    def redis(self, timeout):
        return self._service("redis", timeout)

    @_host_operation
    def container(self, container_id, timeout):
        rc, out, err = self._command(["docker", "container", "inspect", "--format",
                                  "{{.Id}}", container_id], timeout, self.environ)
        if rc != 0:
            if re.fullmatch(r"(?:Error: |Error response from daemon: )?No such (?:container|object): "
                            + re.escape(container_id), err.strip(), re.IGNORECASE):
                return None
            raise OpError(f"docker container inspect failed (exit {rc})")
        found = self._inspect([container_id], timeout)
        return found[0] if found else None

    def container_build_revision(self, container_id, timeout):
        return self._docker(timeout, "exec", container_id, "cat",
                            "/app/BUILD_REVISION").strip()

    def container_deep_health_revision(self, container_id, timeout, *, require_eligibility=True):
        # Legacy (main-project) PREVIOUS web only; candidates are always verified
        # through slot_verify, which refuses an eligibility waiver for deploy_sha.
        out = self._docker(timeout, "exec", container_id, "python3", "-c",
                           _DEEP_PROBE_CODE)
        try:
            payload = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError) as exc:
            raise OpError("deep health returned no JSON") from exc
        if payload.get("http") != 200 or payload.get("status") != "ok":
            raise OpError("deep health is not ok")
        if require_eligibility and payload.get("eligibility_enforced") is not True:
            raise OpError("loaded account eligibility enforcement is unproven")
        return payload.get("revision")

    # slots (web_slot_runtime.py owns every slot Docker rule)
    def _slot(self, timeout, *args):
        argv = [self.python, "-I", str(self.context / SLOT_RUNTIME),
                "--deploy-dir", str(self.context), "--main-project", self.main, *args]
        rc, out, err = self._command(argv, timeout, self.environ)
        try:
            payload = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            payload = {"error": "no-json", "detail": err.strip()[-300:]}
        return rc, payload

    def slot_start(self, slot, revision, timeout):
        rc, payload = self._slot(timeout, "start", "--slot", slot, "--revision", revision)
        if rc != 0 or payload.get("action") not in ("started", "already-running"):
            raise OpError(f"slot {slot} start refused (exit {rc}): {payload}")
        return payload

    def slot_verify(self, slot, revision, timeout, *, require_eligibility=True):
        # Previous releases may predate injection or use the prior mode.
        # Candidate verification always requires this deployment's exact mode.
        # Only a PREVIOUS release's eligibility proof may be deferred (first
        # adult transition, see Transaction._previous_eligibility_gate).
        if revision == self.deploy_sha and not require_eligibility:
            raise OpError("candidate eligibility proof cannot be waived")
        flags = ["--require-eligibility"] if require_eligibility else []
        if revision != self.deploy_sha:
            flags.append("--allow-existing-files")
        rc, payload = self._slot(timeout, "verify", "--slot", slot,
                                 "--revision", revision, *flags)
        if (rc != 0 or payload.get("deep_health_revision") != revision
                or (require_eligibility and payload.get("eligibility_enforced") is not True)):
            raise OpError(f"slot {slot} verify failed (exit {rc}): {payload}")
        if revision == self.deploy_sha and self.environ.get("AXISAI_WEB_SLOT_APPLE_FILES", "0") == "1":
            scheduler = _load_sibling("apple_release_scheduler")
            config = scheduler.configuration(scheduler.trusted_file(scheduler.CONFIG, self.trusted_uid))
            cid = payload.get("container", {}).get("id", "")
            if not re.fullmatch(r"[0-9a-f]{12}", cid):
                raise OpError("Apple runner candidate container unproven")
            full_id = self._docker(timeout, "inspect", "--format", "{{.Id}}", cid).strip()
            if not scheduler.CID.fullmatch(full_id) or not full_id.startswith(cid):
                raise OpError("Apple runner candidate identity mismatch")
            cid = full_id
            proof = self._docker(timeout, "exec", "-e", "FITX_STARTUP_MODE=read-only",
                                 "-e", "FITX_SKIP_DB_INIT=0", cid,
                                 "/usr/bin/timeout", "--signal=KILL", "20",
                                 "python", scheduler.PASS, revision, str(config["limit"]), "--check")
            if proof.strip().splitlines()[-1:] != ["APPLE_RELEASE_PASS=READY"]:
                raise OpError("Apple runner candidate readiness unproven")
        return payload

    def slot_inspect(self, slot, timeout):
        rc, payload = self._slot(timeout, "inspect", "--slot", slot)
        if rc != 0 or "containers" not in payload:
            raise OpError(f"slot {slot} inspect failed (exit {rc}): {payload}")
        return payload["containers"]

    def slot_remove(self, slot, revision, timeout):
        """True when the slot no longer holds `revision`. A refusal means the
        slot holds something else, which this transaction never removes."""
        rc, payload = self._slot(timeout, "remove", "--slot", slot,
                                 "--expected-revision", revision)
        if rc == 0 and payload.get("action") in ("absent", "removed"):
            return payload["action"]
        if rc == 3:
            return "foreign"
        raise OpError(f"slot {slot} remove failed (exit {rc}): {payload}")

    # images
    def build_image(self, revision, timeout):
        self._docker(timeout, "build", "--build-arg", f"BUILD_REVISION={revision}",
                     "-t", f"{IMAGE_REPO}:{revision}", str(self.context))

    def image_id(self, reference, timeout):
        out = self._docker(timeout, "image", "inspect", "--format", "{{.Id}}",
                           reference).strip()
        if not _IMAGE_ID.fullmatch(out):
            raise OpError(f"{reference} has no immutable image ID")
        return out

    def image_baked_revision(self, reference, timeout):
        return self._docker(timeout, "run", "--rm", "--pull", "never", "--network",
                            "none", "--entrypoint", "cat", reference,
                            "/app/BUILD_REVISION").strip()

    def tag_image(self, image_id, tag, timeout):
        self._docker(timeout, "tag", image_id, tag)

    # release preparation: the one migration authority
    @_host_operation
    def release_prepare(self, revision, timeout):
        override = self.work / "release-prepare.yml"
        override.write_text(
            "services:\n"
            f"  {RELEASE_PREPARE_SERVICE}:\n"
            f"    image: '{IMAGE_REPO}:{revision}'\n"
            "    pull_policy: never\n"
            "    env_file: [.env]\n"
            "    environment:\n"
            "      FITX_SKIP_DB_INIT: '1'\n"
            f"      APP_REVISION: '{revision}'\n"
            "    entrypoint: ['flask', '--app', 'starter', 'release-prepare']\n"
            f"    mem_limit: {RELEASE_PREPARE_MEMORY}\n"
            "    logging:\n"
            "      driver: json-file\n"
            "      options: {max-size: '10m', max-file: '3'}\n",
            encoding="utf-8")
        name = release_prepare_container_name(revision)
        if timeout <= 30 + COMMAND_KILL_GRACE_SECONDS:
            raise OpError("release-prepare has no cleanup reserve")
        try:
            self._compose(timeout - 30, self.context / "docker-compose.yml", override,
                          "run", "--rm", "--no-deps", "-T", "--name", name,
                          RELEASE_PREPARE_SERVICE)
        except OpError:
            # A killed CLI can leave the one-off container running: remove it
            # so nothing keeps migrating after the transaction gave up.
            try:
                # Reserve five seconds for an absence proof after --rm.
                self._docker(25, "rm", "-f", name, what="release-prepare cleanup")
            except OpError as cleanup_error:
                try:
                    absent = self.container(name, 5) is None
                except OpError:
                    absent = False
                if not absent:
                    raise PreparationCleanupUnproven(
                        f"release-prepare cleanup unproven: {cleanup_error}") from cleanup_error
            raise

    # worker (the only main-project service this transaction recreates)
    def worker_up(self, kind, image_tag, revision, timeout):
        compose = (self.context / "docker-compose.yml" if kind == "candidate"
                   else self.work / "previous-compose.yml")
        override = self.work / f"worker-{kind}.yml"
        override.write_text(
            "services:\n"
            "  worker:\n"
            f"    image: '{image_tag}'\n"
            "    pull_policy: never\n"
            "    environment:\n"
            f"      APP_REVISION: '{revision}'\n"
            "      R6_RUNTIME_ADMISSION: 'required'\n", encoding="utf-8")
        self._compose(timeout, compose, override, "up", "-d", "--no-deps",
                      "--no-build", "--pull", "never", "worker")

    # retirement
    def established_connections(self, backend, timeout):
        rc, out, err = self._command(["ss", "-H", "-t", "-n", "state", "established",
                                  "dst", backend], timeout, self.environ)
        if rc != 0:
            raise OpError(f"ss failed (exit {rc}): {err.strip()[-200:]}")
        return len([line for line in out.splitlines() if line.strip()])

    @_host_operation
    def stop_and_remove(self, container_id, timeout):
        self._docker(timeout, "stop", "--time", str(LEGACY_STOP_GRACE_SECONDS),
                     container_id)
        self._docker(timeout, "rm", container_id)

    @_host_operation
    def ingress_snapshot(self, state, candidate_slot, timeout):
        out = self._ok(["sudo", "-n", "/usr/bin/python3", "-I",
            str(self.context / "scripts/r6_ingress_admission.py"), state,
            candidate_slot or "any"], timeout, "ingress proof")
        try:
            proof = json.loads(out)
            if (not re.fullmatch("[0-9a-f]{64}", proof["configuration"])
                    or len(proof["master"]) != 2 or not proof["workers"]):
                raise ValueError()
            return proof
        except (KeyError, ValueError, TypeError) as exc:
            raise OpError("ingress proof malformed") from exc

    @_host_operation
    def adult_web_inventory(self, old_slot, old_revision, new_slot, revision, closed, timeout):
        ids = self._docker(timeout, "ps", "-q", "--no-trunc").split()
        if not ids:
            raise OpError("container inventory empty")
        fmt = "[{{json .Id}},{{json .Config.Labels}},{{json .NetworkSettings.Ports}}]"
        rows = self._docker(timeout, "inspect", "--format", fmt, *ids).splitlines()
        if len(rows) != len(ids):
            raise OpError("container inventory incomplete")
        seen = set()
        for line in rows:
            cid, labels, ports = json.loads(line)
            if cid not in ids or cid in seen:
                raise OpError("container identity ambiguous")
            seen.add(cid)
            labels, ports = labels or {}, ports or {}
            service = labels.get("com.docker.compose.service")
            project = labels.get("com.docker.compose.project")
            for bindings in ports.values():
                for binding in bindings or []:
                    if binding.get("HostIp") not in ("127.0.0.1", "::1"):
                        raise OpError("direct public container ingress")
            if service != "web":
                if ports.get("5000/tcp") or any(
                    b.get("HostPort") in ("5000", "5001", "5002")
                    for bindings in ports.values() for b in bindings or []):
                    raise OpError("foreign application origin")
                continue
            allowed = {f"axisai-web-{new_slot}": (revision, new_slot)}
            if not closed:
                allowed[self.main if old_slot == "legacy" else f"axisai-web-{old_slot}"] = (
                    old_revision or self.previous_commit, old_slot)
            if project not in allowed:
                raise OpError("obsolete or foreign web survives closure")
            expected_revision, slot = allowed[project]
            port = ROUTE_BACKENDS[slot].rsplit(":", 1)[1]
            if ports != {"5000/tcp": [{"HostIp": "127.0.0.1", "HostPort": port}]}:
                raise OpError("web origin binding mismatch")
            if self.container_build_revision(cid, timeout) != expected_revision:
                raise OpError("web origin revision mismatch")
        return True

    def _adult_cid(self, slot, revision, timeout):
        found = self.slot_inspect(slot, timeout)
        if len(found) != 1 or found[0].get("app_revision") != revision:
            raise OpError("adult candidate container identity unproven")
        return found[0]["id"]

    @_host_operation
    def close_old_worker(self, old_revision, timeout):
        workers = self.worker(timeout)
        if len(workers) > 1:
            raise OpError("worker closure identity ambiguous")
        if not workers or workers[0].app_revision == self.deploy_sha:
            return  # recovery already has no old worker
        worker = workers[0]
        if worker.app_revision != old_revision:
            raise OpError("foreign worker at closure")
        baked = self._docker(timeout, "run", "--rm", "--pull", "never", "--network", "none",
                             "--entrypoint", "cat", worker.image_id, "/app/BUILD_REVISION").strip()
        if baked != old_revision:
            raise OpError("old worker immutable revision unproven")
        self.stop_and_remove(worker.id, timeout)
        if self.container(worker.id, timeout) is not None:
            raise OpError("old worker removal unproven")

    def _adult_web_proof(self, cid, timeout):
        out = self._docker(timeout, "exec", cid, "python3", "-c",
            "import json,urllib.request; "
            "r=urllib.request.urlopen('http://127.0.0.1:5000/health?deep=1',timeout=5); "
            "p=json.load(r); print(json.dumps(p.get('r6_admission')))")
        try:
            p = json.loads(out)
            if (not isinstance(p, dict) or p.get("revision") != self.deploy_sha
                    or p.get("policy") != "dob_18_plus_v1"
                    or p.get("deletion_acl") is not True or p.get("pooled_utc") is not True
                    or not re.fullmatch("[0-9a-f]{32}", p.get("boot", ""))):
                raise ValueError()
            return p
        except (ValueError, TypeError) as exc:
            raise OpError("loaded adult web/ACL/pool proof missing") from exc

    def _coach_container(self, cid, timeout):
        return json.loads(self._docker(
            timeout, "inspect", "--format",
            "[{{json .Id}},{{json .Image}},{{json .State.StartedAt}},"
            "{{json .State.Status}},{{json .State.Health.Status}},"
            "{{json .RestartCount}},{{json .State.OOMKilled}}]", cid))

    def _coach_actor(self, cid, role, revision, image, slot, timeout, *, approved=None):
        try:
            before = self._coach_container(cid, timeout)
            # The protected archive supplies the verifier. Container-writable
            # files cannot substitute the peer/lineage check.
            client = Path(coach.__file__).read_text(encoding="utf-8")
            proof = json.loads(self._docker(timeout, "exec", cid, "python3", "-I", "-c",
                                            client, role, revision, secrets.token_hex(16)))
            after = self._coach_container(cid, timeout)
            if approved is None:
                tree = self._ok(["git", "-C", str(self.deploy_dir), "rev-parse", "--verify",
                                 f"{revision}^{{tree}}"], timeout, "Coach tree binding").strip()
                approved = coach.binding(revision, tree, image, slot, proof["heads"])
            actor = coach.bind_actor(proof, before, after, approved, role)
            if not actor["container"].startswith(cid):
                raise ValueError()
            return approved, actor
        except (KeyError, OSError, OpError, TypeError, ValueError):
            raise OpError(f"loaded Coach {role} attestation unproven") from None

    @_host_operation
    def adult_candidate_closed(self, slot, revision, candidate, timeout):
        cid = self._adult_cid(slot, revision, timeout)
        bound, actor = self._coach_actor(cid, "web", revision, candidate.image_id, slot, timeout)
        admission = self._adult_web_proof(cid, timeout)
        if ((actor["container"], actor["started"]) != (candidate.id, candidate.started_at)
                or admission.get("closed") is not True
                or coach.boot_digest(admission["boot"]) != actor["boot"]
                or any(admission.get(key) != actor[key] for key in ("pid", "start_ticks"))):
            raise OpError("candidate registration and Coach proof do not identify the same closed boot")
        observed = bound, actor
        if self.coach_web is not None and observed != self.coach_web:
            raise OpError("candidate Coach web boot changed")
        self.coach_web = observed

    @_host_operation
    def coach_release_proof(self, approved, timeout):
        """Read-only pair proof for a routed release and its later acceptance."""
        try:
            revision, tree, image, slot, heads = (
                approved[key] for key in ("revision", "tree", "image", "slot", "heads"))
            if approved != coach.binding(revision, tree, image, slot, heads):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise OpError("Coach release binding invalid") from None
        actual_tree = self._ok(["git", "-C", str(self.deploy_dir), "rev-parse", "--verify",
                                f"{revision}^{{tree}}"], timeout, "Coach tree binding").strip()
        if revision != self.deploy_sha or tree != actual_tree:
            raise OpError("Coach approved source tree unproven")
        expected_route = Route(slot, approved["backend"])
        if self.route_status(timeout) != expected_route:
            raise OpError("Coach serving route unproven")
        cid = self._adult_cid(slot, revision, timeout)
        workers = self.worker(timeout)
        if len(workers) != 1 or workers[0].app_revision != revision:
            raise OpError("Coach worker inventory unproven")
        _, web = self._coach_actor(cid, "web", revision, image, slot, timeout, approved=approved)
        _, worker = self._coach_actor(workers[0].id, "worker", revision, image, slot, timeout,
                                     approved=approved)
        # A Gunicorn child can be replaced without a new Docker boot. Bracket
        # the worker observation with the full web process check.
        _, web_after = self._coach_actor(cid, "web", revision, image, slot, timeout, approved=approved)
        if (web_after != web or self.route_status(timeout) != expected_route
                or self._adult_cid(slot, revision, timeout) != cid
                or self.worker(timeout) != workers):
            raise OpError("Coach serving route or inventory changed")
        try:
            digest = coach.fingerprint(approved, web, worker)
        except ValueError:
            raise OpError("Coach process pair unproven") from None
        return {"binding": approved, "web": web, "worker": worker, "digest": digest}

    @_host_operation
    def adult_runtime_proof(self, slot, revision, candidate_worker, timeout):
        if self.coach_web is None:
            raise OpError("Coach pre-switch proof absent")
        approved, web = self.coach_web
        cid = self._adult_cid(slot, revision, timeout)
        if self._adult_web_proof(cid, timeout).get("closed") is not True:
            raise OpError("candidate registration is not closed")
        pair = self.coach_release_proof(approved, timeout)
        if pair["web"] != web:
            raise OpError("candidate Coach web boot changed before registration")
        # Existing pooled UTC and deletion ACL receipt from the real worker.
        code = (
            "import json,pathlib; "
            "p=json.loads(pathlib.Path('/tmp/axisai-r6-worker-ready.json').read_text()); "
            "print(json.dumps({k:p[k] for k in "
            "('pid','start_ticks','revision','deletion_acl','pooled_utc')}))")
        worker = pair["worker"]
        if (worker["container"], worker["started"]) != (candidate_worker.id, candidate_worker.started_at):
            raise OpError("candidate Coach worker boot differs from the verified worker update")
        p = json.loads(self._docker(timeout, "exec", worker["container"], "python3", "-c", code))
        if (p.get("revision") != revision or p.get("deletion_acl") is not True
                or p.get("pooled_utc") is not True
                or any(p.get(key) != worker[key] for key in ("pid", "start_ticks"))):
            raise OpError("worker process ACL/pool proof missing")
        self.coach_pair = pair
        return True

    @_host_operation
    def coach_release_complete(self, timeout):
        if (self.coach_pair is None
                or self.coach_release_proof(self.coach_pair["binding"], timeout) != self.coach_pair):
            raise OpError("loaded Coach process pair changed")
        return self.coach_pair["digest"]

    @_host_operation
    def registration_latch(self, slot, revision, action, timeout):
        if action == "close":
            found = self.slot_inspect(slot, timeout)
            if not found:
                return  # absence is closed; a future boot starts latched
            if len(found) != 1 or found[0].get("app_revision") != revision:
                raise OpError("registration closure container identity unproven")
            cid = found[0]["id"]
            if found[0].get("status") != "running":
                state = json.loads(self._docker(timeout, "inspect", "--format",
                    "[{{json .State.Running}},{{json .State.Pid}}]", cid))
                if state != [False, 0]:
                    raise OpError("nonrunning registration process absence unproven")
                return  # existing stale-candidate cleanup owns recreation
        else:
            cid = self._adult_cid(slot, revision, timeout)
        path = "/tmp/axisai-r6-registration-open.json"
        if action == "close":
            code = ("from pathlib import Path; p=Path(" + repr(path) + "); "
                    "p.unlink(missing_ok=True); assert not p.exists()")
            self._docker(timeout, "exec", cid, "python3", "-c", code)
            return
        if action != "open":
            raise OpError("unknown registration latch operation")
        self.coach_release_complete(timeout)
        p = self._adult_web_proof(cid, timeout)
        if (p.get("closed") is not True
                or coach.boot_digest(p["boot"]) != self.coach_pair["web"]["boot"]):
            raise OpError("registration opening requires a closed boot")
        receipt = json.dumps({"boot": p["boot"], "revision": revision})
        code = ("from pathlib import Path; p=Path(" + repr(path) + "); "
                "t=p.with_suffix('.tmp'); t.write_text(" + repr(receipt) + "); t.replace(p)")
        self._docker(timeout, "exec", cid, "python3", "-c", code)
        after = self._adult_web_proof(cid, timeout)
        if after.get("boot") != p["boot"] or after.get("closed") is not False:
            raise OpError("registration open readback unproven")
        return self.coach_release_complete(timeout)

    def reload_generation(self, slot, timeout):
        self._reload_generation(slot, slot, timeout)

    def reload_repair_generation(self, slot, allowed_slot, timeout):
        self._reload_generation(slot, allowed_slot, timeout)

    def _reload_generation(self, slot, candidate, timeout):
        self._ok(["sudo", "-n", "/usr/bin/python3", "-I",
            str(self.context / "scripts/r6_ingress_admission.py"), slot, candidate, "reload"],
            timeout, "unchanged route generation barrier")

    # completion capability (PRIV-K6 rollback gate Layer B)
    def image_capability_manifest(self, image_id, timeout):
        """The manifest baked into the EXACT image ID (never a tag), or None
        when the image has none or it cannot be read: no capability."""
        if not _IMAGE_ID.fullmatch(image_id or ""):
            raise OpError("capability manifest needs an immutable image ID")
        rc, out, _ = self._command(
            ["docker", "run", "--rm", "--pull", "never", "--network", "none",
             "--entrypoint", "cat", image_id, CAPABILITY_IMAGE_PATH],
            timeout, self.environ)
        return out if rc == 0 else None

    def source_capability_manifest(self, which, timeout):
        """The reviewed manifest in the source tree of the candidate archive or
        of the previous commit, or None when that tree has none."""
        if which == "candidate":
            path = self.context / CAPABILITY_SOURCE
            try:
                if path.is_symlink() or not path.is_file():
                    return None
                return path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                raise OpError(f"candidate capability manifest unreadable: {exc}") from exc
        rc, out, _ = self._command(
            ["git", "-C", str(self.deploy_dir), "show",
             f"{self.previous_commit}:{CAPABILITY_SOURCE}"], timeout, self.environ)
        return out if rc == 0 else None

    def source_migration_revisions(self, which, timeout):
        directory = (self.context / "migrations" / "versions" if which == "candidate"
                     else self.work / "previous" / "migrations" / "versions")
        expand_contract = _load_sibling("migration_expand_contract")
        try:
            return frozenset(_revisions_with_digests(directory, expand_contract))
        except (OSError, SyntaxError, ValueError, UnicodeError) as exc:
            raise OpError(f"{which} migrations unreadable: {exc}") from exc

    @_host_operation
    def completion_floor(self, image_id, revision, action, timeout):
        """``flask completion-floor status|raise`` once, in a one-off container
        of the EXACT candidate image ID; returns its one machine line."""
        if action not in ("status", "raise") or not _IMAGE_ID.fullmatch(image_id or ""):
            raise OpError("invalid completion-floor invocation")
        entrypoint = ["flask", "--app", "starter", "completion-floor", action]
        if action == "raise":
            entrypoint += ["--revision", revision]
        return self._machine_one_off(
            CAPABILITY_FLOOR_SERVICE, f"completion-floor-{action}", image_id, revision,
            entrypoint, CAPABILITY_FLOOR_PREFIX, f"completion-floor {action}", timeout)

    @_host_operation
    def schema_heads(self, image_id, revision, timeout, *, require_at_head=False):
        """``flask schema-heads`` once, read-only, in a one-off container of the
        EXACT candidate image ID; returns its one machine line (forward
        recovery's post-migration evidence)."""
        if not _IMAGE_ID.fullmatch(image_id or ""):
            raise OpError("invalid schema-heads invocation")
        entrypoint = ["flask", "--app", "starter", "schema-heads"]
        if require_at_head:
            entrypoint.append("--require-at-head")
        return self._machine_one_off(
            SCHEMA_HEADS_SERVICE, "schema-heads", image_id, revision,
            entrypoint, SCHEMA_HEADS_PREFIX, "schema-heads", timeout)

    def _machine_one_off(self, service, label, image_id, revision, entrypoint, prefix,
                         what, timeout):
        """One ``compose run --rm`` of the exact image that prints exactly one
        ``prefix``-tagged JSON object; anything else is unproven."""
        override = self.work / f"{label}.yml"
        override.write_text(
            "services:\n"
            f"  {service}:\n"
            f"    image: '{image_id}'\n"
            "    pull_policy: never\n"
            "    env_file: [.env]\n"
            "    environment:\n"
            "      FITX_SKIP_DB_INIT: '1'\n"
            f"      APP_REVISION: '{revision}'\n"
            f"    entrypoint: {json.dumps(entrypoint)}\n"
            f"    mem_limit: {RELEASE_PREPARE_MEMORY}\n"
            "    logging:\n"
            "      driver: json-file\n"
            "      options: {max-size: '10m', max-file: '3'}\n",
            encoding="utf-8")
        name = f"axisai-{label}-{revision[:12]}"
        if timeout <= 15 + COMMAND_KILL_GRACE_SECONDS:
            raise OpError(f"{what.split(' ')[0]} has no cleanup reserve")
        try:
            rc, out, err = self._command(
                ["docker", "compose", "--project-directory", str(self.deploy_dir),
                 "-p", self.main, "-f", str(self.context / "docker-compose.yml"),
                 "-f", str(override), "run", "--rm", "--no-deps", "-T", "--name", name,
                 service], timeout - 15, self.environ)
        except OpError:
            # A killed CLI can leave the one-off container running; best effort.
            try:
                self._command(["docker", "rm", "-f", name], 12, self.environ)
            except OpError:
                pass
            raise
        lines = [line[len(prefix):] for line in out.splitlines()
                 if line.startswith(prefix)]
        if len(lines) != 1:
            raise OpError(f"{what} output unproven (exit {rc}): "
                          f"{err.strip()[-200:]}")
        try:
            payload = json.loads(lines[0])
        except ValueError as exc:
            raise OpError(f"{what} output unreadable") from exc
        if rc != 0 or not isinstance(payload, dict):
            reason = payload.get("reason") if isinstance(payload, dict) else None
            raise OpError(f"{what} refused (exit {rc}): {reason}")
        return payload

    # observation only
    def http_get(self, url, timeout):
        return self._http_get(url, timeout)

    def diagnostics(self, timeout):
        rc, out, _ = self._command(["docker", "ps", "-a", "--format",
                                "{{.Names}}\t{{.Image}}\t{{.Status}}"],
                               timeout, self.environ)
        return out

    def housekeeping(self, keep_revisions, previous_revision, timeout_for):
        """Warnings only, each command bounded; stops when the budget is gone.
        Old axisai-web tags go; the current and previous revisions stay. Never
        `docker image prune -a`: only dangling layers and the bounded
        BuildKit cache are pruned."""
        notes = []
        commands = []
        try:
            rc, out, _ = self._command(["docker", "image", "ls", "--format",
                                    "{{.Repository}}:{{.Tag}}"], timeout_for(),
                                   self.environ)
        except OpError as exc:
            rc, out = 1, ""
            notes.append(f"image listing did not complete: {exc}")
        if rc == 0:
            for reference in out.split():
                repo, _, tag = reference.partition(":")
                if ((repo == IMAGE_REPO and tag not in keep_revisions)
                        or (repo == WORKER_ROLLBACK_REPO and tag != previous_revision)):
                    commands.append(["docker", "image", "rm", reference])
        commands += [["docker", "image", "prune", "-f"],
                     ["docker", "builder", "prune", "--force", "--keep-storage",
                      str(BUILD_CACHE_KEEP_BYTES)]]
        for argv in commands:
            try:
                rc, _, _ = self._command(argv, timeout_for(), self.environ)
            except OpError as exc:
                notes.append(f"{' '.join(argv[:4])} did not complete: {exc}")
                continue
            if rc != 0:
                notes.append(f"{' '.join(argv[:4])} exited {rc}")
        return notes


# â”€â”€ The transaction â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

class Budget:
    """Monotonic phase cutoffs derived from the canonical contract."""

    def __init__(self, clock, forward_cutoff):
        self.clock = clock
        self.forward_cutoff = forward_cutoff
        self.phase_cutoff = forward_cutoff

    def deadline(self, step_seconds):
        return min(self.clock() + step_seconds, self.phase_cutoff)

    def enter(self, phase_seconds, phase_cap):
        """Start a tail phase: at most `phase_seconds` from now and never past
        forward cutoff + `phase_cap` (the contract's own algebra)."""
        self.phase_cutoff = min(self.clock() + phase_seconds,
                                self.forward_cutoff + phase_cap)


class Transaction:
    def __init__(self, ops, *, deploy_sha, previous_commit, public_health_url,
                 clock=time.monotonic, sleep=time.sleep, log=None, budget=None,
                 drain_max_seconds=contract.OLD_BACKEND_DRAIN_MAX_SECONDS,
                 drain_poll_seconds=contract.OLD_BACKEND_DRAIN_POLL_SECONDS,
                 mode="normal", repair_authorization="", repair_snapshot=""):
        if mode not in MODES:
            raise ValueError(f"unknown transaction mode {mode!r}")
        self.ops = ops
        self.mode = mode
        self.forward_recovery = mode != "normal"
        self.repair_authorization = repair_authorization
        self.repair_snapshot = repair_snapshot
        self.repair_record = None
        self.repair_binding = None
        self.deploy_sha = deploy_sha
        self.previous_commit = previous_commit
        self.public_health_url = public_health_url
        self.checkout_baseline = previous_commit
        self.same_head = None
        parts = urlsplit(public_health_url)
        self.ingress_url = urlunsplit((parts.scheme, parts.netloc,
                                       MOBILE_INGRESS_PATH, "", ""))
        self.clock = clock
        self.sleep = sleep
        self.log = log or (lambda message: print(f"r6-deploy: {message}",
                                                 file=sys.stderr, flush=True))
        self.budget = budget or Budget(clock, clock() + contract.HOST_PHASE_SECONDS[
            "release_forward"])
        self.drain_max_seconds = drain_max_seconds
        self.drain_poll_seconds = drain_poll_seconds
        # recorded state
        self.previous_route = None
        self.previous_backend = None
        self.target_slot = None
        self.previous_revision = None
        self.legacy_web = None
        self.previous_worker = None
        self.redis_baseline = None
        self.candidate_image_id = None
        self.recovery_web = None
        self.recovery_worker = None
        self.worker_rollback_tag = None
        self.previous_web_image_id = None
        self.candidate_capabilities = frozenset()
        self.previous_capabilities = frozenset()
        self.delta = {}
        # Normal baseline proves the previous web + worker or refuses. Forward
        # recovery records whether it could; only a proven one is ever restored.
        self.previous_proven = not self.forward_recovery
        self.already_switched = False
        self.baseline_worker_revision = None
        self.image_build_attempted = False
        # mutation ledger (what rollback must undo)
        self.release_prepared = False
        self.release_prepare_cleanup_unproven = False
        self.candidate_started = False
        self.route_switch_attempted = False
        self.worker_attempted = False
        self.checkout_attempted = False
        self.events = []
        self.adult_transition = False
        # True only after the previous release's loaded eligibility was proven.
        self.previous_eligibility_proven = False
        self.registration_closure_attempted = False
        self.registration_closed = False
        self.admission_open_attempted = False
        self.ingress_before = None

    # helpers
    def _event(self, name, **detail):
        self.events.append((name, detail))
        extra = " ".join(f"{k}={v}" for k, v in detail.items())
        self.log(f"{name} {extra}".rstrip())

    def _time_left(self, deadline):
        left = deadline - self.clock()
        if left <= 0:
            raise DeadlineExhausted("phase deadline exhausted")
        return left

    def _call(self, deadline, what, func, *args):
        try:
            return func(*args, self._time_left(deadline))
        except OpError as exc:
            raise StepFailed(f"{what}: {exc}") from exc

    def _step_deadline(self, step):
        return self.budget.deadline(contract.RELEASE_FORWARD_STEP_SECONDS[step])

    # â”€â”€ forward â”€â”€
    def run(self):
        try:
            self._load_same_head_receipt()
            self._call(self._step_deadline("baseline"), "workspace",
                       self.ops.prepare_workspace)
            self._baseline()
            self._migration_gate()
            if not self.forward_recovery:
                self._previous_eligibility_gate()
            self._build_and_prove_image()
            admission = self._step_deadline("capability_admission")
            if self.forward_recovery:
                if self.same_head is not None or self.mode == "repair-stage":
                    heads = self._same_head_schema_gate(admission)
                else:
                    self._recovery_schema_gate(admission)
            self._admit_capability(admission)
            if self.mode in repair.MODES:
                if self._repair_admission(admission, heads):
                    return EXIT_OK
            if self.adult_transition:
                if (not self.forward_recovery and not self.delta
                        and self.previous_route in ("blue", "green")
                        and self.previous_commit != self.deploy_sha):
                    self._same_head_schema_gate(admission)
                    self.same_head = SameHeadReceipt(self.previous_commit, self.deploy_sha,
                                                     self.previous_route, self.candidate_image_id)
                self._close_old_registration()
            if self.same_head is None or not self.same_head.prepared:
                self._release_prepare()
                if self.same_head is not None:
                    self._save_same_head_receipt(replace(self.same_head, prepared=True),
                                                 self._step_deadline("adult_admission"))
            else:
                self._event("release-prepare-retained", image=self.same_head.image)
            self._start_candidate()
            self._admit_before_switch()
            self._pre_switch()
            self._switch()
            self._post_switch()
            self._update_worker()
            if self.adult_transition:
                self._adult_reopen_ready()
            self._checkout()
            if self.adult_transition:
                self.admission_open_attempted = True
                self.coach_digest = self._call(self._step_deadline("adult_admission"), "registration open",
                                               self.ops.registration_latch, self.target_slot,
                                               self.deploy_sha, "open")
                self._event("adult-registration-open", revision=self.deploy_sha)
        except Exception as failure:  # noqa: BLE001 - any surprise rolls back
            self._event("release-failed", reason=f"{type(failure).__name__}: {failure}")
            try:
                return self._rollback()
            except Exception as surprise:  # noqa: BLE001
                self._event("rollback-incomplete",
                            manual=f"rollback crashed: {type(surprise).__name__}: "
                                   f"{surprise}")
                return EXIT_ROLLBACK_INCOMPLETE
        if self.same_head is not None:
            try:
                self._save_same_head_receipt(replace(self.same_head, committed=True),
                                             self._step_deadline("adult_admission"))
            except Exception as failure:  # the open boot was verified; preserve it on I/O ambiguity
                self._event("commit-receipt-unproven", reason=str(failure),
                            admission="verified-open", recovery="inspect-durable-receipt")
                return EXIT_ROLLBACK_INCOMPLETE
        self._event("release-committed", revision=self.deploy_sha,
                    route=self.target_slot)
        if self.forward_recovery and self.same_head is not None:
            self._event("same-head-runtime-proven", revision=self.deploy_sha,
                        image=self.candidate_image_id, web=self.recovery_web.id,
                        web_started=self.recovery_web.started_at,
                        worker=self.recovery_worker.id, worker_started=self.recovery_worker.started_at)
        try:
            return self._retire()
        except Exception as surprise:  # noqa: BLE001 - committed; never roll back
            self._event("retirement-incomplete", backend=self.previous_route,
                        reason=f"{type(surprise).__name__}: {surprise}")
            return EXIT_COMMITTED_RESIDUE

    def _load_same_head_receipt(self):
        deadline = self._step_deadline("baseline")
        self.previous_proven = False
        record = self._call(deadline, "same-head receipt", self.ops.read_same_head_receipt)
        if self.mode in repair.MODES:
            self._load_repair_receipt(record, deadline)
            return
        if self.repair_authorization or self.repair_snapshot:
            raise StepFailed("repair authorization is invalid outside a repair mode")
        if isinstance(record, repair.RepairReceipt):
            if not record.committed:
                raise StepFailed("pending repair handoff requires separately authorized exact repair")
            self._call(deadline, "archive finalized repair", self.ops.archive_repair_receipt, record)
            record = self._repair_candidate(record)
        if record is not None and not record.committed:
            admissible_checkouts = (record.previous, record.candidate) if record.prepared else (
                record.previous,)
            if (not self.forward_recovery or self.deploy_sha != record.candidate
                    or self.checkout_baseline not in admissible_checkouts):
                raise StepFailed("interrupted same-head cutover requires recovery of its exact candidate")
            self._call(deadline, "previous recovery revision", self.ops.use_recovery_previous,
                       record.previous)
            self.previous_commit = record.previous
            self.same_head = record
        elif record is not None and record.candidate == self.deploy_sha:
            raise StepFailed("same-head release already committed; fix forward with a successor")
        elif self.forward_recovery and self.checkout_baseline == self.deploy_sha:
            raise StepFailed("forward recovery needs an uncommitted candidate or an exact pending receipt")
        else:
            self.previous_proven = not self.forward_recovery

    def _save_same_head_receipt(self, record, deadline):
        durable = (replace(self.repair_record, committed=record.committed)
                   if self.repair_record is not None else record)
        self._call(deadline, "same-head receipt", self.ops.write_same_head_receipt, durable)
        self.same_head = record
        if self.repair_record is not None:
            self.repair_record = durable

    @staticmethod
    def _repair_candidate(record):
        original = SameHeadReceipt.parse(record.original)
        return SameHeadReceipt(original.previous, record.stage.revision, original.old_slot,
                               record.image, prepared=True, committed=record.committed)

    def _load_repair_receipt(self, record, deadline):
        mode, binding = repair.parse_authorization(self.repair_authorization)
        if (mode != self.mode or binding.revision != self.deploy_sha
                or not repair.snapshot_for(self.repair_snapshot, self.deploy_sha)):
            raise StepFailed("repair invocation is not exact or snapshotted")
        self.repair_binding = binding
        if self.mode == "repair-stage":
            if (not isinstance(record, SameHeadReceipt) or not record.prepared or record.committed
                    or record.candidate != binding.failed or record.previous == self.deploy_sha
                    or repair.fingerprint(asdict(record)) != binding.original_receipt):
                raise StepFailed("repair staging requires the exact pending prepared incident")
            if self.checkout_baseline not in (record.previous, record.candidate):
                raise StepFailed("repair staging checkout is outside the incident")
            self.repair_original = record
            stage = binding
        else:
            if not isinstance(record, repair.RepairReceipt):
                raise StepFailed("repair apply requires a durable staged image")
            record.claim(binding, self.repair_snapshot)
            stage = record.stage
            self.repair_original = SameHeadReceipt.parse(record.original)
            if self.checkout_baseline not in (self.repair_original.previous, stage.failed, stage.revision):
                raise StepFailed("repair apply checkout is outside the incident")
            if not record.last_apply and self.checkout_baseline == stage.revision:
                raise StepFailed("unstaged repair checkout is unreachable before first apply")
            self.repair_record = record
            self.same_head = self._repair_candidate(record)
        previous = self.repair_original.previous
        self._call(deadline, "repair source", self.ops.repair_source_identity, stage, previous)
        self._call(deadline, "repair previous revision", self.ops.use_recovery_previous, previous)
        self.previous_commit = previous

    def _repair_requires_empty_route(self):
        return self.mode == "repair-stage" or (self.repair_record is not None
                                                and not self.repair_record.last_apply)

    def _repair_empty_route(self, deadline):
        old = self.repair_original.old_slot
        route = self._call(deadline, "repair dark route", self.ops.route_status)
        if route != Route(old, ROUTE_BACKENDS[old]):
            raise StepFailed("repair requires canonical route to the empty old slot")
        if (self._call(deadline, "legacy web", self.ops.main_web)
                or self._call(deadline, "repair worker absence", self.ops.worker)):
            raise StepFailed("repair requires quarantine of all former writers")
        for slot in (old, CANDIDATE_SLOT[old]):
            if (self._call(deadline, "repair slot absence", self.ops.slot_inspect, slot)
                    or self._call(deadline, "repair request absence", self.ops.established_connections,
                                  ROUTE_BACKENDS[slot])):
                raise StepFailed("repair requires both slots and request sockets to be empty")
        self._call(deadline, "empty application listeners", self.ops.ingress_snapshot, old, "empty")

    def _repair_admission(self, deadline, heads):
        stage = self.repair_binding if self.mode == "repair-stage" else self.repair_record.stage
        if self._call(deadline, "failed migrator absence", self.ops.container,
                      release_prepare_container_name(stage.failed)) is not None:
            raise StepFailed("failed candidate preparation container still exists")
        floor = self._read_floor(deadline)
        if (CAPABILITY not in self.candidate_capabilities or floor is None
                or floor["fence"] != "verified"):
            raise StepFailed("repair cannot reuse unverified preparation or completion fence")
        if self._repair_requires_empty_route():
            self._repair_empty_route(deadline)
        if self.mode == "repair-stage":
            if self.candidate_image_id == self.repair_original.image:
                raise StepFailed("repair must have a distinct immutable image")
            # Receipt still points to the failed immutable ID even after the
            # regular release tags are pruned by a future normal release.
            failed = self.repair_original
            evidence_tag = f"axisai-incident-evidence:{failed.candidate}-{failed.image[-64:]}"
            self._call(deadline, "pin failed incident image", self.ops.tag_image, failed.image, evidence_tag)
            if (self._call(deadline, "failed image pin", self.ops.image_id, evidence_tag) != failed.image
                    or self._call(deadline, "failed image revision", self.ops.image_baked_revision,
                                  evidence_tag) != failed.candidate):
                raise StepFailed("failed incident image could not be preserved")
            record = repair.RepairReceipt(asdict(self.repair_original), self.repair_authorization,
                                          self.repair_snapshot, self.candidate_image_id, tuple(sorted(heads)))
            self._call(deadline, "stage durable repair", self.ops.write_same_head_receipt, record)
            self._event("repair-staged", revision=self.deploy_sha, tree=stage.tree,
                        image=record.image, receipt=record.staged_identity, snapshot=self.repair_snapshot)
            return True
        record = self.repair_record
        if tuple(sorted(heads)) != record.heads:
            raise StepFailed("live schema heads differ from the durable repair stage")
        # Starting on the empty old route must never expose a repair to an
        # nginx generation that still forwards to the quarantined slot.
        retained = self._slot_container(self.target_slot, self._step_deadline("baseline"))
        allowed_slot = self.target_slot if retained else "empty"
        if self.already_switched:
            if retained is None:
                raise StepFailed("repair cannot recreate a missing routed candidate")
            self._call(self._step_deadline("baseline"), "routed repair ingress",
                       self.ops.ingress_snapshot, self.target_slot, allowed_slot)
        else:
            old = self.repair_original.old_slot
            generation_deadline = self._step_deadline("generation_retirement")
            before = self._call(generation_deadline, "pre-repair ingress",
                                self.ops.ingress_snapshot, old, allowed_slot)
            # A retained candidate on a previously claimed apply may already
            # listen on its loopback port. Never open its latch here.
            self._call(generation_deadline, "repair route generation reload",
                       self.ops.reload_repair_generation, old, allowed_slot)
            self._retire_generation(before, old, allowed_slot, generation_deadline)
            if self._repair_requires_empty_route():
                self._repair_empty_route(generation_deadline)
            elif self._call(generation_deadline, "repair route read-back", self.ops.route_status) != Route(
                    old, ROUTE_BACKENDS[old]):
                raise StepFailed("repair dark route changed during generation retirement")
        attempt = record.claim(self.repair_binding, self.repair_snapshot)
        record = replace(record, last_apply=attempt, last_snapshot=self.repair_snapshot)
        self._call(self._step_deadline("adult_admission"), "claim durable repair apply",
                   self.ops.write_same_head_receipt, record)
        self.repair_record = record
        self._event("repair-handoff", revision=self.deploy_sha, tree=stage.tree, failed=stage.failed,
                    failed_image=self.repair_original.image, image=record.image,
                    receipt=record.staged_identity, stage_attempt=stage.attempt,
                    run=stage.run, attempt=attempt, snapshot=self.repair_snapshot)
        return False

    def _baseline(self):
        deadline = self._step_deadline("baseline")
        route = self._call(deadline, "route status", self.ops.route_status)
        if route.state not in ROUTE_STATES or route.backend != ROUTE_BACKENDS[route.state]:
            raise StepFailed(f"active route is not a proven state: {route}")
        self.previous_route, self.previous_backend = route.state, route.backend
        self.target_slot = CANDIDATE_SLOT[route.state]
        if not self.forward_recovery:
            self._event("route-baseline", previous=route.state,
                        candidate=self.target_slot)

        mismatches = self._call(deadline, "control-plane parity",
                                self.ops.control_plane_mismatches)
        if mismatches:
            raise StepFailed("control-plane parity failed; the privileged route "
                             "authority needs a separately reviewed rollout: "
                             + "; ".join(mismatches))

        head = self._call(deadline, "checkout head", self.ops.checkout_head)
        if head != self.checkout_baseline:
            raise StepFailed("checkout HEAD moved since the host preflight")

        if self.forward_recovery:
            if self._repair_requires_empty_route():
                self._repair_empty_route(deadline)
            self._recovery_baseline(route, deadline)
            if self.mode == "repair-apply" and (
                    self.baseline_worker_revision not in (None, self.deploy_sha)
                    or self._slot_container(self.repair_original.old_slot, deadline) is not None):
                raise StepFailed("repair never admits a surviving previous writer")
            return

        legacy = self._call(deadline, "legacy web", self.ops.main_web)
        if route.state == "legacy":
            running = [c for c in legacy if c.status == "running"]
            if len(running) != 1 or len(legacy) != 1:
                raise StepFailed("route is legacy but the main-project web is not "
                                 "exactly one running container")
            web = running[0]
            revision = self._call(deadline, "legacy BUILD_REVISION",
                                  self.ops.container_build_revision, web.id)
            deep = self._call(deadline, "legacy deep health",
                              lambda t: self.ops.container_deep_health_revision(
                                  web.id, t, require_eligibility=False))
            if deep != revision:
                raise StepFailed("legacy deep-health revision differs from its "
                                 "baked BUILD_REVISION")
            self.legacy_web = web
            self.previous_web_image_id = web.image_id
        else:
            if legacy:
                raise StepFailed(f"route is {route.state} but a main-project web "
                                 "container still exists")
            slot = self._call(deadline, "active slot", self.ops.slot_inspect,
                              route.state)
            if len(slot) != 1 or not slot[0].get("app_revision"):
                raise StepFailed(f"active slot {route.state} is not one container")
            revision = slot[0]["app_revision"]
            if not _SHA.fullmatch(revision or ""):
                raise StepFailed("active slot revision is not 40-hex")
            proof = self._call(deadline, "active slot verify",
                               lambda t: self.ops.slot_verify(
                                   route.state, revision, t, require_eligibility=False))
            identity = (proof.get("container") or {}).get("id") if isinstance(
                proof, dict) else None
            serving = (self._call(deadline, "active slot image", self.ops.container,
                                  identity) if isinstance(identity, str) and identity
                       else None)
            # Unknown identity is not an error here; it only means the previous
            # web cannot be PROVEN capable, so it is never restored below a floor.
            self.previous_web_image_id = serving.image_id if serving else None
        if not _SHA.fullmatch(revision or ""):
            raise StepFailed("serving revision is not a 40-hex BUILD_REVISION")
        if revision != self.previous_commit:
            raise StepFailed("serving revision differs from the checkout HEAD")
        self.previous_revision = revision
        # Loaded eligibility of the previous release is decided after the migration
        # gate (_previous_eligibility_gate), still before any mutation.
        self._event("serving-revision", revision=revision, eligibility="deferred")

        workers = self._call(deadline, "worker baseline", self.ops.worker)
        if (len(workers) != 1 or workers[0].status != "running"
                or workers[0].health != "healthy"):
            raise StepFailed("worker is not exactly one healthy running container")
        worker = workers[0]
        if not _IMAGE_ID.fullmatch(worker.image_id):
            raise StepFailed("worker has no immutable image ID")
        worker_revision = self._call(deadline, "worker BUILD_REVISION",
                                     self.ops.container_build_revision, worker.id)
        if worker_revision != revision or worker.app_revision != revision:
            raise StepFailed("worker revision differs from the serving revision")
        self.previous_worker = worker
        self._event("worker-baseline", container=worker.id[:12],
                    image=worker.image_id, started=worker.started_at)
        self._redis_baseline(deadline)

    def _redis_baseline(self, deadline):
        redis = self._call(deadline, "redis baseline", self.ops.redis)
        if len(redis) != 1 or redis[0].status != "running":
            raise StepFailed("redis is not exactly one running container")
        self.redis_baseline = redis[0]

    # ── forward recovery (R6-R1-28) ──
    def _slot_container(self, slot, deadline):
        """The one container in ``slot`` (inspect view), None when empty; its
        APP_REVISION must be 40-hex."""
        found = self._call(deadline, f"slot {slot} inspect", self.ops.slot_inspect, slot)
        if len(found) > 1:
            raise StepFailed(f"slot {slot} holds {len(found)} containers")
        if not found:
            return None
        if not _SHA.fullmatch(found[0].get("app_revision") or ""):
            raise StepFailed(f"slot {slot} container carries no 40-hex revision")
        return found[0]

    def _slot_revision(self, slot, deadline):
        found = self._slot_container(slot, deadline)
        return found["app_revision"] if found else None

    def _recovery_baseline(self, route, deadline):
        """The normal identity proofs, except that a previous web/worker which
        cannot be proven is recorded instead of required. Every slot, worker
        and route must still name exactly the previous or the candidate
        revision; anything else is refused."""
        if route.state == "legacy":
            raise StepFailed("forward recovery needs a slot route; a legacy route "
                             "is not a supported recovery source")
        if self._call(deadline, "legacy web", self.ops.main_web):
            raise StepFailed(f"route is {route.state} but a main-project web "
                             "container still exists")
        routed_container = self._slot_container(route.state, deadline)
        routed = routed_container["app_revision"] if routed_container else None
        if self.same_head is not None:
            self.previous_route = self.same_head.old_slot
            self.previous_backend = ROUTE_BACKENDS[self.previous_route]
            self.target_slot = CANDIDATE_SLOT[self.previous_route]
            self.already_switched = route.state == self.target_slot
            if self.already_switched and not self.same_head.prepared:
                raise StepFailed("same-head route switched without a prepared receipt")
            if self._slot_revision(self.previous_route, deadline) not in (None, self.previous_commit):
                raise StepFailed("same-head previous slot holds a foreign revision")
            candidate = self._slot_container(self.target_slot, deadline)
            if candidate is not None:
                current = self._call(deadline, "recovery candidate image", self.ops.container,
                                     candidate["id"])
                if (current is None or current.app_revision != self.deploy_sha
                        or current.image_id != self.same_head.image or not self.same_head.prepared):
                    raise StepFailed("same-head candidate slot does not match the prepared receipt")
        elif routed == self.deploy_sha:
            # An earlier attempt switched before it stopped: the candidate slot
            # already receives traffic and the other slot is the old backend.
            self.already_switched = True
            self.target_slot = route.state
            self.previous_route = CANDIDATE_SLOT[route.state]
            self.previous_backend = ROUTE_BACKENDS[self.previous_route]
            if self._slot_revision(self.previous_route, deadline) not in (
                    None, self.previous_commit):
                raise StepFailed(f"previous slot {self.previous_route} holds a "
                                 "foreign revision")
        elif routed in (None, self.previous_commit):
            if self._slot_revision(self.target_slot, deadline) not in (
                    None, self.deploy_sha):
                raise StepFailed(f"candidate slot {self.target_slot} holds a "
                                 "foreign revision")
        else:
            raise StepFailed(f"routed slot {route.state} holds a foreign revision")
        self._event("route-baseline", previous=self.previous_route,
                    candidate=self.target_slot)
        self.previous_revision = self.previous_commit

        web_proven = False
        if routed == self.previous_commit and (
                routed_container.get("status") != "running"
                or routed_container.get("health") != "healthy"):
            self._event("previous-web-unproven", slot=route.state,
                        reason=f"{routed_container.get('status')}/"
                               f"{routed_container.get('health')}")
        elif routed == self.previous_commit:
            probe = min(deadline, self.clock() + RECOVERY_PREVIOUS_WEB_PROBE_SECONDS)
            try:
                proof = self.ops.slot_verify(route.state, self.previous_commit,
                                             self._time_left(probe))
                if not isinstance(proof, dict):
                    raise OpError("slot verify returned no proof object")
                identity = (proof.get("container") or {}).get("id")
                serving = (self.ops.container(identity, self._time_left(probe))
                           if isinstance(identity, str) and identity else None)
                self.previous_web_image_id = serving.image_id if serving else None
                web_proven = True
                # Proven with the default strict eligibility: rollback keeps that level.
                self.previous_eligibility_proven = True
            except (OpError, StepFailed) as exc:
                self._event("previous-web-unproven", slot=route.state,
                            reason=str(exc)[:200])

        workers = self._call(deadline, "worker baseline", self.ops.worker)
        if len(workers) > 1:
            raise StepFailed(f"{len(workers)} worker containers, expected at most 1")
        worker_proven = False
        if workers:
            worker = workers[0]
            if worker.app_revision not in (self.previous_commit, self.deploy_sha):
                raise StepFailed("worker carries a foreign revision")
            if (self.same_head is not None and worker.app_revision == self.deploy_sha
                    and (worker.image_id != self.same_head.image or not self.same_head.prepared)):
                raise StepFailed("same-head candidate worker does not match the prepared receipt")
            self.baseline_worker_revision = worker.app_revision
            if (worker.app_revision == self.previous_commit
                    and worker.status == "running" and worker.health == "healthy"
                    and _IMAGE_ID.fullmatch(worker.image_id or "")):
                try:
                    worker_proven = self.ops.container_build_revision(
                        worker.id, self._time_left(deadline)) == self.previous_commit
                except (OpError, StepFailed) as exc:
                    self.log(f"previous worker revision unproven: {exc}")
            if worker_proven:
                self.previous_worker = worker
        # The previous WEB decides whether there is anything to route back to.
        # An unproven worker is never restored (it is reported instead).
        self.previous_proven = web_proven and self.same_head is None
        self._event("recovery-baseline", route=route.state, candidate=self.target_slot,
                    switched="yes" if self.already_switched else "no",
                    previous_web="proven" if web_proven else "unproven",
                    previous_worker="proven" if worker_proven else "unproven")
        self._redis_baseline(deadline)

    def _recovery_schema_gate(self, deadline):
        """Before release-prepare, the live database must PROVE the post-
        migration state: every current head is in the candidate's reviewed
        graph (so release-prepare can only move forward) and at least one is
        outside the previous revision's graph (so the previous writer can no
        longer boot). Otherwise forward recovery has no authority here. It
        spends the capability-admission step budget (shared, not added), so
        the contract's forward timing algebra is unchanged."""
        try:
            payload = self.ops.schema_heads(
                self.candidate_image_id, self.deploy_sha,
                min(CAPABILITY_PROBE_SECONDS, self._time_left(deadline)))
        except OpError as exc:
            raise StepFailed(f"schema heads: {exc}") from exc
        current = parse_schema_heads(payload)
        if current is None:
            raise StepFailed("forward recovery refused: schema heads unknown or malformed")
        candidate = self._call(deadline, "candidate migration revisions",
                               self.ops.source_migration_revisions, "candidate")
        previous = self._call(deadline, "previous migration revisions",
                              self.ops.source_migration_revisions, "previous")
        unknown = sorted(current - candidate)
        if unknown:
            raise StepFailed("forward recovery refused: the database carries "
                             f"revisions the candidate does not: {unknown}")
        advanced = sorted(current - previous)
        if not advanced:
            raise StepFailed("forward recovery refused: the schema "
                             f"{sorted(current)} has not moved past the previous "
                             "revision, so its writer can still boot; this is not "
                             "a post-migration recovery")
        self._event("recovery-schema-evidence", current=",".join(sorted(current)),
                    advanced=",".join(advanced))

    def _same_head_schema_gate(self, deadline):
        if not self.adult_transition or self.delta:
            raise StepFailed("same-head recovery requires an unchanged adult migration graph")
        migrator = self._call(deadline, "release-prepare absence", self.ops.container,
                              release_prepare_container_name(self.deploy_sha))
        if migrator is not None:
            raise StepFailed("release-prepare container still exists; its cleanup is unproven")
        payload = self._call(deadline, "exact schema heads", lambda timeout:
                             self.ops.schema_heads(self.candidate_image_id, self.deploy_sha,
                                                   min(CAPABILITY_PROBE_SECONDS, timeout),
                                                   require_at_head=True))
        heads = parse_schema_heads(payload)
        if heads is None:
            raise StepFailed("same-head recovery requires the exact adult database head")
        self._event("same-head-schema-evidence", current=",".join(sorted(heads)))
        return heads

    def _clear_stale_candidate(self, deadline):
        """Resume what an earlier attempt left in the candidate slot. A running
        healthy container of the exact built image is reused by start
        itself. Any other container of EXACTLY the candidate revision (stopped,
        unhealthy, or from a different image build) is removed first, because
        the slot runtime never overwrites one, but only while the route does
        not serve it: a running backend that receives traffic is never removed."""
        found = self._call(deadline, "candidate slot", self.ops.slot_inspect,
                           self.target_slot)
        if len(found) != 1 or found[0].get("app_revision") != self.deploy_sha:
            return
        running = found[0].get("status") == "running"
        reason = "not running"
        # Left by an EARLIER attempt, so it had its whole boot window: only a
        # healthy container is reusable; "starting" by now is stuck.
        if running and found[0].get("health") == "healthy":
            current = self._call(deadline, "stale candidate image", self.ops.container,
                                 found[0].get("id") or "")
            if (current is not None and current.image_id == self.candidate_image_id
                    and current.app_revision == self.deploy_sha):
                return
            reason = "different image build"
        elif running:
            reason = f"health {found[0].get('health')}"
        if running and self.already_switched:
            raise StepFailed(f"routed candidate slot {self.target_slot} is running but "
                             f"unusable ({reason}); a serving backend is never removed")
        outcome = self._call(deadline, "stale candidate removal", self.ops.slot_remove,
                             self.target_slot, self.deploy_sha)
        if outcome == "foreign":
            raise StepFailed(f"candidate slot {self.target_slot} changed revision")
        self._event("stale-candidate-removed", slot=self.target_slot, outcome=outcome,
                    reason=reason)

    def _migration_gate(self):
        delta, problems = self._call(self._step_deadline("migration_gate"),
                                     "migration gate", self.ops.migration_delta)
        self.delta = delta
        self._event("migration-delta", **{rev: cls for rev, cls in delta.items()})
        revisions = self._call(self._step_deadline("migration_gate"),
                               "candidate migration graph",
                               self.ops.source_migration_revisions, "candidate")
        self.adult_transition = ADULT_MIGRATION in revisions
        if problems:
            raise StepFailed("migration overlap gate refused before any database "
                             "mutation: " + "; ".join(problems))

    def _previous_eligibility_gate(self):
        """Prove the previous release's loaded eligibility, or record why it is
        not required. Runs after the migration gate and before any mutation.

        Only the FIRST adult transition is exempt: the previous release's source
        predates ADULT_MIGRATION, so it cannot carry the adult rules, and this
        transaction removes its web and worker (closing its registration) before
        migration and never restores them. Requiring its loaded eligibility would
        mean enabling legacy (pre-18+) rules on it first. Every other transition,
        including every later adult-graph release, still requires it.
        """
        deadline = self._step_deadline("baseline")
        if ADULT_MIGRATION in self.delta:
            if not self.adult_transition:
                raise StepFailed("adult migration pending outside an adult transition")
            self._event("previous-eligibility-not-required", revision=self.previous_revision,
                        reason="first-adult-transition-closes-old-registration")
            return
        if self.legacy_web is not None:
            deep = self._call(deadline, "previous eligibility", self.ops.container_deep_health_revision,
                              self.legacy_web.id)
            if deep != self.previous_revision:
                raise StepFailed("legacy deep-health revision differs from its baked BUILD_REVISION")
        else:
            self._call(deadline, "previous eligibility", self.ops.slot_verify,
                       self.previous_route, self.previous_revision)
        self.previous_eligibility_proven = True
        self._event("previous-eligibility", revision=self.previous_revision, eligibility="enforced")

    def _build_and_prove_image(self):
        tag = f"{IMAGE_REPO}:{self.deploy_sha}"
        if self.same_head is None:
            self.image_build_attempted = True
            self._call(self._step_deadline("image_build"), "image build",
                       self.ops.build_image, self.deploy_sha)
        else:
            self._call(self._step_deadline("image_build"), "restore exact candidate tag",
                       self.ops.tag_image, self.same_head.image, tag)
        deadline = self._step_deadline("image_proof")
        self.candidate_image_id = self._call(deadline, "image inspect",
                                             self.ops.image_id, tag)
        if self.same_head is not None and self.candidate_image_id != self.same_head.image:
            raise StepFailed("candidate tag differs from the recorded immutable image")
        baked = self._call(deadline, "baked revision", self.ops.image_baked_revision, tag)
        if baked != self.deploy_sha:
            raise StepFailed("candidate image bakes a different BUILD_REVISION")
        # Exact rollback material for the worker, pinned by immutable ID
        # BEFORE anything destructive happens to it (none to pin when forward
        # recovery could not prove a previous worker).
        if self.previous_worker is not None:
            self.worker_rollback_tag = f"{WORKER_ROLLBACK_REPO}:{self.previous_revision}"
            self._call(deadline, "worker rollback tag", self.ops.tag_image,
                       self.previous_worker.image_id, self.worker_rollback_tag)
            pinned = self._call(deadline, "worker rollback image", self.ops.image_id,
                                self.worker_rollback_tag)
            if pinned != self.previous_worker.image_id:
                raise StepFailed("worker rollback image is not the exact previous image")
        self._call(deadline, "context .env link", self.ops.link_context_env)
        self._event("image-proven", image=self.candidate_image_id)

    # ── completion capability (Layer B) ──
    def _trusted_capabilities(self, which, image_id, deadline):
        """Capabilities of the EXACT image, trusted only as far as the reviewed
        source tree of the revision that image is proven to bake.

        The baked manifest is a declaration. It counts only when it is byte-equal
        to the manifest in that revision's source tree (the approved, CI-gated
        commit) and that tree carries the implementing migration. Returns
        ``(capabilities, problem)``; any problem means NO capability."""
        if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
            return frozenset(), "no immutable image ID"
        baked = self._call(deadline, f"{which} image capability manifest",
                           self.ops.image_capability_manifest, image_id)
        source = self._call(deadline, f"{which} source capability manifest",
                            self.ops.source_capability_manifest, which)
        if baked is None and source is None:
            return frozenset(), None
        if baked != source:
            return frozenset(), "image manifest differs from its revision's source"
        tokens = parse_capability_manifest(source)
        if tokens is None:
            return frozenset(), "malformed capability manifest"
        revisions = self._call(deadline, f"{which} migration revisions",
                               self.ops.source_migration_revisions, which)
        missing = sorted(t for t in tokens if CAPABILITY_IMPLEMENTATION[t] not in revisions)
        if missing:
            return frozenset(), f"declared without its implementation: {missing}"
        return tokens, None

    def _read_floor(self, deadline):
        """The validated floor status, or None (unknown, which is never 'absent')."""
        try:
            payload = self.ops.completion_floor(
                self.candidate_image_id, self.deploy_sha, "status",
                min(CAPABILITY_PROBE_SECONDS, self._time_left(deadline)))
        except (OpError, StepFailed) as exc:
            self.log(f"completion floor status unproven: {exc}")
            return None
        status = parse_floor_status(payload)
        if status is None:
            self.log("completion floor status malformed")
        return status

    @staticmethod
    def _floor_requires_capability(floor):
        """Only a PROVEN absent floor with no claim and no tampered fence lets a
        writer without the capability serve. Unknown counts as raised."""
        return (floor is None or floor["floor"] != "absent"
                or floor["claims_present"] or floor["fence"] == "invalid")

    @staticmethod
    def _floor_label(floor):
        if floor is None:
            return "unknown"
        return (f"{floor['floor']}/fence-{floor['fence']}/"
                f"claims-{'yes' if floor['claims_present'] else 'no'}")

    def _admit_capability(self, deadline):
        """Before ANY database mutation: qualify candidate and previous images,
        read the floor, refuse a candidate that the floor would fence."""
        capabilities, problem = self._trusted_capabilities(
            "candidate", self.candidate_image_id, deadline)
        if problem:
            raise StepFailed(f"candidate capability declaration refused: {problem}")
        self.candidate_capabilities = capabilities
        if self.previous_proven:
            web, web_problem = self._trusted_capabilities(
                "previous", self.previous_web_image_id, deadline)
            if self.previous_worker is None:
                # Forward recovery with a proven web but no provable worker:
                # nothing restorable carries the capability as a pair.
                worker, worker_problem = frozenset(), "previous worker unproven"
            elif self.previous_worker.image_id == self.previous_web_image_id:
                worker, worker_problem = web, web_problem
            else:
                worker, worker_problem = self._trusted_capabilities(
                    "previous", self.previous_worker.image_id, deadline)
            for role, found in (("web", web_problem), ("worker", worker_problem)):
                if found:
                    self._event("previous-capability-unproven", role=role, reason=found)
            # A rollback restores web AND worker together: both must carry it.
            self.previous_capabilities = web & worker
        else:
            # Forward recovery without a proven previous state never restores it.
            self.previous_capabilities = frozenset()
        floor = self._read_floor(deadline)
        self._event("capability-admission",
                    candidate=",".join(sorted(capabilities)) or "none",
                    previous=",".join(sorted(self.previous_capabilities)) or "none",
                    floor=self._floor_label(floor))
        if self._floor_requires_capability(floor) and CAPABILITY not in capabilities:
            raise StepFailed("candidate image is below the completion capability floor "
                             f"({self._floor_label(floor)}); refused before any database "
                             "mutation")

    def _admit_before_switch(self):
        """Re-read the floor after release-prepare and before traffic (ahead of
        the immediate re-verify/route re-read, so that pair stays adjacent to
        the switch). A capable candidate's own release-prepare installed the
        fence, so it must now verify exactly."""
        floor = self._read_floor(self._step_deadline("capability_admission"))
        if (self._floor_requires_capability(floor)
                and CAPABILITY not in self.candidate_capabilities):
            raise StepFailed("candidate image is below the completion capability floor "
                             f"before the switch ({self._floor_label(floor)})")
        if CAPABILITY in self.candidate_capabilities and (
                floor is None or floor["fence"] != "verified"):
            raise StepFailed("completion fence is not verified after release-prepare "
                             f"({self._floor_label(floor)})")

    def _rollback_target_admissible(self, deadline):
        floor = self._read_floor(deadline)
        if not self._floor_requires_capability(floor):
            return True
        if CAPABILITY in self.previous_capabilities:
            return True
        self._event("rollback-refused-below-floor", floor=self._floor_label(floor),
                    previous=self.previous_revision, keep=self.target_slot)
        return False

    def _activate_capability(self, deadline):
        """Success tail only, after the old backend is PROVEN retired: raise the
        floor (idempotent). Failure leaves K6 completions retryably refused and a
        safe re-run, never a lowered floor."""
        floor = self._read_floor(deadline)
        if floor is None or floor["fence"] != "verified":
            self._event("capability-activation-incomplete",
                        reason=f"fence not verified ({self._floor_label(floor)})")
            return EXIT_COMMITTED_RESIDUE
        if floor["floor"] == "raised":
            self._event("capability-floor-present", capability=CAPABILITY)
            return EXIT_OK
        try:
            outcome = self.ops.completion_floor(
                self.candidate_image_id, self.deploy_sha, "raise",
                min(CAPABILITY_PROBE_SECONDS, self._time_left(deadline)))
        except (OpError, StepFailed) as exc:
            self._event("capability-activation-incomplete", reason=str(exc))
            return EXIT_COMMITTED_RESIDUE
        if (not isinstance(outcome, dict)
                or outcome.get("result") not in ("raised", "already_raised")
                or not _SHA.fullmatch(str(outcome.get("raised_by_revision")))):
            self._event("capability-activation-incomplete", reason="unproven raise")
            return EXIT_COMMITTED_RESIDUE
        self._event("capability-activated", capability=CAPABILITY,
                    raised_by=outcome["raised_by_revision"])
        return EXIT_OK

    def _release_prepare(self):
        self.release_prepared = True
        try:
            self.ops.release_prepare(self.deploy_sha, self._time_left(
                self._step_deadline("release_prepare")))
        except PreparationCleanupUnproven:
            self.release_prepare_cleanup_unproven = True
            raise
        except OpError as exc:
            raise StepFailed(f"release-prepare: {exc}") from exc
        self._event("release-prepared")

    def _close_old_registration(self):
        deadline = self._step_deadline("adult_closure")
        # Fail before the interruption on unknown/direct/foreign ingress.
        active = self.target_slot if self.already_switched else self.previous_route
        self.ingress_before = self._call(deadline, "all-origin ingress",
            self.ops.ingress_snapshot, active, None)
        self._call(deadline, "web inventory", self.ops.adult_web_inventory,
                   self.previous_route, self.previous_revision,
                   self.target_slot, self.deploy_sha, False)
        candidate = self._call(deadline, "candidate inspection", self.ops.slot_inspect,
                               self.target_slot)
        if self.same_head is not None and not self.forward_recovery:
            if candidate:
                raise StepFailed("same-head cutover needs an empty candidate slot before closure")
            self._save_same_head_receipt(self.same_head, deadline)
        self.registration_closure_attempted = True
        # A recovery may already hold the candidate. Its boot latch closes
        # independently of readiness; it is never replaced by an old process.
        if candidate:
            self._call(deadline, "candidate registration close",
                       self.ops.registration_latch, self.target_slot,
                       self.deploy_sha, "close")
        if self.previous_route == "legacy":
            if self.legacy_web is not None:
                self._call(deadline, "old web close", self.ops.stop_and_remove,
                           self.legacy_web.id)
        else:
            outcome = self._call(deadline, "old web close", self.ops.slot_remove,
                                 self.previous_route, self.previous_revision or self.previous_commit)
            if outcome not in ("removed", "absent"):
                raise StepFailed("old web closure identity unproven")
        self._call(deadline, "old worker retirement", self.ops.close_old_worker,
                   self.previous_commit)
        self._call(deadline, "old web absence", self.ops.adult_web_inventory,
                   self.previous_route, self.previous_revision,
                   self.target_slot, self.deploy_sha, True)
        if self._call(deadline, "old request drain", self.ops.established_connections,
                      self.previous_backend) != 0:
            raise StepFailed("old request sockets remain after process closure")
        # Process removal completes/cuts already-admitted requests; neither
        # their effects nor a graceful timeout are described as undone.
        self.registration_closed = True
        self.previous_proven = False
        self._event("old-registration-closed", old=self.previous_commit,
                    inflight="terminated-with-old-processes", old_port="never-reused")

    def _retire_generation(self, before, slot, allowed_slot, deadline):
        old_workers = {tuple(x) for x in before["workers"]}
        stable_workers = None
        while True:
            current = self._call(deadline, "loaded generation",
                self.ops.ingress_snapshot, slot, allowed_slot)
            if current["master"] != before["master"]:
                raise StepFailed("nginx master changed during adult cutover")
            if current["configuration"] != before["configuration"]:
                raise StepFailed("nginx configuration changed beyond canonical route")
            workers = {tuple(x) for x in current["workers"]}
            if not old_workers.intersection(workers):
                if workers == stable_workers:
                    break
                stable_workers = workers
            else:
                stable_workers = None
            if self.clock() + 2 >= deadline:
                raise StepFailed("old nginx generation retirement unproven at 150s")
            self.sleep(2)

    def _adult_reopen_ready(self):
        self._retire_generation(self.ingress_before, self.target_slot, self.target_slot,
                                self._step_deadline("generation_retirement"))
        self._call(self._step_deadline("adult_admission"), "isolated adult web inventory",
                   self.ops.adult_web_inventory, self.previous_route,
                   self.previous_revision, self.target_slot, self.deploy_sha, True)
        self.recovery_web = self._verify_candidate(self._step_deadline("candidate_verify"))
        self._call(self._step_deadline("adult_admission"), "loaded adult runtime",
                   self.ops.adult_runtime_proof, self.target_slot, self.deploy_sha, self.recovery_worker)
        self._admit_before_switch()
        self._event("adult-reopen-ready", generation="retired", acl="accepted",
                    web_worker_pools="UTC", admission="still-closed")

    def _start_candidate(self):
        self.candidate_started = True
        deadline = self._step_deadline("candidate_start")
        if self.mode == "repair-apply" and self.already_switched:
            # The earlier apply switched only after verifying an unrouted
            # boot. A new boot cannot be started behind a live route.
            self._verify_candidate(self._step_deadline("candidate_verify"))
        else:
            if self.forward_recovery:
                self._clear_stale_candidate(deadline)
            self._call(deadline, "candidate start",
                       self.ops.slot_start, self.target_slot, self.deploy_sha)
            self._verify_candidate(self._step_deadline("candidate_verify"))
        self._event("candidate-verified", slot=self.target_slot, eligibility="enforced")

    def _verify_candidate(self, deadline):
        # The slot authority proves slot/revision/readiness. Bind its container
        # to the immutable image built from this candidate archive as well.
        proof = self._call(deadline, "candidate verify", self.ops.slot_verify,
                           self.target_slot, self.deploy_sha)
        identity = (proof.get("container") or {}).get("id")
        if not isinstance(identity, str) or not identity:
            raise StepFailed("candidate verification returned no container identity")
        current = self._call(deadline, "candidate immutable image",
                             self.ops.container, identity)
        if (current is None or current.status != "running"
                or current.image_id != self.candidate_image_id
                or current.app_revision != self.deploy_sha):
            raise StepFailed("candidate does not run the exact built image")
        if self.adult_transition and not self.admission_open_attempted:
            self._call(deadline, "closed adult candidate", self.ops.adult_candidate_closed,
                       self.target_slot, self.deploy_sha, current)
        return current

    def _pre_switch(self):
        deadline = self._step_deadline("pre_switch_verify")
        if self.adult_transition:
            active = self.target_slot if self.already_switched else self.previous_route
            current = self._call(deadline, "pre-switch ingress",
                                 self.ops.ingress_snapshot, active, self.target_slot)
            if (current["master"] != self.ingress_before["master"]
                    or current["configuration"] != self.ingress_before["configuration"]):
                raise StepFailed("ingress changed before switch")
            self.ingress_before["workers"] = list({tuple(x) for x in
                self.ingress_before["workers"] + current["workers"]})
        self._verify_candidate(deadline)
        route = self._call(deadline, "route re-read", self.ops.route_status)
        expected = self.target_slot if self.already_switched else self.previous_route
        if route.state != expected:
            raise StepFailed(f"route drifted to {route.state} before the switch")

    def _switch(self):
        if self.already_switched:
            if self.adult_transition:
                self._call(self._step_deadline("route_switch"), "recovery generation",
                           self.ops.reload_generation, self.target_slot)
            # The helper refuses a switch to the active slot; the post-switch
            # proof below still decides whether the candidate serves.
            self._event("route-already-candidate", route=self.target_slot)
            return
        self.route_switch_attempted = True
        self._call(self._step_deadline("route_switch"), "route switch",
                   self.ops.route_switch, self.target_slot)
        self._event("route-switched", to=self.target_slot)

    def _post_switch(self):
        deadline = self._step_deadline("post_switch")
        route = self._call(deadline, "route read-back", self.ops.route_status)
        if route.state != self.target_slot:
            raise StepFailed(f"route reads {route.state} after the switch")
        self._verify_candidate(deadline)
        self._probe(deadline, PUBLIC_PROBE_ATTEMPTS, self.public_health_url,
                    self._public_ok, "public health")
        self._probe(deadline, INGRESS_PROBE_ATTEMPTS, self.ingress_url,
                    self._ingress_ok, "mobile ingress")
        self._event("post-switch-proven")

    @staticmethod
    def _public_ok(status, body):
        return status == 200

    @staticmethod
    def _ingress_ok(status, body):
        if status != 401:
            return False
        try:
            error = json.loads(body).get("error") or {}
        except (ValueError, AttributeError):
            return False
        return (error.get("code") == MOBILE_INGRESS_CODE
                and error.get("retryable") is False)

    def _probe(self, deadline, attempts, url, accept, what):
        last = None
        for attempt in range(1, attempts + 1):
            try:
                status, body = self.ops.http_get(
                    url, min(HTTP_TIMEOUT_SECONDS, self._time_left(deadline)))
                last = status
                if accept(status, body):
                    return
            except (OSError, urllib.error.URLError, ValueError) as exc:
                last = type(exc).__name__
            if attempt < attempts:
                if self._time_left(deadline) <= PUBLIC_PROBE_DELAY_SECONDS:
                    break
                self.sleep(PUBLIC_PROBE_DELAY_SECONDS)
        raise StepFailed(f"{what} not proven (last={last})")

    def _update_worker(self):
        deadline = self._step_deadline("worker_update")
        self.worker_attempted = True
        self._call(deadline, "worker update", self.ops.worker_up, "candidate",
                   f"{IMAGE_REPO}:{self.deploy_sha}", self.deploy_sha)
        self.recovery_worker = self._prove_worker(deadline, self.candidate_image_id, self.deploy_sha)
        redis = self._call(deadline, "redis identity", self.ops.redis)
        if (len(redis) != 1 or redis[0].id != self.redis_baseline.id
                or redis[0].started_at != self.redis_baseline.started_at
                or redis[0].status != "running"):
            raise StepFailed("redis was recreated or restarted during the release")
        self._event("worker-updated", revision=self.deploy_sha)

    def _prove_worker(self, deadline, image_id, revision):
        while True:
            workers = self._call(deadline, "worker state", self.ops.worker)
            if len(workers) != 1:
                raise StepFailed(f"{len(workers)} worker containers, expected 1")
            worker = workers[0]
            if worker.status != "running":
                raise StepFailed(f"worker is {worker.status}")
            if worker.health == "healthy":
                break
            if worker.health not in ("starting", None) or \
                    self._time_left(deadline) <= WORKER_POLL_SECONDS:
                raise StepFailed(f"worker never became healthy ({worker.health})")
            self.sleep(WORKER_POLL_SECONDS)
        if worker.image_id != image_id:
            raise StepFailed("worker runs a different image than the exact one")
        baked = self._call(deadline, "worker BUILD_REVISION",
                           self.ops.container_build_revision, worker.id)
        if baked != revision or worker.app_revision != revision:
            raise StepFailed("worker revision does not match")
        return worker

    def _checkout(self):
        deadline = self._step_deadline("checkout")
        self.checkout_attempted = True
        self._call(deadline, "checkout", self.ops.checkout_reset, self.deploy_sha)
        head = self._call(deadline, "checkout head", self.ops.checkout_head)
        if head != self.deploy_sha:
            raise StepFailed("checkout HEAD is not DEPLOY_SHA")

    # â”€â”€ rollback â”€â”€
    def _rollback(self):
        self.budget.enter(contract.HOST_PHASE_SECONDS["diagnostics"],
                          contract.HOST_PHASE_SECONDS["diagnostics"])
        try:
            snapshot = self.ops.diagnostics(self._time_left(self.budget.phase_cutoff))
            self.log("diagnostics:\n" + snapshot.rstrip())
        except (StepFailed, OpError) as exc:
            self.log(f"diagnostics skipped: {exc}")
        self.budget.enter(contract.HOST_PHASE_SECONDS["release_rollback"],
                          contract.HOST_FAILURE_TAIL_SECONDS)
        steps = contract.RELEASE_ROLLBACK_STEP_SECONDS
        manual = (["release-prepare container cleanup unproven"]
                  if self.release_prepare_cleanup_unproven else [])
        if self.registration_closure_attempted:
            self._event("adult-failure-disposition", closure_proven=self.registration_closed,
                        migration_attempted=self.release_prepared,
                        schema_outcome="not-inferred", old_restart="forbidden")
            # Irreversible admission boundary: neither a timeout nor an
            # additive migration establishes old-image restart compatibility.
            # Close a surviving candidate first, including an ambiguous open.
            if self.candidate_started or self.already_switched:
                try:
                    self.ops.registration_latch(self.target_slot, self.deploy_sha,
                                                "close", self._time_left(
                        self.budget.deadline(steps["route_restore"])))
                except Exception:
                    manual.append("candidate registration closure UNPROVEN")
            self.previous_proven = False
            return self._forward_only_failure(manual, steps, reason=(
                "adult closure crossed; no automatic old route/worker restoration; "
                "schema unchanged is never inferred from a failed migration"))
        if not self.previous_proven:
            return self._forward_only_failure(manual, steps)
        if (self.forward_recovery and self.previous_worker is None
                and (self.worker_attempted
                     or self.baseline_worker_revision == self.deploy_sha)):
            # The only worker left is the candidate's: routing back would pair
            # the previous web with it. Keep the candidate pair serving.
            return self._forward_only_failure(manual, steps, reason=(
                "the previous worker was not proven and the candidate worker "
                "already runs; the previous web is never paired with it"))
        if self.forward_recovery and self.previous_worker is None:
            manual.append("previous worker was unproven at the recovery baseline and "
                          "is never restored")

        # Layer B: never route back to, or restart, a writer the durable floor
        # fences. The candidate keeps serving; recovery is fix forward.
        if (self.route_switch_attempted or self.worker_attempted) and \
                not self._rollback_target_admissible(
                    self.budget.deadline(steps["route_restore"])):
            manual.append("ROLLBACK_BELOW_FLOOR: the previous web/worker is below the "
                          "completion capability floor; candidate kept, fix forward")
            self._event("rollback-incomplete", manual="; ".join(manual))
            return EXIT_ROLLBACK_INCOMPLETE

        route_ok = True
        if self.previous_route is not None and (
                self.route_switch_attempted or self.candidate_started):
            route_ok = self._restore_route(self.budget.deadline(steps["route_restore"]))
            if not route_ok:
                manual.append(f"route is not proven {self.previous_route}")

        previous_ok = True
        if (self.route_switch_attempted or self.candidate_started) and route_ok:
            previous_ok = self._verify_previous(self.budget.deadline(steps["previous_verify"]))
            if not previous_ok:
                manual.append("previous web did not re-verify")

        worker_ok = True
        if self.worker_attempted:
            worker_ok = self._restore_worker(self.budget.deadline(steps["worker_restore"]))
            if not worker_ok:
                manual.append("WORKER ROLLBACK NOT PROVEN")

        if self.candidate_started:
            if route_ok and previous_ok and worker_ok:
                if not self._remove_candidate(self.budget.deadline(steps["candidate_removal"])):
                    manual.append(f"candidate slot {self.target_slot} not removed")
            else:
                manual.append(f"candidate slot {self.target_slot} kept (route/previous/"
                              "worker not proven)")

        self._restore_checkout(steps, manual)

        if self.release_prepared:
            self.log("note: release-prepare ran; expand migrations stay applied "
                     "(never rolled back)")
        if manual:
            self._event("rollback-incomplete", manual="; ".join(manual))
            return EXIT_ROLLBACK_INCOMPLETE
        self._event("rollback-verified", route=self.previous_route,
                    revision=self.previous_revision)
        return EXIT_ROLLED_BACK

    def _restore_checkout(self, steps, manual):
        if not self.checkout_attempted:
            return
        try:
            deadline = self.budget.deadline(steps["candidate_removal"])
            self.ops.checkout_reset(self.previous_commit, self._time_left(deadline))
            if self.ops.checkout_head(self._time_left(deadline)) != self.previous_commit:
                raise OpError("HEAD mismatch")
            self._event("checkout-restored", revision=self.previous_commit)
        except (StepFailed, OpError) as exc:
            manual.append(f"checkout not restored to {self.previous_commit}: {exc}")

    def _forward_only_failure(self, manual, steps, reason=None):
        """Forward recovery that could not prove the previous state has nothing
        to return to: the schema is past the previous writer. It never routes
        back, never restarts the previous worker and never removes the
        candidate (the only writer that can serve this schema); it restores
        only the checkout, so a re-run starts from the same host preflight."""
        self._restore_checkout(steps, manual)
        try:
            route = self.ops.route_status(self._time_left(
                self.budget.deadline(steps["route_restore"]))).state
        except (StepFailed, OpError):
            route = "unknown"
        if not (self.registration_closure_attempted or self.release_prepared or self.candidate_started
                or self.route_switch_attempted or self.worker_attempted):
            manual.insert(0, "FORWARD_RECOVERY_REFUSED: stopped before release-prepare, "
                             "candidate start, switch or worker change; route, slots, "
                             "worker and schema unchanged"
                             + (" (the candidate image was built)"
                                if self.image_build_attempted else "")
                             + ". Clear the stated reason before any new "
                             "authorization")
        else:
            manual.insert(0, "FORWARD_RECOVERY_INCOMPLETE: "
                             + (reason or "the previous serving state was not proven "
                                          "and is never restored")
                             + "; fix forward under a new attempt-bound authorization")
        manual.append(f"route={route} candidate={self.target_slot} "
                      f"registration_closure_proven={'yes' if self.registration_closed else 'no'} "
                      f"candidate_started={'yes' if self.candidate_started else 'no'} "
                      f"release_prepared={'yes' if self.release_prepared else 'no'} "
                      f"worker_replaced={'attempted' if self.worker_attempted else 'no'}")
        self._event("rollback-incomplete", manual="; ".join(manual))
        return EXIT_ROLLBACK_INCOMPLETE

    def _restore_route(self, deadline):
        # A retained web may have died or been replaced since baseline.
        # Prove its loaded boundary BEFORE a route change can reopen it.
        # This shares the existing route_restore deadline; no budget grows.
        if not self._verify_previous(deadline):
            self.log("route restore refused: previous web admission unproven")
            return False
        try:
            route = self.ops.route_status(self._time_left(deadline))
            if route.state == self.previous_route:
                return True
        except (StepFailed, OpError) as exc:
            self.log(f"route status during rollback: {exc}")
        if not self.route_switch_attempted:
            # The transaction never switched: a different route is drift that
            # this transaction must not "repair".
            return False
        try:
            self.ops.route_switch(self.previous_route, self._time_left(deadline))
            route = self.ops.route_status(self._time_left(deadline))
        except (StepFailed, OpError) as exc:
            self.log(f"route restore failed: {exc}")
            return False
        if route.state != self.previous_route:
            return False
        self._event("route-restored", to=self.previous_route)
        return True

    def _verify_previous(self, deadline):
        try:
            if self.previous_route == "legacy":
                current = self.ops.container(self.legacy_web.id, self._time_left(deadline))
                if current is None or current.status != "running":
                    return False
                if self.ops.container_build_revision(
                        current.id, self._time_left(deadline)) != self.previous_revision:
                    return False
                return self.ops.container_deep_health_revision(
                    current.id, self._time_left(deadline),
                    require_eligibility=self.previous_eligibility_proven) == self.previous_revision
            self.ops.slot_verify(self.previous_route, self.previous_revision,
                                 self._time_left(deadline),
                                 require_eligibility=self.previous_eligibility_proven)
            return True
        except (StepFailed, OpError) as exc:
            self.log(f"previous web verification failed: {exc}")
            return False

    def _restore_worker(self, deadline):
        if self.previous_worker is None:
            self.log("no proven previous worker to restore")
            return False
        try:
            pinned = self.ops.image_id(self.worker_rollback_tag, self._time_left(deadline))
            if pinned != self.previous_worker.image_id:
                self.log("worker rollback tag no longer names the exact previous image")
                return False
            self.ops.worker_up("previous", self.worker_rollback_tag,
                               self.previous_revision, self._time_left(deadline))
            self._prove_worker(deadline, self.previous_worker.image_id,
                               self.previous_revision)
        except (StepFailed, OpError) as exc:
            self.log(f"worker restore failed: {exc}")
            return False
        self._event("worker-restored", image=self.previous_worker.image_id)
        return True

    def _remove_candidate(self, deadline):
        try:
            route = self.ops.route_status(self._time_left(deadline))
            if (route.state != self.previous_route
                    or route.backend != ROUTE_BACKENDS[self.previous_route]):
                raise StepFailed("route drifted before candidate removal")
            outcome = self.ops.slot_remove(self.target_slot, self.deploy_sha,
                                           self._time_left(deadline))
        except (StepFailed, OpError) as exc:
            self.log(f"candidate removal failed: {exc}")
            return False
        self._event("candidate-removed", slot=self.target_slot, outcome=outcome)
        return True

    # â”€â”€ success tail â”€â”€
    def _retire(self):
        self.budget.enter(contract.HOST_PHASE_SECONDS["retirement"],
                          contract.HOST_SUCCESS_TAIL_SECONDS)
        steps = contract.RETIREMENT_STEP_SECONDS
        if not self.registration_closed:
            self._drain(self.budget.deadline(steps["drain"]))
        status = EXIT_OK
        deadline = self.budget.deadline(steps["backend_retirement"])
        try:
            if not self.registration_closed:
                self._retire_old_backend(deadline)
        except (StepFailed, OpError) as exc:
            self._event("retirement-incomplete", backend=self.previous_route,
                        reason=str(exc))
            status = EXIT_COMMITTED_RESIDUE
        # Only once the old backend is proven gone: no historical-only writer of
        # this host remains, so raising the floor costs no availability.
        if status == EXIT_OK and CAPABILITY in self.candidate_capabilities:
            status = self._activate_capability(
                self.budget.deadline(steps["capability_activation"]))
        hk_deadline = self.budget.deadline(steps["housekeeping"])

        reserve = COACH_FINAL_PROOF_RESERVE_SECONDS if status == EXIT_OK and self.adult_transition else 0

        def timeout_for():
            return min(120, hk_deadline - reserve - self.clock())

        try:
            for note in self.ops.housekeeping(
                    {self.deploy_sha, self.previous_revision},
                    self.previous_revision, timeout_for):
                self.log(f"housekeeping warning: {note}")
        except (OpError, OSError) as exc:
            self.log(f"housekeeping warning: {exc}")
        if status == EXIT_OK and self.adult_transition:
            digest = self._call(hk_deadline, "post-retirement loaded Coach pair",
                                self.ops.coach_release_complete)
            if not coach.DIGEST.fullmatch(digest or "") or digest != self.coach_digest:
                raise StepFailed("final loaded Coach pair differs from the opened pair")
            # The event name is kept for the existing log parsers; its values are
            # the reviewed source profile both loaded actors attested.
            self._event("coach-containment-proven", digest=digest, version=coach.VERSION,
                        **{field: coach.PROFILE_EVENT for field in coach.PROFILE_EVENT_FIELDS})
        if status == EXIT_OK:
            self._event("release-complete", route=self.target_slot,
                        revision=self.deploy_sha)
        return status

    def _drain(self, deadline):
        ceiling = min(self.clock() + self.drain_max_seconds, deadline)
        started = self.clock()
        observed = None
        while True:
            try:
                observed = self.ops.established_connections(
                    self.previous_backend, max(1, min(10, ceiling - self.clock())))
            except OpError as exc:
                observed = None
                self.log(f"drain observation unavailable: {exc}")
            if observed == 0:
                self._event("drain-complete", backend=self.previous_backend,
                            seconds=int(self.clock() - started))
                return
            if self.clock() + self.drain_poll_seconds >= ceiling:
                break
            self.sleep(self.drain_poll_seconds)
        self._event("drain-deadline", backend=self.previous_backend,
                    residual=("unknown" if observed is None else observed),
                    seconds=int(self.clock() - started))

    def _retire_old_backend(self, deadline):
        route = self._call(deadline, "pre-retirement route", self.ops.route_status)
        if (route.state != self.target_slot
                or route.backend != ROUTE_BACKENDS[self.target_slot]):
            raise StepFailed("route drifted before previous backend retirement")
        if self.previous_route == "legacy":
            current = self.ops.container(self.legacy_web.id, self._time_left(deadline))
            if current is None:
                self._event("legacy-retired", container="already-absent")
                return
            revision = self.ops.container_build_revision(current.id,
                                                         self._time_left(deadline))
            if revision != self.previous_revision:
                raise StepFailed("legacy web no longer runs the previous revision")
            self.ops.stop_and_remove(current.id, self._time_left(deadline))
            self._event("legacy-retired", container=current.id[:12])
            return
        outcome = self.ops.slot_remove(self.previous_route, self.previous_revision,
                                       self._time_left(deadline))
        if outcome == "foreign":
            raise StepFailed(f"slot {self.previous_route} no longer holds the "
                             "previous revision")
        self._event("slot-retired", slot=self.previous_route, outcome=outcome)


# â”€â”€ Command line (production defaults only) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _validate_contract_environment(environ):
    expected = contract.host_timeout_environment()
    for name, value in expected.items():
        if environ.get(name) != value:
            raise ValueError(f"{name} does not match the canonical contract")


def main(argv=None, environ=None):
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    for name in ("--deploy-sha", "--previous-commit", "--deploy-dir", "--context",
                 "--work-dir", "--public-health-url", "--transaction-epoch"):
        run.add_argument(name, required=True)
    run.add_argument("--mode", required=True)
    args = parser.parse_args(argv)
    try:
        if not (_SHA.fullmatch(args.deploy_sha) and _SHA.fullmatch(args.previous_commit)):
            raise ValueError("revisions must be lowercase 40-hex")
        # The host is Linux: validate as POSIX paths whatever runs the tests.
        deploy_dir, context, work = (PurePosixPath(args.deploy_dir),
                                     PurePosixPath(args.context),
                                     PurePosixPath(args.work_dir))
        if not all(path.is_absolute() for path in (deploy_dir, context, work)):
            raise ValueError("paths must be absolute")
        if context.parent != deploy_dir or work.parent != deploy_dir or context == work:
            raise ValueError("context and work dir must be private directories of "
                             "DEPLOY_DIR")
        main_project = deploy_dir.name
        if not _PROJECT.fullmatch(main_project) or main_project.startswith("axisai-web-"):
            raise ValueError("DEPLOY_DIR basename is not a Compose project name")
        url = urlsplit(args.public_health_url)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None):
            raise ValueError("PUBLIC_HEALTH_URL must be HTTPS without credentials")
        if not re.fullmatch(r"[0-9]{1,15}", args.transaction_epoch):
            raise ValueError("transaction epoch must be a monotonic second count")
        if args.mode not in MODES:
            raise ValueError("invalid transaction mode")
        epoch = int(args.transaction_epoch)
    except ValueError as exc:
        print(f"r6-deploy: invalid invocation: {exc}", file=sys.stderr)
        return EXIT_USAGE
    try:
        _validate_contract_environment(environ)
    except ValueError as exc:
        print(f"r6-deploy: {exc}", file=sys.stderr)
        return EXIT_CONTRACT
    phases = contract.HOST_PHASE_SECONDS
    forward_cutoff = min(time.monotonic() + phases["release_forward"],
                         epoch + phases["git_preparation"] + phases["release_forward"])
    ops = HostOps(deploy_dir=Path(deploy_dir), context_dir=Path(context),
                  work_dir=Path(work),
                  main_project=main_project,
                  deploy_sha=args.deploy_sha, previous_commit=args.previous_commit,
                  python=sys.executable, environ=dict(environ))
    transaction = Transaction(ops, deploy_sha=args.deploy_sha,
                              previous_commit=args.previous_commit,
                              public_health_url=args.public_health_url,
                              budget=Budget(time.monotonic, forward_cutoff),
                              mode=args.mode,
                              repair_authorization=environ.get("AXISAI_R6_REPAIR_AUTHORIZATION", ""),
                              repair_snapshot=environ.get("AXISAI_R6_REPAIR_SNAPSHOT", ""))
    return transaction.run()


if __name__ == "__main__":
    sys.exit(main())
