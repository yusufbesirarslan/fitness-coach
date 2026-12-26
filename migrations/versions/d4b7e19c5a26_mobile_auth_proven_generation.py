"""Record which mobile credential generation has reached the device.

One nullable column, expand only. ``NULL`` means unknown: every session not
renewed since this revision, and every session renewed only by an earlier
build. Such sessions keep the short retry grace, so no backfill is needed and
an earlier build never selects the column.

Dropping the column loses no user data: sessions return to the short grace.

Revision ID: d4b7e19c5a26
Revises: 8cd4850fe042
"""

import sqlalchemy as sa
from alembic import op


revision = "d4b7e19c5a26"
down_revision = "8cd4850fe042"
branch_labels = None
depends_on = None
expand_contract = "expand"

TABLE = "mobile_auth_session"
COLUMN = "proven_generation"


def upgrade():
    columns = {column["name"]: column
               for column in sa.inspect(op.get_bind()).get_columns(TABLE)}
    existing = columns.get(COLUMN)
    if existing is None:
        op.add_column(TABLE, sa.Column(COLUMN, sa.Integer(), nullable=True))
    elif not existing["nullable"] or not isinstance(existing["type"], sa.Integer):
        raise RuntimeError(f"{TABLE}.{COLUMN} schema mismatch")


def downgrade():
    op.drop_column(TABLE, COLUMN)
