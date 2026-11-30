"""Model L analytics: durable owner objection + version-bound notice state.

Revision ID: 47742cf2ff11
Revises: f14209ba73c6

Founder direction (#547, Model L persistence migration, approved in principle
for the inactive final legal delta chain). Expand only: ONE new, empty,
owner-keyed table. Nothing existing changes, no row is written (no backfill:
no previous opt-out is rewritten, no enrollment or consent is inferred, no
historical event is collected) and no code path writes it outside an explicit
owner/notice call while Model L stays closed (``model_l.MODEL_L_AVAILABLE``).

Why not ``product_analytics_consent``: it is Model C's opt-in authority
(``status`` NOT NULL granted|withdrawn, per-generation subject, withdrawal
bumps the generation and queues erasure). Recording an objection there would
need a row for owners who never opted in, which Model C already reads as
``withdrawn``, and would couple objection to generation/erasure semantics.

Owner FK ON DELETE CASCADE; ``_purge_user`` deletes it explicitly as well.
Downgrade refuses to drop any row (an objection must never be lost).
"""

import sqlalchemy as sa
from alembic import op


revision = "47742cf2ff11"
down_revision = "f14209ba73c6"
branch_labels = None
depends_on = None
expand_contract = "expand"

TABLE = "product_analytics_preference"
_COLUMNS = {"user_id", "objected_at", "objection_cleared_at", "notice_version",
            "notice_effective_at", "revision", "updated_at"}
_NOT_NULL = {"user_id", "revision", "updated_at"}
_CHECKS = {"ck_product_analytics_preference_revision",
           "ck_product_analytics_preference_notice"}
# A create_all-first boot builds the CURRENT model, which also carries the
# columns added by the later expand revision ``c4f8a2d61e93`` (Model L subject
# lifecycle). Accept exactly that delta by name; ``c4f8a2d61e93`` is the
# authority for its definition and verifies it.
_LATER = {"subject", "subject_issued_at", "vendor_exposed_at", "generation"}


def _create():
    op.create_table(
        TABLE,
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"),
                  primary_key=True, autoincrement=False),
        sa.Column("objected_at", sa.DateTime()),
        sa.Column("objection_cleared_at", sa.DateTime()),
        sa.Column("notice_version", sa.String(40)),
        sa.Column("notice_effective_at", sa.DateTime()),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("revision >= 1", name="ck_product_analytics_preference_revision"),
        sa.CheckConstraint("(notice_version IS NULL) = (notice_effective_at IS NULL)",
                           name="ck_product_analytics_preference_notice"),
    )


def upgrade():
    bind = op.get_bind()
    # Fresh create_all-first boots may already hold the table from the current
    # models: verify instead of replaying CREATE TABLE.
    if not sa.inspect(bind).has_table(TABLE):
        _create()
    inspector = sa.inspect(bind)
    reflected = {column["name"]: column for column in inspector.get_columns(TABLE)}
    columns = set(reflected)
    primary = inspector.get_pk_constraint(TABLE).get("constrained_columns")
    checks = {item["name"] for item in inspector.get_check_constraints(TABLE)}
    foreign = [(item["referred_table"], item["constrained_columns"],
                (item.get("options") or {}).get("ondelete"))
               for item in inspector.get_foreign_keys(TABLE)]
    if (columns not in (_COLUMNS, _COLUMNS | _LATER) or primary != ["user_id"]
            or not _CHECKS <= checks
            or any(reflected[name]["nullable"] != (name not in _NOT_NULL) for name in _COLUMNS)
            or reflected["notice_version"]["type"].length != 40
            or [(table, cols, (ondelete or "").upper()) for table, cols, ondelete in foreign]
            != [("user", ["user_id"], "CASCADE")]):
        raise RuntimeError(f"{TABLE} schema mismatch")


def downgrade():
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE"))
    if connection.execute(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")).scalar():
        raise RuntimeError(f"{TABLE} downgrade would lose analytics objection or notice state")
    op.drop_table(TABLE)
