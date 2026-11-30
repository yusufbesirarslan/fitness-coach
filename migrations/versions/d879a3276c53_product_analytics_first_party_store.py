"""First-party product analytics event store + internal access audit (INACTIVE).

Revision ID: d879a3276c53
Revises: c4f8a2d61e93

Founder first-party analytics pivot, #547 c7284587020 F1/F2/F5: ONE
expand-only revision on ``c4f8a2d61e93`` adding two NEW, EMPTY tables:

* ``product_analytics_event``: the AxisAI-owned event store. Written only by
  ``product_analytics.store`` inside the fenced dispatch transaction. No user
  FK, account id or other direct identifier: ``subject`` is the random
  analytics pseudonym. ``(subject, event_id)`` is the event identity.
* ``product_analytics_admin_access``: the durable internal-access audit
  (contract only in Phase 1; no reporting surface exists).

No existing table, column, index or CHECK changes, and nothing is backfilled
(no historical event is inferred). Capture stays OFF
(``FITX_PRODUCT_ANALYTICS_ENABLED`` default 0, ``MODEL_L_AVAILABLE`` False).

Downgrade refuses to drop a table that holds any row: an event row is
personal analytics data whose deletion is owned by the erasure lifecycle,
and an audit row is evidence.
"""

import sqlalchemy as sa
from alembic import op


revision = "d879a3276c53"
down_revision = "c4f8a2d61e93"
branch_labels = None
depends_on = None
expand_contract = "expand"

EVENT = "product_analytics_event"
ACCESS = "product_analytics_admin_access"
_TABLES = (EVENT, ACCESS)
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _create_event():
    op.create_table(
        EVENT,
        sa.Column("id", _ID, primary_key=True),
        sa.Column("subject", sa.String(36), nullable=False),
        sa.Column("event_id", sa.String(36), nullable=False),
        sa.Column("model", sa.String(1), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("variant", sa.String(96), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("persisted_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("subject", "event_id", name="uq_product_analytics_event_identity"),
        sa.CheckConstraint("model IN ('c', 'l')", name="ck_product_analytics_event_model"),
        sa.CheckConstraint("source IN ('server', 'client')",
                           name="ck_product_analytics_event_source"),
        sa.CheckConstraint("model <> 'l' OR source = 'server'",
                           name="ck_product_analytics_event_l_server"),
        sa.CheckConstraint("generation >= 0", name="ck_product_analytics_event_generation"),
    )
    op.create_index("ix_product_analytics_event_time", EVENT, ["occurred_at"])
    op.create_index("ix_product_analytics_event_name_time", EVENT, ["name", "occurred_at"])


def _create_access():
    op.create_table(
        ACCESS,
        sa.Column("id", _ID, primary_key=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("admin_label", sa.String(40), nullable=False),
        sa.Column("session_ref", sa.String(16), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("subject_ref", sa.String(16)),
        sa.Column("range_days", sa.SmallInteger()),
        sa.CheckConstraint(
            "action IN ('overview', 'journeys_list', 'journey_view', 'funnels', 'retention', "
            "'adoption', 'session_start', 'session_end')",
            name="ck_product_analytics_admin_access_action"),
        sa.CheckConstraint("(action = 'journey_view') = (subject_ref IS NOT NULL)",
                           name="ck_product_analytics_admin_access_subject"),
        sa.CheckConstraint("range_days IS NULL OR (range_days >= 1 AND range_days <= 400)",
                           name="ck_product_analytics_admin_access_range"),
    )
    op.create_index("ix_product_analytics_admin_access_at", ACCESS, ["at"])


_EXPECTED_COLUMNS = {
    EVENT: {"id", "subject", "event_id", "model", "generation", "name", "variant", "source",
            "occurred_at", "persisted_at"},
    ACCESS: {"id", "at", "admin_label", "session_ref", "action", "subject_ref", "range_days"},
}
_EXPECTED_UNIQUE = {
    EVENT: {"uq_product_analytics_event_identity": ["subject", "event_id"]},
    ACCESS: {},
}
_EXPECTED_INDEXES = {
    EVENT: {"ix_product_analytics_event_time": ["occurred_at"],
            "ix_product_analytics_event_name_time": ["name", "occurred_at"]},
    ACCESS: {"ix_product_analytics_admin_access_at": ["at"]},
}


def _verify(inspector):
    for table in _TABLES:
        columns = {column["name"]: column for column in inspector.get_columns(table)}
        unique = {item["name"]: item["column_names"]
                  for item in inspector.get_unique_constraints(table)}
        indexes = {item["name"]: item for item in inspector.get_indexes(table)}
        if set(columns) != _EXPECTED_COLUMNS[table]:
            raise RuntimeError(f"{table} schema mismatch")
        if any(column["nullable"] is not (name in {"subject_ref", "range_days"})
               for name, column in columns.items() if name != "id"):
            raise RuntimeError(f"{table} schema mismatch")
        if any(unique.get(name) != cols for name, cols in _EXPECTED_UNIQUE[table].items()):
            raise RuntimeError(f"{table} schema mismatch")
        for name, cols in _EXPECTED_INDEXES[table].items():
            index = indexes.get(name)
            if index is None or index["column_names"] != cols or index.get("unique"):
                raise RuntimeError(f"{table} schema mismatch")


def upgrade():
    bind = op.get_bind()
    # Fresh create_all-first boots may already hold these tables from the
    # current models: verify instead of replaying CREATE TABLE.
    if not sa.inspect(bind).has_table(EVENT):
        _create_event()
    if not sa.inspect(bind).has_table(ACCESS):
        _create_access()
    _verify(sa.inspect(bind))


def downgrade():
    connection = op.get_bind()
    for table in _TABLES:
        if connection.dialect.name == "postgresql":
            connection.execute(sa.text(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE"))
        if connection.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).scalar():
            raise RuntimeError(f"{table} downgrade would lose analytics events or access audit")
    op.drop_index("ix_product_analytics_admin_access_at", table_name=ACCESS)
    op.drop_index("ix_product_analytics_event_name_time", table_name=EVENT)
    op.drop_index("ix_product_analytics_event_time", table_name=EVENT)
    op.drop_table(ACCESS)
    op.drop_table(EVENT)
