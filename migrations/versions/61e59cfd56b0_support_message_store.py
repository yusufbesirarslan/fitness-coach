"""First-party in-app support message store (Support MVP, INACTIVE).

Revision ID: 61e59cfd56b0
Revises: 7c22e53a6fbc

Founder disposition AXISAI-LAUNCH-SUPPORT-AND-FEEDBACK-IMPLEMENTATION-02
(FD-S2): Resend is not established as authorized for arbitrary support
content, so the native Help & feedback sheet submits to AxisAI's own backend
and PostgreSQL. ONE narrow expand-only revision on ``7c22e53a6fbc`` adding THREE
new, EMPTY tables:

* ``support_message``: one row per accepted submission. Owner FK CASCADE
  (erased with the account), owner-scoped idempotency (SHA-256 key digest),
  closed category/locale/status sets, a 1..2000 character message and a
  12-calendar-month deadline (``retain_until``) from receipt or the last
  substantive communication. Written and read ONLY by
  ``app.services.support_inbox``.
* ``support_legal_hold``: restricted evidence for one documented matter (no
  owner FK, survives account erasure, never blocks it).
* ``support_erasure_locator``: erased references plus an email digest for
  the mailbox sweep (no owner FK, deleted on completion).

Amended in place on 4 Dec 2026 (Support founder receipt 10, mandatory
corrections) while the revision had never run outside disposable CI
databases: same revision id, same parent, so the head and the #566/#567
lineage are unchanged. ``_verify`` refuses a database holding the earlier
shape (fails closed instead of stamping it).

Nothing is backfilled and no existing table, column, index or CHECK changes.
The route stays OFF (``FITX_SUPPORT_MESSAGES_ENABLED`` default 0 -> 404).

Downgrade refuses to drop the tables while any holds rows (customer
correspondence, legal evidence or an open mailbox erasure).
"""

import sqlalchemy as sa
from alembic import op


revision = "61e59cfd56b0"
down_revision = "7c22e53a6fbc"
branch_labels = None
depends_on = None
expand_contract = "expand"

