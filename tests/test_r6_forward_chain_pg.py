"""Historical R6 chain plus its additive successors.

The historical R6 baseline was ``c6f8b0d2e4a1`` (restore receipt, 2026-11-09).
Preserve its four reviewed forward migrations as a frozen prefix, then add
the source-qualified M4 monitoring revision, the account-deletion
destruction record, owner-private exercises, and the dormant C1 Nutrition
history expansion (re-landed as 19cb998acd2f; the reverted c1a9b7e5d301 is
retired, see app/retired_revisions.py):

    c6f8b0d2e4a1 -> d8f1a3c5e7b9 -> f01c0a1e0001 -> e1a5f0c3d2b4 -> f01e2a5e0002
        -> f01a4e000003 -> ad17de1e0001 -> e5b27aa4101c -> 19cb998acd2f
        -> 5cc5aa7e47ba (G4 cardio-session outcomes) -> a7d3c9e1f2b4 (PD1 goal pace)
        -> b7d2e9f4a1c3 (PD2 training-start decision)
        -> c8e1f3a5b702 (PD5 nutrition adherence)
        -> e6a4b91d702c (PD6 weekly review)
        -> 6e25ecb68c09 (product analytics v2 consent/outbox/erasure)
        -> f14209ba73c6 (retention and PD6 allowance)
        -> 47742cf2ff11 (Model L owner objection/notice state)
        -> c4f8a2d61e93 (Model L subject lifecycle)
        -> d879a3276c53 (first-party analytics event store)
        -> 7c22e53a6fbc (analytics restore fence control record)
        -> 61e59cfd56b0 (in-app support message store)
        -> b4e32c7d9a61 (Support health-consent version, FD-4)
        -> 8cd4850fe042 (V12-10 split preference, two nullable columns)
        -> d4b7e19c5a26 (mobile session proven generation, one nullable column)

Each migration has its own isolated test on synthetic tables. This module is
the CHAIN qualification on a database built only by the real Alembic history:

* the graph is exactly that frozen prefix plus those successors, linear, one head;
* the schema the Alembic history builds at ``c6f8b0d2e4a1``, plus production's
  itemized legacy differences (the ``activity_clap`` table, NOT NULL on
  ``user.rank_points`` and ``user.streak_count``, six server-side column
  defaults), equals production's catalog
  as read back on 2026-11-09 (columns, constraints, triggers, functions,
  sequences, relations; index definitions were not read back) and reproduces
  the restore's column digest; every populated test here runs on that
  production-shaped schema;
* a database at ``c6f8b0d2e4a1`` populated the way production is (completion
  floor raised, historical Pump Check evidence, photo-free claims, legacy
  FatSecret rows, narrow-scope allowance buckets) is brought to head by the
  real ``flask release-prepare``; every pre-existing row is unchanged, no
  existing field is rewritten, deleted or retroactively authorized (no consent rows, no
  erasure rows), and the O2-B completion-claim retention fence is installed;
* the whole chain runs in ONE transaction (migrations/env.py): a lock that
  blocks the third migration rolls the first two back too, the previous
  (``c6f8b0d2e4a1``) writer still boots, and a plain rerun completes;
* the R6 forward-recovery gate, given the complete source delta, refuses
  the live head and admits post-migration states (first, third and final
  revision); foreign/missing version states stay covered by
  ``test_r6_forward_recovery_pg``; after migration the previous writer cannot
  boot and the candidate can;
* downgrade refuses once erasure or legal-hold evidence exists.

This is disposable-schema qualification. It is NOT a rehearsal against a
restored copy of production data.

Gating: ``pg_concurrency`` marker and a disposable ``PG_TEST_DATABASE_URL``.
In the CI job ``R6_FORWARD_CHAIN_REQUIRED=1`` turns an unreachable database
into a failure instead of a skip. Never point it at a database you care about.
"""
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest
import sqlalchemy as sa

