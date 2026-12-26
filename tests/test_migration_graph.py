import importlib.util

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
import ast
from pathlib import Path

from app.models import MealLog


def _literal_assignment(tree, name):
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
                return ast.literal_eval(node.value)
    return None


def test_alembic_migrations_have_single_head():
    revisions = {}
    down_revisions = set()
    parents = {}
    versions_dir = Path(__file__).resolve().parents[1] / "migrations" / "versions"

    for path in versions_dir.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        revision = _literal_assignment(tree, "revision")
        down_revision = _literal_assignment(tree, "down_revision")
        assert revision, f"{path.name} is missing revision"
        revisions[revision] = path.name
        parents[revision] = down_revision
        if isinstance(down_revision, (tuple, list)):
            down_revisions.update(item for item in down_revision if item)
        elif down_revision:
            down_revisions.add(down_revision)

    heads = sorted(set(revisions) - down_revisions)

    # LP-11's deleted-identity tombstone follows Check-in's submission key.
    # MON-02-BE-03A stacks its ledger on the #436 Apple foundation.
    # D1 consent follows dispatch recovery; BE-03B-01B follows D1.
    # BE-03B-A1's physical-attempt evidence follows BE-03B-01B.
    # BE-03B-A2-A1's expiry compensation follows BE-03B-A1.
    # PRIV-K6-B1 adds the completion-day claim on top of BE-03B-A2-A1.
    # The K6 rollback gate's completion-authority fence follows the claim.
    # MON-02-BE-02's empty Apple notification/reconciliation tables follow the fence.
    # LAUNCH-FREE-BE-01 widens the bucket scope CHECK on the physical budget.
    # FATSECRET-RETENTION-PHASE1 adds provider provenance on top of F01.
    # G4 (#530) records independent cardio-session outcomes after C1.
    # Product analytics v2 consent/outbox/erasure tables follow PD6; retention + PD6 allowance follow analytics.
    assert heads == ["d4b7e19c5a26"]
    # Mobile session proven generation follows the V12-10 split preference.
    assert parents[heads[0]] == "8cd4850fe042"
    # V12-10 workout split preference follows FD-4.
    assert parents["8cd4850fe042"] == "b4e32c7d9a61"
    # FD-4 Support health-consent version follows the Support store.
    assert parents["b4e32c7d9a61"] == "61e59cfd56b0"
    # Support MVP in-app message store (#547 FD-S2) follows the analytics
    # restore fence.
    assert parents["61e59cfd56b0"] == "7c22e53a6fbc"
    # Analytics restore fence control record (#547 c7351386168) follows the
    # first-party analytics event store + access audit (#547 c7284587020),
    # which follows the Model L subject lifecycle.
    assert parents["7c22e53a6fbc"] == "d879a3276c53"
    assert parents["d879a3276c53"] == "c4f8a2d61e93"
    # Model L subject lifecycle (final authority binding S2) follows the Model L
    # owner objection/notice state, which follows retention (inactive, founder-approved).
    assert parents["c4f8a2d61e93"] == "47742cf2ff11"
    assert parents["47742cf2ff11"] == "f14209ba73c6"
    assert parents["f14209ba73c6"] == "6e25ecb68c09"
    assert parents["6e25ecb68c09"] == "e6a4b91d702c"
    assert parents["e6a4b91d702c"] == "c8e1f3a5b702"
    assert parents["c8e1f3a5b702"] == "b7d2e9f4a1c3"
    assert parents["b7d2e9f4a1c3"] == "a7d3c9e1f2b4"
    assert parents["a7d3c9e1f2b4"] == "5cc5aa7e47ba"