TABLE = "support_message"
HOLDS = "support_legal_hold"
LOCATORS = "support_erasure_locator"
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _create_table():
    op.create_table(
        TABLE,
        sa.Column("id", _ID, primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("reference", sa.String(10), nullable=False),
        sa.Column("key_digest", sa.String(64), nullable=False),
        sa.Column("payload_digest", sa.String(64), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("locale", sa.String(2), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("diagnostics", sa.JSON()),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_substantive_at", sa.DateTime(), nullable=False),
        sa.Column("retain_until", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("reference", name="uq_support_message_reference"),
        sa.UniqueConstraint("user_id", "key_digest", name="uq_support_message_owner_key"),
        sa.CheckConstraint("category IN ('suggestion', 'issue', 'complaint', 'help')",
                           name="ck_support_message_category"),
        sa.CheckConstraint("locale IN ('tr', 'en')", name="ck_support_message_locale"),
        sa.CheckConstraint("status IN ('new', 'read', 'closed')",
                           name="ck_support_message_status"),
        sa.CheckConstraint("length(message) BETWEEN 1 AND 2000",
                           name="ck_support_message_length"),
        sa.CheckConstraint("retain_until > last_substantive_at",
                           name="ck_support_message_deadline"),
    )
    op.create_index("ix_support_message_owner", TABLE, ["user_id"])
    op.create_index("ix_support_message_deadline", TABLE, ["retain_until"])


def _create_holds():
    op.create_table(
        HOLDS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reference", sa.String(10), nullable=False),
        sa.Column("matter_ref", sa.String(120), nullable=False),
        sa.Column("legal_basis", sa.String(200), nullable=False),
        sa.Column("reviewer", sa.String(120), nullable=False),
        sa.Column("release_trigger", sa.String(200), nullable=False),
        sa.Column("scope", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("placed_at", sa.DateTime(), nullable=False),
        sa.Column("source_retain_until", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("reference", "matter_ref", name="uq_support_legal_hold_matter"),
    )


def _create_locators():
    op.create_table(
        LOCATORS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("operation_ref", sa.String(32), nullable=False),
        sa.UniqueConstraint("operation_ref", name="uq_support_locator_operation"),
        sa.Column("reason", sa.String(8), nullable=False),
        sa.Column("email_digest", sa.String(64)),
        sa.Column("reference_list", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("reason IN ('request', 'account')", name="ck_support_locator_reason"),
    )
    op.create_index("ix_support_locator_digest", LOCATORS, ["email_digest"])


_EXPECTED_COLUMNS = {"id", "user_id", "reference", "key_digest", "payload_digest", "category",
                     "locale", "message", "diagnostics", "status", "created_at",
                     "last_substantive_at", "retain_until"}
_NULLABLE = {"diagnostics"}
_EXPECTED_UNIQUE = {"uq_support_message_reference": ["reference"],
                    "uq_support_message_owner_key": ["user_id", "key_digest"]}
_EXPECTED_INDEXES = {"ix_support_message_owner": ["user_id"],
                     "ix_support_message_deadline": ["retain_until"]}
_EXPECTED_CHECKS = {"ck_support_message_category", "ck_support_message_locale",
                    "ck_support_message_status", "ck_support_message_length",
                    "ck_support_message_deadline"}
_HOLD_COLUMNS = {"id", "reference", "matter_ref", "legal_basis", "reviewer", "release_trigger",
                 "scope", "evidence", "placed_at", "source_retain_until"}
_LOCATOR_COLUMNS = {"id", "operation_ref", "reason", "email_digest", "reference_list", "created_at"}


def _verify(inspector):
    columns = {column["name"]: column for column in inspector.get_columns(TABLE)}
    # Current models can install the later FD-4 column before Alembic runs.
    # The original revision still creates only its own columns.
    consent = columns.pop("health_consent_version", None)
    if consent is not None and (
        not consent["nullable"] or not isinstance(consent["type"], sa.VARCHAR)
        or consent["type"].length != 40
    ):
        raise RuntimeError(f"{TABLE} schema mismatch")
    if set(columns) != _EXPECTED_COLUMNS:
        raise RuntimeError(f"{TABLE} schema mismatch")
    if any(column["nullable"] is not (name in _NULLABLE)
           for name, column in columns.items() if name != "id"):
        raise RuntimeError(f"{TABLE} schema mismatch")
    unique = {item["name"]: item["column_names"]
              for item in inspector.get_unique_constraints(TABLE)}
    if any(unique.get(name) != cols for name, cols in _EXPECTED_UNIQUE.items()):
        raise RuntimeError(f"{TABLE} schema mismatch")
    indexes = {item["name"]: item for item in inspector.get_indexes(TABLE)}
    for name, cols in _EXPECTED_INDEXES.items():
        index = indexes.get(name)
        if index is None or index["column_names"] != cols or index.get("unique"):
            raise RuntimeError(f"{TABLE} schema mismatch")
    checks = {item.get("name") for item in inspector.get_check_constraints(TABLE)}
    if not _EXPECTED_CHECKS <= checks:
        raise RuntimeError(f"{TABLE} schema mismatch")
    foreign = inspector.get_foreign_keys(TABLE)
    if [(fk["referred_table"], fk["constrained_columns"],
         (fk.get("options") or {}).get("ondelete", "").upper()) for fk in foreign] != [
            ("user", ["user_id"], "CASCADE")]:
        raise RuntimeError(f"{TABLE} schema mismatch")
    # The hold and locator tables must outlive the account: no foreign key.
    for table, expected in ((HOLDS, _HOLD_COLUMNS), (LOCATORS, _LOCATOR_COLUMNS)):
        if {column["name"] for column in inspector.get_columns(table)} != expected:
            raise RuntimeError(f"{table} schema mismatch")
        if inspector.get_foreign_keys(table):
            raise RuntimeError(f"{table} schema mismatch")
    holds_unique = {item["name"]: item["column_names"]
                    for item in inspector.get_unique_constraints(HOLDS)}
    if holds_unique.get("uq_support_legal_hold_matter") != ["reference", "matter_ref"]:
        raise RuntimeError(f"{HOLDS} schema mismatch")
    locator_checks = {item.get("name") for item in inspector.get_check_constraints(LOCATORS)}
    operation = next(column for column in inspector.get_columns(LOCATORS)
                     if column["name"] == "operation_ref")
    if (operation["nullable"] or not isinstance(operation["type"], sa.VARCHAR)
            or operation["type"].length != 32):
        raise RuntimeError(f"{LOCATORS} schema mismatch")
    locator_unique = {item["name"]: item["column_names"]
                      for item in inspector.get_unique_constraints(LOCATORS)}
    locator_indexes = {item["name"]: item["column_names"]
                       for item in inspector.get_indexes(LOCATORS)}
    if (locator_unique.get("uq_support_locator_operation") != ["operation_ref"]
            or "ck_support_locator_reason" not in locator_checks
            or locator_indexes.get("ix_support_locator_digest") != ["email_digest"]):
        raise RuntimeError(f"{LOCATORS} schema mismatch")


def upgrade():
    bind = op.get_bind()
    # Fresh create_all-first boots may already hold the table from the current
    # models: verify instead of replaying CREATE TABLE.
    inspector = sa.inspect(bind)
    if not inspector.has_table(TABLE):
        _create_table()
    if not inspector.has_table(HOLDS):
        _create_holds()
    if not inspector.has_table(LOCATORS):
        _create_locators()
    _verify(sa.inspect(bind))


def downgrade():
    connection = op.get_bind()
    for table in (TABLE, HOLDS, LOCATORS):
        if connection.dialect.name == "postgresql":
            connection.execute(sa.text(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE"))
        if connection.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).scalar():
            raise RuntimeError(f"{table} downgrade would lose support records")
    op.drop_index("ix_support_locator_digest", table_name=LOCATORS)
    op.drop_table(LOCATORS)
    op.drop_table(HOLDS)
    op.drop_index("ix_support_message_deadline", table_name=TABLE)
    op.drop_index("ix_support_message_owner", table_name=TABLE)
    op.drop_table(TABLE)
