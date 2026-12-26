"""Let a mobile renewal be repeated by the client that made it.

Three nullable columns, expand only. ``repeat_key_hash`` is the SHA-256 of a
random value the client sent with the renewal. ``used_generation`` and
``used_at`` record the newest credential generation somebody has used.

``NULL`` means the rule from before this revision: the short retry grace. That
is every existing row, every client that sends no value and every renewal by an
earlier build, so no backfill is needed.

Dropping the columns loses no user data: sessions return to the short grace.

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

COLUMNS = (
    ("mobile_auth_session", "used_generation", sa.Integer()),
    ("mobile_auth_session", "used_at", sa.DateTime()),
    ("mobile_refresh_credential", "repeat_key_hash", sa.String(64)),
)


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for table, name, kind in COLUMNS:
        existing = {column["name"]: column
                    for column in inspector.get_columns(table)}.get(name)
        if existing is None:
            op.add_column(table, sa.Column(name, kind, nullable=True))
        elif (not existing["nullable"]
                or not isinstance(existing["type"], type(kind))
                or (isinstance(kind, sa.String)
                    and existing["type"].length != kind.length)):
            raise RuntimeError(f"{table}.{name} schema mismatch")


def downgrade():
    for table, name, _ in reversed(COLUMNS):
        op.drop_column(table, name)
