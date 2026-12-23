"""V12-10: record the workout split a generated plan was built with.

Two nullable columns, expand only. ``NULL`` is ``otomatik`` / unknown, which
is every pre-V1.2 row and every plan not created by the native generator, so
no backfill is needed and a pre-V1.2 build simply never selects them (the
plan document itself is unchanged: ``plan_data`` keeps its closed key set).

* ``training_plan_generation_operation.split_preference``: the fixed split
  the request asked for, carried from claim to the (possibly later, PD2
  preview) commit.
* ``training_plan.split_preference``: the split the plan was generated with,
  read back on the opted-in current-plan projection.

Revision ID: 8cd4850fe042
Revises: b4e32c7d9a61
"""

import sqlalchemy as sa
from alembic import op


revision = "8cd4850fe042"
down_revision = "b4e32c7d9a61"
branch_labels = None
depends_on = None
expand_contract = "expand"

COLUMN = "split_preference"
LENGTH = 32
TABLES = ("training_plan_generation_operation", "training_plan")


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for table in TABLES:
        columns = {column["name"]: column for column in inspector.get_columns(table)}
        existing = columns.get(COLUMN)
        if existing is None:
            op.add_column(table, sa.Column(COLUMN, sa.String(LENGTH), nullable=True))
        elif (not existing["nullable"] or not isinstance(existing["type"], sa.VARCHAR)
              or existing["type"].length != LENGTH):
            raise RuntimeError(f"{table}.{COLUMN} schema mismatch")


def downgrade():
    connection = op.get_bind()
    for table in reversed(TABLES):
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
        if connection.execute(sa.text(
            f"SELECT 1 FROM {table} WHERE {COLUMN} IS NOT NULL LIMIT 1"
        )).scalar():
            raise RuntimeError(f"{table} downgrade would lose recorded split preferences")
        op.drop_column(table, COLUMN)