def test_pr4_canonical_exercise_authority_adds_no_migration():
    """The exercise catalog is bundled data, not a table.

    Sprint 11 PR4 makes a server-owned catalog the single authority on exercise
    identity and stores nothing new: no exercise table, no ``exercise_id``
    column on ``WorkoutLog``, no backfill of historical rows. Identity lives in
    the reviewed, version-controlled JSON asset and inside the plan document
    that already existed. That is what makes the whole PR deployable with an
    unchanged Alembic graph — and it is a claim worth failing on rather than
    a sentence in a document, because "we added one small table" is exactly
    how a no-migration PR stops being one.
    """
    versions_dir = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    revision_files = sorted(path.name for path in versions_dir.glob("*.py"))

    # The literal is the tripwire that makes "we added one small table" fail
    # here first. 39 = the integrated origin/main baseline; 40 = plus Mobile
    # Training PR5's f5a6b7c8d9e0, which adds COLUMNS to the existing
    # workout_session table and no new table; 41 = plus the F1 credential epoch,
    # one COLUMN on the existing user table; 42 = plus F7's Coach-message
    # composite index; 43 = Check-in submission integrity; 44 = LP-11's
    # deleted-identity tombstone table. Sprint 11 PR4 still contributes none
    # of them, which is the claim this test guards.
    # TI-01A adds two nullable columns on workout_session, no catalog table.
    # LP18-B0 adds replacement authority; B1 adds generation recovery only.
    # MON-02-BE-01 adds isolated Apple tables, no exercise catalog schema.
    # MON-02-BE-03A adds the AI allowance ledger, no exercise catalog schema.
    # BE-03B-01A adds a nullable dispatch marker, no catalog schema.
    # D1 adds consent authority; BE-03B-01B adds its separate allowance binding.
    # BE-03B-A1 adds one nullable attempt-evidence column, no catalog schema.
    # BE-03B-A2-A1 adds expiry-compensation tables, no catalog schema.
    # PRIV-K6-B1 adds the workout-completion day claim, no catalog schema.
    # The K6 rollback gate adds the completion fence, no catalog schema.
    # MON-02-BE-02 adds Apple notification/reconciliation tables, no catalog schema.
    # LAUNCH-FREE-BE-01 widens the allowance bucket scope CHECK, no catalog schema.
    # FATSECRET-RETENTION-PHASE1 adds nullable meal_log/custom_meal_item
    # provenance columns and the retained-total table, no catalog schema.
    # The account-deletion destruction record adds one table, no catalog schema.
    # Private exercise registration adds its own owner-private table; C1 adds
    # Nutrition lineage and a separate edit journal, no exercise schema.
    # G4 adds the cardio-session outcome table, no exercise schema.
    # PD1 adds the nullable user.goal_pace column, no exercise schema.
    # PD2 adds the training-start decision table, no exercise schema.
    # PD5 and PD6 expand weekly check-ins.
    # Product analytics v2 adds consent/outbox/erasure tables, no exercise schema.
    # Retention + PD6 allowance adds completion-day/schedule-coverage/admission tables, no exercise schema.
    # Model L adds the owner-keyed analytics preference table, no exercise schema.
    # The analytics restore fence adds one control table, no exercise schema.
    # The Support store adds three tables and FD-4 one Support column, no exercise schema.
    # V12-10 adds two nullable split-preference columns, no exercise schema.
    assert len(revision_files) == 83
    assert [name for name in revision_files if "exercise" in name] == [
        "e2f3a4b5c6d7_persistent_exercise_notes.py",
        "e5b27aa4101c_owner_private_exercises.py",
    ]

    catalog_path = (
        Path(__file__).resolve().parents[1]
        / "app" / "services" / "training_assets" / "exercises.json"
    )
    assert catalog_path.is_file()

    from app.models import WorkoutLog

    assert "exercise_id" not in WorkoutLog.__table__.columns


