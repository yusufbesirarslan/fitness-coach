"""Add the optional Support health consent version (FD-4).

Revision ID: b4e32c7d9a61
Revises: 61e59cfd56b0
"""

import sqlalchemy as sa
from alembic import op


revision = "b4e32c7d9a61"
down_revision = "61e59cfd56b0"
branch_labels = None
depends_on = None
expand_contract = "expand"

TABLE = "support_message"
COLUMN = "health_consent_version"


def upgrade():
    columns = {column["name"]: column for column in sa.inspect(op.get_bind()).get_columns(TABLE)}
    consent = columns.get(COLUMN)
    if consent is None:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(40), nullable=True))
    elif (not consent["nullable"] or not isinstance(consent["type"], sa.VARCHAR)
          or consent["type"].length != 40):
        raise RuntimeError(f"{TABLE}.{COLUMN} schema mismatch")


def downgrade():
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    if connection.execute(sa.text(
        f"SELECT 1 FROM {TABLE} WHERE {COLUMN} IS NOT NULL LIMIT 1"
    )).scalar():
        raise RuntimeError(f"{TABLE} downgrade would lose recorded health consents")
    op.drop_column(TABLE, COLUMN)
