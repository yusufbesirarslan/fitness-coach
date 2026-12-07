"""Durable analytics restore fence control record (INACTIVE).

Revision ID: 7c22e53a6fbc
Revises: d879a3276c53

Founder Phase 2 GO, #547 c7351386168 F1/F4: ONE narrow expand-only revision
on ``d879a3276c53`` adding ONE new, EMPTY table:

* ``product_analytics_fence``: the database half of the restore fence. A
  singleton (``id = 1``) holding the target reference, the epoch, the state
  (``closed`` / ``reconciled`` / ``open``), the approved notice digest, the
  restriction watermark and a keyed MAC. Written ONLY by
  ``product_analytics.fence``. No account id, subject or free text.

A missing row is CLOSED: nothing is backfilled, so every existing database
(and every restored copy) starts closed. No existing table, column, index or
CHECK changes. Capture and reporting stay OFF.

Downgrade refuses to drop the table while it holds the control row (it is the
record that keeps a restored copy closed).
"""

import sqlalchemy as sa
from alembic import op


revision = "7c22e53a6fbc"
down_revision = "d879a3276c53"
branch_labels = None
depends_on = None
expand_contract = "expand"

FENCE = "product_analytics_fence"
_EXPECTED_COLUMNS = {"id", "target_ref", "epoch", "state", "notice_digest", "watermark",
                     "reason", "updated_at", "mac"}
_NULLABLE = {"notice_digest"}
_EXPECTED_CHECKS = {"ck_product_analytics_fence_singleton", "ck_product_analytics_fence_state",
                    "ck_product_analytics_fence_counters",
                    "ck_product_analytics_fence_open_notice"}


def _create_fence():
    op.create_table(
        FENCE,
        sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
        sa.Column("target_ref", sa.String(64), nullable=False),
        sa.Column("epoch", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("notice_digest", sa.String(64)),
        sa.Column("watermark", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("mac", sa.String(64), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_product_analytics_fence_singleton"),
        sa.CheckConstraint("state IN ('closed', 'reconciled', 'open')",
                           name="ck_product_analytics_fence_state"),
        sa.CheckConstraint("epoch >= 0 AND watermark >= 0",
                           name="ck_product_analytics_fence_counters"),
        sa.CheckConstraint("state <> 'open' OR notice_digest IS NOT NULL",
                           name="ck_product_analytics_fence_open_notice"),
    )


def _verify(inspector):
    columns = {column["name"]: column for column in inspector.get_columns(FENCE)}
    if set(columns) != _EXPECTED_COLUMNS:
        raise RuntimeError(f"{FENCE} schema mismatch")
    if any(column["nullable"] is not (name in _NULLABLE)
           for name, column in columns.items() if name != "id"):
        raise RuntimeError(f"{FENCE} schema mismatch")
    if inspector.get_pk_constraint(FENCE).get("constrained_columns") != ["id"]:
        raise RuntimeError(f"{FENCE} schema mismatch")
    checks = {item.get("name") for item in inspector.get_check_constraints(FENCE)}
    if not _EXPECTED_CHECKS <= checks:
        raise RuntimeError(f"{FENCE} schema mismatch")


def upgrade():
    bind = op.get_bind()
    # Fresh create_all-first boots may already hold the table from the current
    # models: verify instead of replaying CREATE TABLE.
    if not sa.inspect(bind).has_table(FENCE):
        _create_fence()
    _verify(sa.inspect(bind))


def downgrade():
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(f"LOCK TABLE {FENCE} IN ACCESS EXCLUSIVE MODE"))
    if connection.execute(sa.text(f"SELECT 1 FROM {FENCE} LIMIT 1")).scalar():
        raise RuntimeError(f"{FENCE} downgrade would lose the restore fence control record")
    op.drop_table(FENCE)