def test_meal_idempotency_fingerprint_migration_round_trips_only_nullable_column(
        tmp_path):
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "d8e9f0a1b2c3_add_meal_log_idempotency_fingerprint.py"
    )
    spec = importlib.util.spec_from_file_location(
        "meal_idempotency_fingerprint_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'fingerprint.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("""
            CREATE TABLE meal_log (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                idempotency_key VARCHAR(64),
                CONSTRAINT uq_meal_log_user_idempotency
                    UNIQUE (user_id, idempotency_key)
            )
        """))
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()

        columns = {c["name"]: c for c in sa.inspect(connection).get_columns("meal_log")}
        assert columns["idempotency_fingerprint"]["nullable"] is True
        assert columns["idempotency_fingerprint"]["type"].length == 64
        assert {
            tuple(constraint["column_names"])
            for constraint in sa.inspect(connection).get_unique_constraints("meal_log")
        } == {("user_id", "idempotency_key")}
        assert sa.inspect(connection).get_indexes("meal_log") == []

        with Operations.context(context):
            migration.downgrade()
        assert "idempotency_fingerprint" not in {
            c["name"] for c in sa.inspect(connection).get_columns("meal_log")
        }

        with Operations.context(context):
            migration.upgrade()
        assert "idempotency_fingerprint" in {
            c["name"] for c in sa.inspect(connection).get_columns("meal_log")
        }


def _meal_photo_cleanup_migration():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "e4f5a6b7c8d9_add_meal_photo_cleanup.py"
    )
    spec = importlib.util.spec_from_file_location(
        "meal_photo_cleanup_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_meal_photo_cleanup_migration_round_trips_and_is_reversible(tmp_path):
    """Sprint 13 PR4 remediation: the one table F14 durability needs.

    Chained on the ACTUAL head at the time (d3e4f5a6b7c8), not the older
    Sprint 13 head. The uniqueness is on `photo_key` rather than
    (user_id, entry_id) on purpose: SQLite may reuse a rowid once the highest
    row is deleted, so an entry-id key could later reject a legitimate second
    cleanup intent. Meal photo keys carry a uuid4 and are never shared.
    """
    migration = _meal_photo_cleanup_migration()
    assert migration.revision == "e4f5a6b7c8d9"
    assert migration.down_revision == "d3e4f5a6b7c8"

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'meal-photo-cleanup.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text(
            "CREATE TABLE user (id INTEGER PRIMARY KEY, username VARCHAR(80))"))
        context = MigrationContext.configure(connection)

        with Operations.context(context):
            migration.upgrade()

        inspector = sa.inspect(connection)
        columns = {c["name"]: c for c in inspector.get_columns("meal_photo_cleanup")}
        assert set(columns) == {
            "id", "user_id", "entry_id", "photo_key", "entry_revision",
            "diary_date", "created_at"}
        for name in ("user_id", "entry_id", "photo_key", "entry_revision",
                     "diary_date", "created_at"):
            assert columns[name]["nullable"] is False, name
        assert columns["photo_key"]["type"].length == 300

        uniques = {
            tuple(uc["column_names"])
            for uc in inspector.get_unique_constraints("meal_photo_cleanup")
        }
        assert ("photo_key",) in uniques
        indexes = {ix["name"] for ix in inspector.get_indexes("meal_photo_cleanup")}
        assert "ix_meal_photo_cleanup_owner_entry" in indexes

        # entry_id names a meal_log row that the same transaction deletes, so it
        # must NOT be a foreign key.
        assert [
            fk["referred_table"]
            for fk in inspector.get_foreign_keys("meal_photo_cleanup")
        ] == ["user"]

        with Operations.context(context):
            migration.downgrade()
        assert not sa.inspect(connection).has_table("meal_photo_cleanup")

        with Operations.context(context):
            migration.upgrade()
        assert sa.inspect(connection).has_table("meal_photo_cleanup")


def test_meal_photo_cleanup_migration_accepts_a_create_all_built_schema(tmp_path):
    """The boot path may run ``db.create_all()`` first; verify, do not re-create."""
    from app.models import MealPhotoCleanup

    migration = _meal_photo_cleanup_migration()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'cleanup-created.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text(
            "CREATE TABLE user (id INTEGER PRIMARY KEY, username VARCHAR(80))"))
        MealPhotoCleanup.__table__.create(connection)
        context = MigrationContext.configure(connection)

        with Operations.context(context):
            migration.upgrade()

        names = [c["name"] for c in sa.inspect(connection).get_columns(
            "meal_photo_cleanup")]
        assert names.count("photo_key") == 1


def test_meal_photo_cleanup_migration_refuses_an_incompatible_table(tmp_path):
    """Fail closed: a same-named table of another shape is not an upgrade."""
    migration = _meal_photo_cleanup_migration()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'cleanup-broken.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text(
            "CREATE TABLE meal_photo_cleanup (id INTEGER PRIMARY KEY)"))
        context = MigrationContext.configure(connection)

        with pytest.raises(RuntimeError):
            with Operations.context(context):
                migration.upgrade()


def test_meal_log_maps_nullable_idempotency_fingerprint_without_new_constraint():
    column = MealLog.__table__.columns["idempotency_fingerprint"]

    assert column.nullable is True
    assert column.type.length == 64
    assert {constraint.name for constraint in MealLog.__table__.constraints
            if isinstance(constraint, sa.UniqueConstraint)} == {
                "uq_meal_log_user_idempotency"
            }


def test_fingerprint_migration_accepts_fresh_model_created_schema(tmp_path):
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "d8e9f0a1b2c3_add_meal_log_idempotency_fingerprint.py"
    )
    spec = importlib.util.spec_from_file_location(
        "fresh_schema_fingerprint_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'fresh-schema.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("""
            CREATE TABLE meal_log (
                id INTEGER PRIMARY KEY,
                idempotency_fingerprint VARCHAR(64)
            )
        """))
        context = MigrationContext.configure(connection)

        with Operations.context(context):
            migration.upgrade()

        columns = [c["name"] for c in sa.inspect(connection).get_columns("meal_log")]
        assert columns.count("idempotency_fingerprint") == 1


def test_activity_trigger_revision_is_postgresql_guarded():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "bb22cc33dd44_activity_calorie_trigger.py"
    )
    source = migration_path.read_text(encoding="utf-8")

    assert source.count('op.get_bind().dialect.name != "postgresql"') == 2
    assert "CREATE OR REPLACE FUNCTION calc_activity_calories" in source
    assert "CREATE TRIGGER trg_calc_activity" in source
    assert "DROP TRIGGER IF EXISTS trg_calc_activity ON daily_activity" in source
    assert "DROP FUNCTION IF EXISTS calc_activity_calories()" in source


def _plan_history_migration():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "b3c4d5e6f7a8_add_plan_mutation_history.py"
    )
    spec = importlib.util.spec_from_file_location(
        "plan_mutation_history_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _deployed_plan_schema(connection):
    connection.execute(sa.text(
        "CREATE TABLE user (id INTEGER PRIMARY KEY, username VARCHAR(80))"))
    connection.execute(sa.text("""
        CREATE TABLE training_plan (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            plan_data TEXT NOT NULL,
            score FLOAT,
            created_at DATETIME
        )
    """))
    connection.execute(sa.text("INSERT INTO user (id, username) VALUES (1, 'a')"))
    connection.execute(sa.text("INSERT INTO user (id, username) VALUES (2, 'b')"))
    for plan_id, user_id in ((1, 1), (2, 2), (3, 2)):
        connection.execute(
            sa.text("INSERT INTO training_plan (id, user_id, plan_data) "
                    "VALUES (:i, :u, '{\"program\": []}')"),
            {"i": plan_id, "u": user_id},
        )


def test_plan_history_migration_round_trips_and_backfills_distinct_lineages(tmp_path):
    """upgrade → downgrade → upgrade against a deployed pre-column schema.

    The backfill must give every existing plan its OWN lineage. One shared
    constant would be far easier to write and would make two users' plans look
    like a single lineage, which is precisely how an undo could reach across
    them.
    """
    migration = _plan_history_migration()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'plan-history.db'}")

    with engine.begin() as connection:
        _deployed_plan_schema(connection)
        context = MigrationContext.configure(connection)

        with Operations.context(context):
            migration.upgrade()

        columns = {c["name"]: c for c in sa.inspect(connection).get_columns("training_plan")}
        assert columns["lineage_id"]["type"].length == 64
        assert columns["lineage_id"]["nullable"] is False
        assert columns["mutation_version"]["nullable"] is False
        plan_indexes = {ix["name"]: ix for ix in sa.inspect(connection).get_indexes(
            "training_plan")}
        assert plan_indexes["uq_training_plan_lineage_id"]["unique"]

        rows = connection.execute(sa.text(
            "SELECT lineage_id, mutation_version FROM training_plan")).fetchall()
        lineages = [row[0] for row in rows]
        assert len(set(lineages)) == 3
        assert all(lineage and len(lineage) >= 32 for lineage in lineages)
        # Existing plans are "version 0, never mutated" — not invented history.
        assert {row[1] for row in rows} == {0}
        assert connection.execute(
            sa.text("SELECT COUNT(*) FROM plan_mutation_record")).scalar() == 0

        journal = {c["name"] for c in sa.inspect(connection).get_columns(
            "plan_mutation_record")}
        assert {"public_id", "plan_lineage_id", "before_snapshot", "after_snapshot",
                "before_fingerprint", "after_fingerprint", "idempotency_key",
                "reverts_mutation_id", "outcome"} <= journal
        uniques = {
            tuple(uc["column_names"])
            for uc in sa.inspect(connection).get_unique_constraints(
                "plan_mutation_record")
        }
        assert ("user_id", "idempotency_key") in uniques
        assert ("reverts_mutation_id",) in uniques

        with Operations.context(context):
            migration.downgrade()
        remaining = {c["name"] for c in sa.inspect(connection).get_columns("training_plan")}
        assert "lineage_id" not in remaining and "mutation_version" not in remaining
        assert not sa.inspect(connection).has_table("plan_mutation_record")

        with Operations.context(context):
            migration.upgrade()
        assert sa.inspect(connection).has_table("plan_mutation_record")
        assert connection.execute(sa.text(
            "SELECT COUNT(DISTINCT lineage_id) FROM training_plan")).scalar() == 3


def test_plan_history_migration_accepts_a_create_all_built_schema(tmp_path):
    """The boot path runs ``db.create_all()`` first, so this revision routinely
    meets objects that already exist. It must verify rather than blow up — and
    must not blanket-skip, which would hide a half-built journal."""
    from app.models import PlanMutationRecord, TrainingPlan

    migration = _plan_history_migration()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'plan-created.db'}")

    with engine.begin() as connection:
        connection.execute(sa.text(
            "CREATE TABLE user (id INTEGER PRIMARY KEY, username VARCHAR(80))"))
        TrainingPlan.__table__.create(connection)
        PlanMutationRecord.__table__.create(connection)
        context = MigrationContext.configure(connection)

        with Operations.context(context):
            migration.upgrade()

        names = [c["name"] for c in sa.inspect(connection).get_columns("training_plan")]
        assert names.count("lineage_id") == 1
        assert names.count("mutation_version") == 1


def test_plan_history_migration_refuses_an_incompatible_journal(tmp_path):
    """Fail closed: a table that shares the name but not the shape must not be
    reported as a successful upgrade."""
    migration = _plan_history_migration()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'plan-broken.db'}")

    with engine.begin() as connection:
        _deployed_plan_schema(connection)
        connection.execute(sa.text(
            "CREATE TABLE plan_mutation_record (id INTEGER PRIMARY KEY)"))
        context = MigrationContext.configure(connection)

        with pytest.raises(RuntimeError):
            with Operations.context(context):
                migration.upgrade()


def test_meal_idempotency_migration_upgrades_deployed_pre_column_schema(tmp_path):
    """The additive migration must work when a deployed ledger lacks the column."""
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "bb88cc99dd00_add_meal_log_idempotency.py"
    )
    spec = importlib.util.spec_from_file_location("meal_idempotency_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'pre_column.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("""
            CREATE TABLE meal_log (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                ogun VARCHAR(100) NOT NULL,
                yemekler TEXT NOT NULL
            )
        """))
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()

        inspector = sa.inspect(connection)
        assert "idempotency_key" in {c["name"] for c in inspector.get_columns("meal_log")}
        assert any(
            constraint["name"] == "uq_meal_log_user_idempotency"
            for constraint in inspector.get_unique_constraints("meal_log")
        )


def _credential_epoch_migration():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "a6b7c8d9e0f1_add_user_credential_epoch.py"
    )
    spec = importlib.util.spec_from_file_location(
        "user_credential_epoch_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_credential_epoch_migration_backfills_existing_rows_without_a_default_pass(
        tmp_path):
    """F1: the login fence needs a value on every row that already exists.

    A NULL epoch would make the comparison in
    ``mobile_auth._assert_credential_unchanged`` meaningless for every account
    created before this revision, so the column is NOT NULL with a server
    default and the existing row must come back as 0 with no backfill step.
    """
    migration = _credential_epoch_migration()
    assert migration.revision == "a6b7c8d9e0f1"
    assert migration.down_revision == "f5a6b7c8d9e0"

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'credential-epoch.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text(
            'CREATE TABLE "user" (id INTEGER PRIMARY KEY, username VARCHAR(80))'))
        connection.execute(sa.text(
            'INSERT INTO "user" (id, username) VALUES (1, \'before\')'))
        context = MigrationContext.configure(connection)

        with Operations.context(context):
            migration.upgrade()

        columns = {
            c["name"]: c for c in sa.inspect(connection).get_columns("user")}
        assert columns["credential_epoch"]["nullable"] is False
        assert connection.execute(sa.text(
            'SELECT credential_epoch FROM "user" WHERE id = 1')).scalar() == 0

        # Re-running is a no-op: the boot path may have built the column with
        # db.create_all() before Alembic ever ran.
        with Operations.context(context):
            migration.upgrade()

        with Operations.context(context):
            migration.downgrade()
        assert "credential_epoch" not in {
            c["name"] for c in sa.inspect(connection).get_columns("user")}

        with Operations.context(context):
            migration.upgrade()
        assert connection.execute(sa.text(
            'SELECT credential_epoch FROM "user" WHERE id = 1')).scalar() == 0


def test_credential_epoch_model_and_migration_agree():
    from app.models import User

    column = User.__table__.c.credential_epoch
    assert column.nullable is False
    assert column.server_default.arg == "0"
    assert isinstance(column.type, sa.Integer)