if (os.environ.get("R6_FORWARD_CHAIN_REQUIRED") == "1"
        and os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1"):
    raise RuntimeError("R6 chain qualification requires FITX_PG_CONCURRENCY_TEST=1")

from tests.test_r6_dual_revision_pg import (  # noqa: E402,F401 - pg_url is a fixture
    _boot_tool, _dispose, _versions, pg_url,
)

pytestmark = pytest.mark.pg_concurrency

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import migration_expand_contract as mec  # noqa: E402
import r6_deploy_transaction as tx  # noqa: E402

LIVE_HEAD = "c6f8b0d2e4a1"
R6_CHAIN = ("d8f1a3c5e7b9", "f01c0a1e0001", "e1a5f0c3d2b4", "f01e2a5e0002")
CHAIN = R6_CHAIN + ("f01a4e000003", "ad17de1e0001", "e5b27aa4101c", "19cb998acd2f",
                    "5cc5aa7e47ba", "a7d3c9e1f2b4", "b7d2e9f4a1c3", "c8e1f3a5b702", "e6a4b91d702c",
                    "6e25ecb68c09", "f14209ba73c6", "47742cf2ff11", "c4f8a2d61e93", "d879a3276c53",
                    "7c22e53a6fbc", "61e59cfd56b0", "b4e32c7d9a61", "8cd4850fe042",
                    "d4b7e19c5a26")
HEAD = CHAIN[-1]
FLOOR_REVISION = "e" * 40
PREV_SHA = "a" * 40
CAND_SHA = "c" * 40

# Application tables the seed populates; every one exists at LIVE_HEAD.
SEEDED = ("user", "meal_log", "custom_meal", "custom_meal_item", "weekly_check_in",
          "pump_check", "workout_log", "workout_completion_day", "ai_allowance_bucket",
          "completion_capability_floor", "activity", "activity_clap")
NEW_TABLES = ("health_consent_state", "health_consent_event", "meal_log_retained_total",
              "health_erasure", "health_legal_hold", "health_erasure_retry",
              "account_deletion_record", "private_exercise",
              "nutrition_plan_edit_operation", "nutrition_plan_mutation_record",
              "training_session_outcome", "training_start_decision",
              "product_analytics_consent", "product_analytics_outbox",
              "product_analytics_erasure",
              "workout_schedule_coverage", "weekly_review_admission",
              "product_analytics_preference", "support_message", "support_legal_hold",
              "support_erasure_locator")
PROVIDER_COLUMNS = {"meal_log": ("provider_items", "provider_acquired_at", "provider_expired_at"),
                    "custom_meal_item": ("provider_acquired_at", "provider_expired_at")}


@pytest.fixture
def chain_url(request):
    url = os.environ.get("PG_TEST_DATABASE_URL", "")
    if os.environ.get("R6_FORWARD_CHAIN_REQUIRED") == "1":
        probe = sa.create_engine(url) if url else None
        try:
            assert probe is not None, "PG_TEST_DATABASE_URL is required"
            with probe.connect() as connection:
                connection.execute(sa.text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 - reported as a failure
            pytest.fail(f"R6 chain qualification requires PostgreSQL: {exc!r}")
        finally:
            if probe is not None:
                probe.dispose()
    return request.getfixturevalue("pg_url")


def _engine(url):
    return sa.create_engine(url, poolclass=sa.pool.NullPool)


def _sql(url, statement, **params):
    engine = _engine(url)
    try:
        with engine.begin() as connection:
            result = connection.execute(sa.text(statement), params)
            return result.fetchall() if result.returns_rows else None
    finally:
        engine.dispose()


def _pgcode(callable_):
    try:
        callable_()
    except sa.exc.DBAPIError as exc:
        return getattr(exc.orig, "pgcode", None)
    return None


def _upgrade_to(monkeypatch, revision):
    import flask_migrate
    tool = _boot_tool(monkeypatch)
    try:
        with tool.app_context():
            flask_migrate.upgrade(revision=revision)
    finally:
        _dispose(tool)


def _release_prepare(monkeypatch):
    """The real one-off release step R6 runs (FITX_SKIP_DB_INIT=1 tool boot)."""
    tool = _boot_tool(monkeypatch)
    try:
        return tool.test_cli_runner().invoke(args=["release-prepare"])
    finally:
        _dispose(tool)


# ── seed: production-shaped state at the live head ──────────────────────────

def _seed(url):
    """Rows as production holds them at c6f8b0d2e4a1. Returns the owner ids."""
    from app.services import completion_fence

    engine = _engine(url)
    try:
        with engine.begin() as c:
            ids = {}
            # Production accounts carry a referral code (registration sets it;
            # release-prepare back-fills only missing ones, which is not part
            # of the migration chain and would otherwise show up as a diff).
            for index, name in enumerate(("r6_rich", "r6_claim_only", "r6_bystander")):
                ids[name] = c.execute(sa.text(
                    'INSERT INTO "user" (username, email, cognito_sub, referral_code) '
                    "VALUES (:n, :e, :s, :r) RETURNING id"),
                    {"n": name, "e": f"{name}@example.com", "s": f"sub-{name}",
                     "r": f"R6CHAIN{index:04d}"}).scalar()
            rich = ids["r6_rich"]
            # Production's legacy social row: one clap (activity_clap holds one).
            activity = c.execute(sa.text(
                "INSERT INTO activity (user_id, activity_type, content, \"timestamp\") "
                "VALUES (:u, 'workout', 'synthetic', now()) RETURNING id"), {"u": rich}).scalar()
            c.execute(sa.text(
                "INSERT INTO activity_clap (activity_id, user_id, created_at) "
                "VALUES (:a, :u, now())"), {"a": activity, "u": ids["r6_bystander"]})
            # Historical (pre-floor) completion evidence and an ordinary log.
            c.execute(sa.text(
                "INSERT INTO pump_check (user_id, image_key, location_type, description, "
                "visibility, shared_friend_ids, likes_count, comments_count, reposts_count, "
                "valid, fallback, date_key, created_at) VALUES (:u, NULL, 'gym', 'synthetic', "
                "'private', '[]', 0, 0, 0, true, false, '2026-10-01', now())"), {"u": rich})
            c.execute(sa.text(
                "INSERT INTO workout_log (user_id, exercise_name, sets, reps, weight_kg, volume, "
                "created_at) VALUES (:u, 'Squat', 3, 5, 100, 1500, now())"), {"u": rich})
            # Legacy FatSecret-origin diary rows (no provenance columns yet).
            for source, kcal in (("search", 300), ("barcode", 120), ("manual", 450)):
                c.execute(sa.text(
                    "INSERT INTO meal_log (user_id, ogun, yemekler, kalori, tarih, source) "
                    "VALUES (:u, 'Öğle', :y, :k, '2026-11-01', :s)"),
                    {"u": rich, "y": f"legacy {source}", "k": kcal, "s": source})
            meal = c.execute(sa.text(
                "INSERT INTO custom_meal (user_id, meal_name, date_key) "
                "VALUES (:u, 'Saved', '2026-11-01') RETURNING id"), {"u": rich}).scalar()
            c.execute(sa.text(
                "INSERT INTO custom_meal_item (custom_meal_id, food_name, grams, calories, "
                "protein, carbs, fat) VALUES (:m, 'Oats', 80, 300, 10, 54, 6)"), {"m": meal})
            c.execute(sa.text(
                "INSERT INTO weekly_check_in (user_id, weight) VALUES (:u, 81.5)"), {"u": rich})
            # Narrow (pre-LAUNCH_FREE) scopes, as the live predicate allows.
            for scope, key, used in (("STARTER", "NEVER", 4), ("PREMIUM", "2026-11", 7)):
                c.execute(sa.text(
                    "INSERT INTO ai_allowance_bucket (user_id, scope, feature, period_key, "
                    "policy_version, granted, used, reserved, billed_releases, created_at, "
                    "updated_at) VALUES (:o, :s, 'coach', :k, 'launch-v1-usable-result', 60, "
                    ":u, 1, 0, now(), now())"), {"o": rich, "s": scope, "k": key, "u": used})
    finally:
        engine.dispose()

    # Production's completion floor is raised (R1); new claims exist after it.
    engine = _engine(url)
    try:
        with engine.connect() as connection:
            completion_fence.raise_floor(connection, FLOOR_REVISION)
    finally:
        engine.dispose()
    for owner in (ids["r6_rich"], ids["r6_claim_only"]):
        _sql(url, "INSERT INTO workout_completion_day (user_id, date_key, proof, created_at) "
                  "VALUES (:u, '2026-11-02', 'none', now())", u=owner)
    return ids


def _snapshot(url, tables=SEEDED, like=None):
    """Every row of every table. With ``like`` (an earlier snapshot), only the
    tables and columns that snapshot had, so added columns are excluded."""
    engine = _engine(url)
    try:
        with engine.connect() as connection:
            inspector = sa.inspect(connection)
            snapshot = {}
            for table in (like if like is not None else tables):
                columns = (like[table][0] if like is not None
                           else sorted(c["name"] for c in inspector.get_columns(table)))
                quoted = ", ".join(f'"{name}"' for name in columns)
                rows = connection.execute(sa.text(f'SELECT {quoted} FROM "{table}"')).all()
                snapshot[table] = (columns, sorted(repr(tuple(row)) for row in rows))
            return snapshot
    finally:
        engine.dispose()


def _bucket_scope(url):
    return _sql(url, "SELECT pg_get_constraintdef(oid), convalidated FROM pg_catalog.pg_constraint "
                     "WHERE conname = 'ck_ai_allowance_bucket_scope'")[0]


def _has_tables(url, names):
    engine = _engine(url)
    try:
        inspector = sa.inspect(engine)
        return {name: inspector.has_table(name) for name in names}
    finally:
        engine.dispose()


def _verify_head_fence(url):
    """The installed fence must be the O2-B reviewed one, strictly verified."""
    import importlib.util
    path = ROOT / "migrations" / "versions" / "f01e2a5e0002_health_withdrawal_erasure.py"
    spec = importlib.util.spec_from_file_location("_r6_chain_o2b", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = _engine(url)
    try:
        with engine.connect() as connection:
            module.verify_fence(connection)
            source = connection.execute(sa.text(
                "SELECT p.prosrc FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n "
                "ON n.oid = p.pronamespace WHERE n.nspname = 'public' "
                "AND p.proname = 'completion_fence_claim_retention'")).scalar()
    finally:
        engine.dispose()
    assert source == module.RETENTION_BODY


# ── 1. the graph (no database) ──────────────────────────────────────────────

def test_release_chain_preserves_reviewed_r6_prefix_and_additive_successors():
    from alembic.script import ScriptDirectory
    script = ScriptDirectory(str(ROOT / "migrations"))
    assert script.get_heads() == [HEAD]
    assert CHAIN[:len(R6_CHAIN)] == R6_CHAIN
    walked = [rev.revision for rev in script.iterate_revisions(HEAD, LIVE_HEAD)]
    assert tuple(reversed(walked)) == CHAIN
    parent = LIVE_HEAD
    for revision in CHAIN:
        rev = script.get_revision(revision)
        assert rev.down_revision == parent and not rev.branch_labels and not rev.dependencies
        parent = revision
    # The completion fence the O2-B migration replaces is already live.
    live = {rev.revision for rev in script.iterate_revisions(LIVE_HEAD, "base")}
    assert "d7e3a9c1f5b8" in live and not live & set(CHAIN)


# Production (database-1-dr) at LIVE_HEAD. The column digest is the restore
# verifier's: sha256 of json.dumps(information_schema.columns (table, column,
# data_type, is_nullable) ORDER BY 1,2). The isolated restore (13:20Z) and the
# founder-authorized read-only catalog SELECT on production (18:07Z, readback
# command 708facb8, AXISAI-R6-MERGE-AND-SCHEMA-READBACK-01) agree on it. The fixture is
# that readback: schema metadata only (columns, constraints, triggers, function
# definition md5s, sequences, relations), no rows.
PRODUCTION_SCHEMA = json.loads(
    (ROOT / "tests" / "fixtures" / "r6_production_schema_c6f8b0d2e4a1.json").read_text())
PRODUCTION_LIVE_HEAD_SCHEMA_SHA256 = (
    "e6102ff7584b7c349ca36f5711caeba1d2ec4314581a530a33f3cf7ab95253ba")

# Every difference between the Alembic history at LIVE_HEAD and production,
# itemized from that readback and its first CI comparison. The catalog test
# below proves nothing else differs in the sections read back. Index
# definitions were NOT read back (output size limit), so indexes that are not
# constraints are not compared. All are legacy definitions older than the
# migration history's coverage; no release migration references any of them.
#   D1 ``activity_clap``: created by an early create_all boot of the
#      ``ActivityClap`` model (42fea79a; removed in 9c085e55; never in a
#      migration). Both of its foreign keys are ON DELETE NO ACTION.
#   D2/D3 ``user.rank_points`` / ``user.streak_count``: NOT NULL in production;
#      the model and the migrations leave them nullable (both DEFAULT 0).
#   D4-D9 server-side DEFAULTs production has and the migrations do not:
#      friendship.created_at now(), friendship.status 'pending',
#      meal_log.source 'manual' (= the model's client-side default),
#      message.is_read false, message.message_type 'text',
#      message.timestamp now(). Found by this test's first full-catalog CI
#      run (job 129348812788); nothing else differed on PG18.
PRODUCTION_LEGACY_DDL = (
    "CREATE TABLE activity_clap ("
    " id SERIAL NOT NULL, activity_id INTEGER NOT NULL, user_id INTEGER NOT NULL,"
    " created_at TIMESTAMP WITHOUT TIME ZONE, PRIMARY KEY (id),"
    " CONSTRAINT uq_activity_clap UNIQUE (activity_id, user_id),"
    " FOREIGN KEY (activity_id) REFERENCES activity (id),"
    ' FOREIGN KEY (user_id) REFERENCES "user" (id))',
    'ALTER TABLE "user" ALTER COLUMN rank_points SET NOT NULL',
    'ALTER TABLE "user" ALTER COLUMN streak_count SET NOT NULL',
    "ALTER TABLE friendship ALTER COLUMN created_at SET DEFAULT now(),"
    " ALTER COLUMN status SET DEFAULT 'pending'",
    "ALTER TABLE meal_log ALTER COLUMN source SET DEFAULT 'manual'",
    "ALTER TABLE message ALTER COLUMN is_read SET DEFAULT false,"
    " ALTER COLUMN message_type SET DEFAULT 'text',"
    ' ALTER COLUMN "timestamp" SET DEFAULT now()',
)
LEGACY_NAMES = ("activity_clap", "rank_points", "streak_count", "friendship", "message_type",
                "is_read")
# Columns whose definition differs (nullability or default) between the
# Alembic history and production.
LEGACY_CHANGED_COLUMNS = {
    ("user", "rank_points"), ("user", "streak_count"),
    ("friendship", "created_at"), ("friendship", "status"), ("meal_log", "source"),
    ("message", "is_read"), ("message", "message_type"), ("message", "timestamp")}

_CATALOG = {
    "columns": "SELECT table_name, column_name, data_type, is_nullable, udt_name, "
               "character_maximum_length, numeric_precision, numeric_scale, "
               "left(column_default, 80) FROM information_schema.columns "
               "WHERE table_schema = 'public'",
    # contype n (PG18 only) duplicates is_nullable and is left out on both sides.
    "constraints": "SELECT cl.relname, co.conname, co.contype, pg_get_constraintdef(co.oid), "
                   "co.confdeltype, co.confupdtype, rc.relname, co.condeferrable, co.convalidated "
                   "FROM pg_constraint co JOIN pg_class cl ON cl.oid = co.conrelid "
                   "JOIN pg_namespace n ON n.oid = cl.relnamespace "
                   "LEFT JOIN pg_class rc ON rc.oid = co.confrelid "
                   "WHERE n.nspname = 'public' AND co.contype <> 'n'",
    "triggers": "SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid), t.tgenabled "
                "FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND NOT t.tgisinternal",
    "functions": "SELECT p.proname, md5(pg_get_functiondef(p.oid)) FROM pg_proc p "
                 "JOIN pg_namespace n ON n.oid = p.pronamespace "
                 "WHERE n.nspname = 'public' AND p.prokind = 'f'",
    "sequences": "SELECT sequence_name, data_type FROM information_schema.sequences "
                 "WHERE sequence_schema = 'public'",
    "relations": "SELECT c.relname, c.relkind FROM pg_class c "
                 "JOIN pg_namespace n ON n.oid = c.relnamespace "
                 "WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','f')",
}


def _catalog(url):
    """The readback's catalog sections, read the same way from ``url``."""
    engine = _engine(url)
    try:
        with engine.connect() as connection:
            return {name: sorted(json.loads(json.dumps([list(row) for row in
                                 connection.execute(sa.text(query))])))
                    for name, query in _CATALOG.items()}
    finally:
        engine.dispose()


def _column_digest(url):
    rows = _sql(url, "SELECT table_name, column_name, data_type, is_nullable "
                     "FROM information_schema.columns WHERE table_schema='public' ORDER BY 1,2")
    return hashlib.sha256(json.dumps([list(row) for row in rows]).encode()).hexdigest()


def _production_live_head(monkeypatch, url):
    """A database at LIVE_HEAD shaped exactly like production's schema."""
    _upgrade_to(monkeypatch, LIVE_HEAD)
    for statement in PRODUCTION_LEGACY_DDL:
        _sql(url, statement)


def _diff(ci, production):
    return {name: {"ci_only": [row for row in ci[name] if row not in production[name]],
                   "production_only": [row for row in production[name] if row not in ci[name]]}
            for name in _CATALOG
            if ci[name] != production[name]}


def test_the_qualified_live_head_schema_is_production_s_schema(chain_url, monkeypatch):
    """The chain is qualified on the Alembic history plus production's three
    itemized legacy differences. This proves that schema IS production's at
    c6f8b0d2e4a1, section by section, so the results transfer to the real
    upgrade. A mismatch prints the itemized difference and fails."""
    production = {name: sorted(PRODUCTION_SCHEMA[name]) for name in _CATALOG}
    assert len(production["relations"]) == 73 and len(production["columns"]) == 709

    _upgrade_to(monkeypatch, LIVE_HEAD)
    alembic = _catalog(chain_url)
    for statement in PRODUCTION_LEGACY_DDL:
        _sql(chain_url, statement)
    shaped = _catalog(chain_url)

    diff = _diff(shaped, production)
    if diff:
        print("R6_CHAIN_CATALOG_DIFF=" + json.dumps(diff))
    assert diff == {}, sorted(diff)
    assert _column_digest(chain_url) == PRODUCTION_LIVE_HEAD_SCHEMA_SHA256

    # The legacy DDL is exactly the difference, nothing more: Alembic alone
    # differs from production only in activity_clap's objects and the eight
    # itemized column definitions.
    raw = _diff(alembic, production)
    assert all(not part["ci_only"] or name == "columns" for name, part in raw.items()), raw
    assert {(row[0], row[1]) for row in raw["columns"]["ci_only"]} == LEGACY_CHANGED_COLUMNS
    assert {(row[0], row[1]) for row in raw["columns"]["production_only"]} == (
        LEGACY_CHANGED_COLUMNS | {("activity_clap", "activity_id"), ("activity_clap", "created_at"),
                                  ("activity_clap", "id"), ("activity_clap", "user_id")})
    for name in ("constraints", "sequences", "relations"):
        assert raw[name]["production_only"] and all(
            "activity_clap" in json.dumps(row) for row in raw[name]["production_only"]), raw[name]
    assert "triggers" not in raw and "functions" not in raw

    # And no release migration references a legacy object.
    for revision in CHAIN:
        (path,) = (ROOT / "migrations" / "versions").glob(f"{revision}_*.py")
        text = path.read_text()
        assert not [name for name in LEGACY_NAMES if name in text], path.name


@pytest.fixture
def trees(tmp_path):
    """Candidate = the repository; previous = the repository at LIVE_HEAD."""
    previous_dir = tmp_path / "previous-migrations"
    shutil.copytree(ROOT / "migrations", previous_dir,
                    ignore=shutil.ignore_patterns("__pycache__"))
    for path in (previous_dir / "versions").glob("*.py"):
        if path.name.split("_", 1)[0] in CHAIN:
            path.unlink()
    candidate = frozenset(tx._revisions_with_digests(ROOT / "migrations" / "versions", mec))
    previous = frozenset(tx._revisions_with_digests(previous_dir / "versions", mec))
    assert candidate - previous == set(CHAIN) and LIVE_HEAD in previous
    return {"previous_dir": previous_dir, "candidate": candidate, "previous": previous}


# ── 2. populated upgrade through the real release step ──────────────────────

def test_populated_live_head_reaches_head_without_touching_existing_rows(chain_url, monkeypatch):
    _production_live_head(monkeypatch, chain_url)
    assert _versions(chain_url) == [LIVE_HEAD]
    ids = _seed(chain_url)
    before = _snapshot(chain_url)
    assert len(before["workout_completion_day"][1]) == 2
    definition, valid = _bucket_scope(chain_url)
    assert valid is True and "LAUNCH_FREE" not in definition
    assert not any(_has_tables(chain_url, NEW_TABLES).values())

    result = _release_prepare(monkeypatch)
    assert result.exit_code == 0, result.output
    assert _versions(chain_url) == [HEAD]

    # Every pre-existing row is byte-for-byte the same on its original columns.
    assert _snapshot(chain_url, like=before) == before

    # Expand-only: provenance columns exist, nullable, never backfilled.
    for table, columns in PROVIDER_COLUMNS.items():
        rows = _sql(chain_url, f"SELECT {', '.join(columns)} FROM {table}")
        assert rows and all(value is None for row in rows for value in row)
    assert all(_has_tables(chain_url, NEW_TABLES).values())
    # Nothing retroactively authorized or erased; no retained totals invented.
    for table in ("health_consent_state", "health_consent_event", "health_erasure",
                  "health_legal_hold", "meal_log_retained_total",
                  "account_deletion_record", "private_exercise",
                  "nutrition_plan_edit_operation", "nutrition_plan_mutation_record",
                  "training_session_outcome", "training_start_decision",
                  "product_analytics_consent", "product_analytics_outbox",
                  "product_analytics_erasure",
                  "workout_schedule_coverage", "weekly_review_admission",
              "product_analytics_preference"):
        assert _sql(chain_url, f"SELECT count(*) FROM {table}")[0][0] == 0, table
    definition, valid = _bucket_scope(chain_url)
    assert valid is True and "'LAUNCH_FREE'" in definition and "'STARTER'" in definition
    _verify_head_fence(chain_url)

    # O2-B retention: a live owner's claim is still undeletable without a
    # stopped erasure; account deletion (owner gone) still removes claims.
    rich, claim_only = ids["r6_rich"], ids["r6_claim_only"]
    assert _pgcode(lambda: _sql(
        chain_url, "DELETE FROM workout_completion_day WHERE user_id = :u", u=rich)) == "AXF05"
    _sql(chain_url, 'DELETE FROM "user" WHERE id = :u', u=claim_only)
    assert _sql(chain_url, "SELECT count(*) FROM workout_completion_day WHERE user_id = :u",
                u=claim_only)[0][0] == 0
    assert _sql(chain_url, "SELECT count(*) FROM workout_completion_day WHERE user_id = :u",
                u=rich)[0][0] == 1

    # Rerun is a no-op: same head, same rows.
    settled = _snapshot(chain_url, SEEDED + NEW_TABLES)
    rerun = _release_prepare(monkeypatch)
    assert rerun.exit_code == 0, rerun.output
    assert _versions(chain_url) == [HEAD]
    assert _snapshot(chain_url, SEEDED + NEW_TABLES) == settled
    _verify_head_fence(chain_url)


def test_populated_g4_upgrades_to_pd1_then_pd2(chain_url, monkeypatch):
    from flask_migrate import check

    _upgrade_to(monkeypatch, "5cc5aa7e47ba")
    _sql(chain_url, 'INSERT INTO "user" (username, email, referral_code) '
         "VALUES ('g4-owner', 'g4-owner@example.invalid', 'G4OWNER')")
    before = _snapshot(chain_url, ("user",))
    assert not _has_tables(chain_url, ("training_start_decision",))["training_start_decision"]

    _upgrade_to(monkeypatch, "a7d3c9e1f2b4")
    assert _versions(chain_url) == ["a7d3c9e1f2b4"]
    assert _sql(chain_url, 'SELECT goal_pace FROM "user"') == [(None,)]
    result = _release_prepare(monkeypatch)
    assert result.exit_code == 0, result.output
    assert _versions(chain_url) == [HEAD]
    assert _snapshot(chain_url, like=before) == before
    assert _sql(chain_url, "SELECT count(*) FROM training_start_decision") == [(0,)]

    tool = _boot_tool(monkeypatch)
    try:
        with tool.app_context():
            check()
    finally:
        _dispose(tool)


def test_populated_w1_w2_upgrade_preserves_legacy_checkins_and_targets(chain_url, monkeypatch):
    _upgrade_to(monkeypatch, "b7d2e9f4a1c3")
    owner = _sql(chain_url,
                 'INSERT INTO "user" (username, email, weight, goal_pace, referral_code) '
                 "VALUES ('w3-owner', 'w3-owner@example.invalid', 79, 'lose_slower', 'W3OWNER') RETURNING id")[0][0]
    _sql(chain_url, "INSERT INTO user_session (user_id, weight, target_calories) "
         "VALUES (:owner, 79, 2240)", owner=owner)
    _sql(chain_url,
         "INSERT INTO weekly_check_in (user_id, weight, yogunluk, beslenme_uyumu, "
         "idempotency_key, response_snapshot) VALUES "
         "(:owner, 80, 3, 4, 'legacy-key-001', '  original replay bytes  '), "
         "(:owner, 79, NULL, NULL, NULL, NULL)", owner=owner)
    before = _snapshot(chain_url, ("user", "user_session", "weekly_check_in"))

    result = _release_prepare(monkeypatch)
    assert result.exit_code == 0, result.output
    assert _versions(chain_url) == [HEAD]
    assert _snapshot(chain_url, like=before) == before
    assert _sql(chain_url, "SELECT nutrition_adherence_v2, review_status "
                           "FROM weekly_check_in ORDER BY id") == [(None, None), (None, None)]


def test_pd6_preserves_both_pd5_adherence_scales(chain_url, monkeypatch):
    _upgrade_to(monkeypatch, "c8e1f3a5b702")
    owner = _sql(chain_url,
                 'INSERT INTO "user" (username, email) VALUES (:name, :email) RETURNING id',
                 name="pd6_migration", email="pd6-migration@example.com")[0][0]
    _sql(chain_url,
         "INSERT INTO weekly_check_in (user_id, weight, yogunluk, beslenme_uyumu, "
         "nutrition_adherence_v2) VALUES (:owner, 80, 3, 4, NULL), "
         "(:owner, 79, 3, NULL, 'partly'), (:owner, 78, 3, NULL, 'not_applicable')",
         owner=owner)
    select = ("SELECT id, weight, yogunluk, beslenme_uyumu, nutrition_adherence_v2 "
              "FROM weekly_check_in ORDER BY id")
    before = _sql(chain_url, select)
    _upgrade_to(monkeypatch, HEAD)
    assert _versions(chain_url) == [HEAD]
    assert _sql(chain_url, select) == before
    assert _sql(chain_url, "SELECT COUNT(*) FROM weekly_check_in "
                           "WHERE review_status IS NOT NULL")[0][0] == 0


@pytest.mark.parametrize("review_exists", [False, True], ids=["pd5", "pd6"])
def test_w3_downgrade_refuses_to_discard_recorded_data(chain_url, monkeypatch, review_exists):
    from flask_migrate import downgrade

    _upgrade_to(monkeypatch, HEAD)
    owner = _sql(chain_url,
                 'INSERT INTO "user" (username, email) VALUES (:name, :email) RETURNING id',
                 name="downgrade_owner", email="downgrade@example.invalid")[0][0]
    row_id = _sql(chain_url, "INSERT INTO weekly_check_in "
                  "(user_id, weight, yogunluk, nutrition_adherence_v2) "
                  "VALUES (:owner, 80, 3, 'partly') RETURNING id", owner=owner)[0][0]
    if review_exists:
        _sql(chain_url, "UPDATE weekly_check_in SET review_status = 'unavailable', "
             "review_updated_at = now(), review_failure = 'authorization' WHERE id = :id",
             id=row_id)
    before = _snapshot(chain_url, ("weekly_check_in",))

    target = "c8e1f3a5b702" if review_exists else "b7d2e9f4a1c3"
    tool = _boot_tool(monkeypatch)
    try:
        with tool.app_context(), pytest.raises(SystemExit) as stopped:
            downgrade(revision=target)
    finally:
        _dispose(tool)
    assert stopped.value.code == 1
    assert _versions(chain_url) == [HEAD]
    assert _snapshot(chain_url, ("weekly_check_in",)) == before


def test_production_s_legacy_activity_clap_blocks_deleting_its_users_before_and_after(
        chain_url, monkeypatch):
    """P2 finding from the production readback, characterized at the SQL level.

    ``activity_clap`` is the only table whose foreign key to ``user`` is not
    CASCADE/SET NULL, and its ``activity_id`` key is NO ACTION too. A raw
    delete of the clapping user, or of a clapped activity's owner or that
    owner's activities, fails with 23503. The chain neither causes nor changes
    this: same result at the live head and at the release head. Users without
    claps are unaffected. The schema is deliberately left as is: account
    deletion (``_purge_user``) and the F01 O2-B workout erasure remove the
    referencing claps first, in application code
    (``app/services/legacy_activity_clap.py``, ``docs/LEGACY_ACTIVITY_CLAP.md``,
    tested in ``test_account_deletion_pg`` and ``test_health_erasure_pg``), so
    only deletes made outside the application still hit 23503."""
    def accounts():
        made = {}
        for name in ("clap_owner", "clapper", "no_clap"):
            made[name] = _sql(chain_url,
                              'INSERT INTO "user" (username, email, cognito_sub) '
                              "VALUES (:n, :e, :s) RETURNING id",
                              n=name + str(len(_sql(chain_url, 'SELECT id FROM "user"'))),
                              e=f"{name}-{time.monotonic_ns()}@example.com",
                              s=f"sub-{name}-{time.monotonic_ns()}")[0][0]
        for owner in (made["clap_owner"], made["no_clap"]):
            _sql(chain_url, "INSERT INTO activity (user_id, activity_type, content, \"timestamp\") "
                            "VALUES (:u, 'workout', 'synthetic', now())", u=owner)
        activity = _sql(chain_url, "SELECT id FROM activity WHERE user_id = :u",
                        u=made["clap_owner"])[0][0]
        _sql(chain_url, "INSERT INTO activity_clap (activity_id, user_id) VALUES (:a, :u)",
             a=activity, u=made["clapper"])
        return made

    def delete(user_id):
        return _pgcode(lambda: _sql(chain_url, 'DELETE FROM "user" WHERE id = :u', u=user_id))

    _production_live_head(monkeypatch, chain_url)
    for revision in (LIVE_HEAD, HEAD):
        if revision == HEAD:
            assert _release_prepare(monkeypatch).exit_code == 0
        assert _versions(chain_url) == [revision]
        made = accounts()
        assert delete(made["clapper"]) == "23503", revision
        assert delete(made["clap_owner"]) == "23503", revision
        assert delete(made["no_clap"]) is None, revision
        # The F01 O2-B erasure ("workouts" category) deletes the owner's
        # activity rows; for the clapped activity's owner that fails the same way.
        assert _pgcode(lambda: _sql(chain_url, "DELETE FROM activity WHERE user_id = :u",
                                    u=made["clap_owner"])) == "23503", revision
        assert _sql(chain_url, 'SELECT count(*) FROM "user" WHERE id IN (:a, :b)',
                    a=made["clapper"], b=made["clap_owner"])[0][0] == 2


# ── 3. failure mid-chain is atomic; the rerun completes ─────────────────────

def _start(fn):
    outcome = {}

    def _target():
        started = time.monotonic()
        try:
            outcome["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            outcome["error"] = exc
        outcome["elapsed"] = time.monotonic() - started

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    return thread, outcome


def _observe_chain_waiting_on_meal_log(url, thread, seconds=30):
    """Poll pg_locks while the release step runs: a session waiting for
    meal_log that already holds ai_allowance_bucket (d8f1's ALTER)."""
    seen = {"meal_log_wait": False, "holds_bucket_lock": False}
    engine = _engine(url)
    deadline = time.monotonic() + seconds
    try:
        with engine.connect() as connection:
            while thread.is_alive() and time.monotonic() < deadline:
                pids = connection.execute(sa.text(
                    "SELECT pid FROM pg_catalog.pg_locks WHERE NOT granted "
                    "AND relation = 'public.meal_log'::regclass")).scalars().all()
                for pid in pids:
                    seen["meal_log_wait"] = True
                    held = connection.execute(sa.text(
                        "SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = :p AND granted "
                        "AND relation = 'public.ai_allowance_bucket'::regclass"),
                        {"p": pid}).scalar()
                    seen["holds_bucket_lock"] = seen["holds_bucket_lock"] or held > 0
                if seen["meal_log_wait"]:
                    break
                connection.rollback()
                time.sleep(0.05)
    finally:
        engine.dispose()
    return seen


def test_a_lock_on_the_third_migration_rolls_back_the_whole_chain_then_rerun_completes(
        chain_url, monkeypatch, trees):
    _production_live_head(monkeypatch, chain_url)
    _seed(chain_url)
    before = _snapshot(chain_url)
    # Long enough to observe the wait from here; still a bounded abort.
    monkeypatch.setenv("FITX_MIGRATION_LOCK_TIMEOUT_MS", "4000")

    # A serving-revision write transaction left open on meal_log: e1a5f0c3d2b4
    # needs ACCESS EXCLUSIVE there for ADD COLUMN, after d8f1/f01c already ran.
    blocker_engine = sa.create_engine(chain_url)
    blocker = blocker_engine.connect()
    blocker.execute(sa.text("UPDATE meal_log SET id = id WHERE false"))
    try:
        thread, outcome = _start(lambda: _release_prepare(monkeypatch))
        waited = _observe_chain_waiting_on_meal_log(chain_url, thread)
        thread.join(90)
        if thread.is_alive():
            blocker.rollback()
            thread.join(30)
            pytest.fail("release-prepare waited on the lock with no bound")
        result = outcome.get("result")
        failed = outcome.get("error") is not None or (result is not None and result.exit_code != 0)
        assert failed, outcome
        assert outcome["elapsed"] < 60
        # The failure is the third migration's lock wait, in the SAME
        # transaction that had already run d8f1a3c5e7b9 (it still holds its
        # lock on ai_allowance_bucket while it waits on meal_log).
        assert waited == {"meal_log_wait": True, "holds_bucket_lock": True}, waited
    finally:
        blocker.rollback()
        blocker.close()
        blocker_engine.dispose()

    # ONE transaction: the two migrations that had already run are gone too.
    assert _versions(chain_url) == [LIVE_HEAD]
    assert not any(_has_tables(chain_url, NEW_TABLES).values())
    definition, _ = _bucket_scope(chain_url)
    assert "LAUNCH_FREE" not in definition
    assert _snapshot(chain_url) == before

    # The previous writer is still restartable (no post-migration evidence).
    with monkeypatch.context() as scoped:
        scoped.setattr("app.schema_safety.migrations_directory",
                       lambda app: str(trees["previous_dir"]))
        scoped.delenv("FITX_SKIP_DB_INIT", raising=False)
        scoped.setenv("FITX_STARTUP_MODE", "read-only")
        # This process runs the candidate's code. Its key check reads a column
        # the previous build neither has nor selects (d4b7e19c5a26).
        scoped.setattr("app.services.mobile_auth.validate_derivation_key_readiness",
                       lambda: None)
        from app import create_app
        _dispose(create_app())

    monkeypatch.delenv("FITX_MIGRATION_LOCK_TIMEOUT_MS", raising=False)
    result = _release_prepare(monkeypatch)
    assert result.exit_code == 0, result.output
    assert _versions(chain_url) == [HEAD]
    assert _snapshot(chain_url, like=before) == before
    _verify_head_fence(chain_url)


# ── 4. the existing forward-recovery gate with the complete source delta ────

class _GateOps:
    def __init__(self, payload, trees):
        self.payload, self.trees = payload, trees

    def schema_heads(self, image_id, revision, timeout):
        assert image_id == "sha256:" + "c" * 64 and revision == CAND_SHA
        return self.payload

    def source_migration_revisions(self, which, timeout):
        return self.trees[which]


def _gate(payload, trees):
    transaction = tx.Transaction(_GateOps(payload, trees), deploy_sha=CAND_SHA,
                                 previous_commit=PREV_SHA,
                                 public_health_url="https://fitx.example/health",
                                 log=lambda message: None, mode="forward-recovery")
    transaction.candidate_image_id = "sha256:" + "c" * 64
    transaction._recovery_schema_gate(transaction._step_deadline("capability_admission"))


def _schema_heads(monkeypatch):
    import json
    tool = _boot_tool(monkeypatch)
    try:
        result = tool.test_cli_runner().invoke(args=["schema-heads"])
    finally:
        _dispose(tool)
    lines = [line for line in result.output.splitlines()
             if line.startswith(tx.SCHEMA_HEADS_PREFIX)]
    assert result.exit_code == 0 and len(lines) == 1, result.output
    return json.loads(lines[0][len(tx.SCHEMA_HEADS_PREFIX):])


@pytest.mark.parametrize("revision,admitted", [
    (LIVE_HEAD, False), (CHAIN[0], True), (CHAIN[2], True), (HEAD, True),
])
def test_forward_recovery_gate_admits_exactly_the_post_migration_states(
        chain_url, monkeypatch, trees, revision, admitted):
    _upgrade_to(monkeypatch, revision)
    payload = _schema_heads(monkeypatch)
    assert payload["current"] == [revision]
    if admitted:
        _gate(payload, trees)
    else:
        with pytest.raises(tx.StepFailed):
            _gate(payload, trees)


def test_after_the_chain_only_the_candidate_boots(chain_url, monkeypatch, trees):
    from app.schema_safety import SchemaNotReady
    _production_live_head(monkeypatch, chain_url)
    _seed(chain_url)
    assert _release_prepare(monkeypatch).exit_code == 0
    with monkeypatch.context() as scoped:
        scoped.setattr("app.schema_safety.migrations_directory",
                       lambda app: str(trees["previous_dir"]))
        scoped.delenv("FITX_SKIP_DB_INIT", raising=False)
        scoped.setenv("FITX_STARTUP_MODE", "read-only")
        from app import create_app
        with pytest.raises(SchemaNotReady) as refused:
            create_app()
    assert refused.value.reason == "unknown_revision"
    monkeypatch.delenv("FITX_SKIP_DB_INIT", raising=False)
    monkeypatch.setenv("FITX_STARTUP_MODE", "read-only")
    from app import create_app
    candidate = create_app()
    try:
        assert candidate.test_client().get("/health").status_code == 200
    finally:
        _dispose(candidate)


# ── 5. rollback boundary: no downgrade once O2-B evidence exists ────────────

EVIDENCE = {
    "legal_hold": ("INSERT INTO health_legal_hold (owner_id, categories, matter_ref, created_at, "
                   "review_at) VALUES (:u, '[\"workouts\"]', 'r6-synthetic', now(), "
                   "now() + interval '30 days')"),
    "erasure": ("INSERT INTO health_erasure (owner_id, generation, requested_at) "
                "VALUES (:u, 1, now())"),
}


@pytest.mark.parametrize("evidence", sorted(EVIDENCE))
def test_downgrade_refuses_once_erasure_or_legal_hold_evidence_exists(
        chain_url, monkeypatch, evidence):
    import importlib.util

    import flask_migrate
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    _production_live_head(monkeypatch, chain_url)
    ids = _seed(chain_url)
    assert _release_prepare(monkeypatch).exit_code == 0
    _sql(chain_url, EVIDENCE[evidence], u=ids["r6_rich"])

    # The migration itself refuses (asserted directly; Flask-Migrate's own log
    # goes to the handler alembic.ini installs, not to pytest's caplog).
    path = ROOT / "migrations" / "versions" / "f01e2a5e0002_health_withdrawal_erasure.py"
    spec = importlib.util.spec_from_file_location("_r6_chain_o2b_down", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = _engine(chain_url)
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                with Operations.context(MigrationContext.configure(connection)):
                    with pytest.raises(RuntimeError, match="refuses to erase consent or erasure evidence"):
                        module.downgrade()
            finally:
                transaction.rollback()
    finally:
        engine.dispose()

    # The operator path (`flask db downgrade`) exits 1 and changes nothing.
    tool = _boot_tool(monkeypatch)
    try:
        with tool.app_context():
            with pytest.raises(SystemExit) as stopped:
                flask_migrate.downgrade(revision=LIVE_HEAD)
    finally:
        _dispose(tool)
    assert stopped.value.code == 1
    assert _versions(chain_url) == [HEAD]
    assert all(_has_tables(chain_url, NEW_TABLES).values())
    _verify_head_fence(chain_url)


# ── 6. retired C1 stamp (c1a9b7e5d301, reverted by R1) ──────────────────────

RETIRED_C1 = "c1a9b7e5d301"
C1_REVISION = "19cb998acd2f"
C1_HISTORY = ("nutrition_plan_edit_operation", "nutrition_plan_mutation_record")
OPT_IN_ENV = "FITX_RECONCILE_RETIRED_REVISION"


def _retired_c1_database(monkeypatch, url):
    """What the reverted C1 left behind: the real chain to the shared parent
    ``ad17de1e0001``, C1's schema and history (byte-identical schema code, now
    in ``C1_REVISION``), stamped ``c1a9b7e5d301``, no ``private_exercise``, and one
    plan row an R1-era writer inserted later (``lineage_id IS NULL``)."""
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    _upgrade_to(monkeypatch, "ad17de1e0001")
    module = ScriptDirectory(str(ROOT / "migrations")).get_revision(C1_REVISION).module
    engine = _engine(url)
    try:
        with engine.begin() as connection:
            owner = connection.execute(sa.text(
                'INSERT INTO "user" (username, email, cognito_sub, referral_code) '
                "VALUES ('c1a9_owner', 'c1a9_owner@example.com', 'sub-c1a9', 'C1A9HIST') "
                "RETURNING id")).scalar()
            connection.execute(sa.text(
                "INSERT INTO nutrition_plan (user_id, plan_data, created_at) "
                "VALUES (:u, :p, now())"), {"u": owner, "p": ' {"exact": "bytes"} '})
            with Operations.context(MigrationContext.configure(connection)):
                module.upgrade()
            connection.execute(sa.text(
                "INSERT INTO nutrition_plan_mutation_record (public_id, user_id, "
                "plan_lineage_id, idempotency_key, command_fingerprint, operation_kind, "
                "before_version, after_version, before_snapshot, after_snapshot, created_at) "
                "VALUES ('c1a9-pub', :u, 'c1a9-lineage', 'c1a9-key', :f, 'mutation', 0, 1, "
                "'before', 'after', now())"), {"u": owner, "f": "f" * 64})
            # A later writer that predates C1 inserts its original column set.
            connection.execute(sa.text(
                "INSERT INTO nutrition_plan (user_id, plan_data, created_at) "
                "VALUES (:u, 'r1-era writer', now())"), {"u": owner})
            connection.execute(sa.text("UPDATE alembic_version SET version_num = :r"),
                               {"r": RETIRED_C1})
    finally:
        engine.dispose()
    assert _versions(url) == [RETIRED_C1]
    assert _has_tables(url, ["private_exercise"]) == {"private_exercise": False}


def _plans(url):
    return _sql(url, "SELECT id, user_id, plan_data, created_at, score, lineage_id, "
                     "mutation_version FROM nutrition_plan ORDER BY id")


def _guard_spy(monkeypatch):
    """Record what the env.py guard returned or raised (it is imported per run)."""
    from app import retired_revisions
    real, seen = retired_revisions.guard, []

    def spy(*args, **kwargs):
        try:
            result = real(*args, **kwargs)
        except retired_revisions.RetiredRevisionStamp as exc:
            seen.append(exc)
            raise
        seen.append(result)
        return result

    monkeypatch.setattr(retired_revisions, "guard", spy)
    return seen


def _migrate_command(monkeypatch, command, **kwargs):
    import flask_migrate
    tool = _boot_tool(monkeypatch)
    try:
        with tool.app_context():
            getattr(flask_migrate, command)(**kwargs)
    finally:
        _dispose(tool)


def _assert_untouched(url, plans, history):
    assert _versions(url) == [RETIRED_C1]
    assert _has_tables(url, ["private_exercise"]) == {"private_exercise": False}
    assert _plans(url) == plans and _snapshot(url, C1_HISTORY) == history


def test_retired_c1_stamp_is_refused_before_any_migration(chain_url, monkeypatch):
    monkeypatch.delenv(OPT_IN_ENV, raising=False)
    _retired_c1_database(monkeypatch, chain_url)
    plans, history = _plans(chain_url), _snapshot(chain_url, C1_HISTORY)
    seen = _guard_spy(monkeypatch)
    with pytest.raises(SystemExit):
        _upgrade_to(monkeypatch, "head")
    result = _release_prepare(monkeypatch)
    assert result.exit_code != 0, result.output
    # The guard itself refused (not Alembic's own unknown-revision error).
    assert seen and all(
        f"{OPT_IN_ENV}={RETIRED_C1}" in str(item) and "Nothing was migrated" in str(item)
        for item in seen), seen
    _assert_untouched(chain_url, plans, history)


def test_retired_c1_stamp_reconciles_only_on_explicit_verified_opt_in(chain_url, monkeypatch):
    _retired_c1_database(monkeypatch, chain_url)
    plans, history = _plans(chain_url), _snapshot(chain_url, C1_HISTORY)
    assert [row[5] is None for row in plans] == [False, True]
    monkeypatch.setenv(OPT_IN_ENV, RETIRED_C1)
    seen = _guard_spy(monkeypatch)
    result = _release_prepare(monkeypatch)
    assert result.exit_code == 0, result.output
    assert seen[0] == (RETIRED_C1, "ad17de1e0001")
    assert _versions(chain_url) == [HEAD]
    # private_exercise is created by e5b27aa4101c. C1 history and every plan
    # column are unchanged; only the R1-era row's NULL lineage is backfilled.
    assert _has_tables(chain_url, ["private_exercise"]) == {"private_exercise": True}
    assert _snapshot(chain_url, C1_HISTORY) == history
    after = _plans(chain_url)
    assert after[0] == plans[0]
    assert after[1][:5] == plans[1][:5] and after[1][6] == plans[1][6]
    assert after[1][5] is not None and len(after[1][5]) >= 32
    rerun = _release_prepare(monkeypatch)
    assert rerun.exit_code == 0, rerun.output
    assert _versions(chain_url) == [HEAD] and _plans(chain_url) == after


def test_retired_c1_reconciliation_commits_with_the_chain_or_not_at_all(chain_url, monkeypatch):
    _retired_c1_database(monkeypatch, chain_url)
    # A drifted private_exercise makes e5b27aa4101c refuse AFTER the pointer
    # move; the one migration transaction must roll the move back too.
    _sql(chain_url, "CREATE TABLE private_exercise (exercise_id VARCHAR(64) PRIMARY KEY)")
    plans, history = _plans(chain_url), _snapshot(chain_url, C1_HISTORY)
    monkeypatch.setenv(OPT_IN_ENV, RETIRED_C1)
    seen = _guard_spy(monkeypatch)
    result = _release_prepare(monkeypatch)
    assert result.exit_code != 0, result.output
    assert seen[0] == (RETIRED_C1, "ad17de1e0001")  # the pointer did move first
    assert _versions(chain_url) == [RETIRED_C1]
    assert _plans(chain_url) == plans and _snapshot(chain_url, C1_HISTORY) == history


@pytest.mark.parametrize("command, kwargs", [
    ("stamp", {"revision": "head"}),
    ("current", {}),
    ("upgrade", {"revision": "e5b27aa4101c"}),
    ("upgrade", {"revision": "19cb998acd2f"}),
])
def test_retired_c1_opt_in_refuses_stamp_current_and_partial_upgrade(
        chain_url, monkeypatch, command, kwargs):
    _retired_c1_database(monkeypatch, chain_url)
    plans, history = _plans(chain_url), _snapshot(chain_url, C1_HISTORY)
    monkeypatch.setenv(OPT_IN_ENV, RETIRED_C1)
    with pytest.raises(SystemExit):
        _migrate_command(monkeypatch, command, **kwargs)
    _assert_untouched(chain_url, plans, history)


def test_retention_and_allowance_upgrade_baselines_only_active_plan(chain_url, monkeypatch):
    import json
    from datetime import datetime, timedelta

    from app.services.training_generation.response_validator import WEEKDAYS
    from app.timeutil import APP_TZ, audit_clock

    _upgrade_to(monkeypatch, "e6a4b91d702c")
    owner = _sql(chain_url,
                 'INSERT INTO "user" (username, email) VALUES (:name, :email) RETURNING id',
                 name="retention_migration", email="retention-migration@example.invalid")[0][0]
    program = json.dumps({"program": [
        {"gun": day, "tip": "antrenman" if index == 0 else "dinlenme"}
        for index, day in enumerate(WEEKDAYS)
    ]})
    _sql(chain_url, "INSERT INTO training_plan "
         "(user_id, plan_data, created_at, lineage_id, mutation_version) VALUES "
         "(:owner, 'legacy broken data', '2026-10-01', 'retention-old', 0), "
         "(:owner, :document, '2026-10-02', 'retention-active', 1)",
         owner=owner, document=program)
    _sql(chain_url, "INSERT INTO weekly_check_in "
         "(user_id, weight, yogunluk, nutrition_adherence_v2) "
         "VALUES (:owner, 80, 3, 'partly')", owner=owner)
    legacy = _snapshot(chain_url, ("training_plan", "weekly_check_in"))
    now = datetime(2026, 11, 28, 23, 59, tzinfo=APP_TZ)
    with audit_clock(now):
        _upgrade_to(monkeypatch, HEAD)
    assert _versions(chain_url) == [HEAD]
    assert _snapshot(chain_url, like=legacy) == legacy
    assert _sql(chain_url, "SELECT effective_date, lineage_id, schedule "
                           "FROM workout_schedule_coverage") == [
        (now.date() + timedelta(days=1), "retention-active",
         ["antrenman", *["dinlenme"] * 6])]
    assert _sql(chain_url, "SELECT count(*) FROM weekly_review_admission") == [(0,)]
    assert _sql(chain_url, "SELECT count(*) FROM weekly_check_in "
                           "WHERE review_admission_week IS NOT NULL "
                           "OR review_status IS NOT NULL") == [(0,)]
