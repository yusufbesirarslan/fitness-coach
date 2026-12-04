"""First-party in-app support message store (Support MVP, INACTIVE).

Revision ID: 61e59cfd56b0
Revises: 7c22e53a6fbc

Founder disposition AXISAI-LAUNCH-SUPPORT-AND-FEEDBACK-IMPLEMENTATION-02
(FD-S2): Resend is not established as authorized for arbitrary support
content, so the native Help & feedback sheet submits to AxisAI's own backend
and PostgreSQL. ONE narrow expand-only revision on ``7c22e53a6fbc`` adding ONE
new, EMPTY table:

* ``support_message``: one row per accepted submission. Owner FK CASCADE
  (erased with the account), owner-scoped idempotency (SHA-256 key digest),
  closed category/locale/status sets and a 1..2000 character message. Written
  and read ONLY by ``app.services.support_inbox``; the daily maintenance pass
  purges rows 365 days after their last activity.

Nothing is backfilled and no existing table, column, index or CHECK changes.
The route stays OFF (``FITX_SUPPORT_MESSAGES_ENABLED`` default 0 -> 404).

Downgrade refuses to drop the table while it holds rows (they are customer
correspondence under their own retention).
"""

import sqlalchemy as sa
from alembic import op


revision = "61e59cfd56b0"
down_revision = "7c22e53a6fbc"
branch_labels = None
depends_on = None
expand_contract = "expand"

TABLE = "support_message"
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
        sa.Column("last_activity_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("reference", name="uq_support_message_reference"),
        sa.UniqueConstraint("user_id", "key_digest", name="uq_support_message_owner_key"),
        sa.CheckConstraint("category IN ('suggestion', 'issue', 'complaint', 'help')",
                           name="ck_support_message_category"),
        sa.CheckConstraint("locale IN ('tr', 'en')", name="ck_support_message_locale"),
        sa.CheckConstraint("status IN ('new', 'read', 'closed', 'held')",
                           name="ck_support_message_status"),
        sa.CheckConstraint("length(message) BETWEEN 1 AND 2000",
                           name="ck_support_message_length"),
    )
    op.create_index("ix_support_message_owner", TABLE, ["user_id"])
    op.create_index("ix_support_message_activity", TABLE, ["last_activity_at"])


_EXPECTED_COLUMNS = {"id", "user_id", "reference", "key_digest", "payload_digest", "category",
                     "locale", "message", "diagnostics", "status", "created_at",
                     "last_activity_at"}
_NULLABLE = {"diagnostics"}
_EXPECTED_UNIQUE = {"uq_support_message_reference": ["reference"],
                    "uq_support_message_owner_key": ["user_id", "key_digest"]}
_EXPECTED_INDEXES = {"ix_support_message_owner": ["user_id"],
                     "ix_support_message_activity": ["last_activity_at"]}
_EXPECTED_CHECKS = {"ck_support_message_category", "ck_support_message_locale",
                    "ck_support_message_status", "ck_support_message_length"}


def _verify(inspector):
    columns = {column["name"]: column for column in inspector.get_columns(TABLE)}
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


def upgrade():
    bind = op.get_bind()
    # Fresh create_all-first boots may already hold the table from the current
    # models: verify instead of replaying CREATE TABLE.
    if not sa.inspect(bind).has_table(TABLE):
        _create_table()
    _verify(sa.inspect(bind))


def downgrade():
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE"))
    if connection.execute(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")).scalar():
        raise RuntimeError(f"{TABLE} downgrade would lose customer support messages")
    op.drop_index("ix_support_message_activity", table_name=TABLE)
    op.drop_index("ix_support_message_owner", table_name=TABLE)
    op.drop_table(TABLE)
