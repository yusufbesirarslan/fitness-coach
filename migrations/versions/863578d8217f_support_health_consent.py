"""Optional Support health consent (FD-4, INACTIVE until the tick ships).

Revision ID: 863578d8217f
Revises: 61e59cfd56b0

Founder decision FD-4 (AXISAI-YEAR-END-PRIVACY-FOUNDER-DECISIONS-02, WS-C
04_IMPLEMENTATION_CORRECTIONS.md §B): ordinary Support needs no consent; a
user who needs to include health information may tick an optional box that
gives specific explicit consent (KVKK Art. 6(3)(a)) limited to answering that
request. ONE narrow expand-only revision adding ONE new, EMPTY table:

* ``support_health_consent``: one row per message sent with the box ticked
  (``message_id`` primary key, FK ``support_message.id`` ON DELETE CASCADE,
  so it is erased with the message), and the consent text ``version``
  (CHECK: only ``support-health-consent-v1``). No row means no consent.
  Written ONLY by ``app.services.support_inbox``.

A side table instead of a ``support_message`` column: revision 61e59cfd56b0
(already deployed) verifies the exact ``support_message`` column set on
create_all-first boots, and it is not amended. Nothing is backfilled: every
existing message was sent without the box. No existing table, column, index
or CHECK changes, and the serving revision never touches the new table.

Downgrade refuses to drop the table while it records any consent.
"""

import sqlalchemy as sa
from alembic import op


revision = "863578d8217f"
down_revision = "61e59cfd56b0"
branch_labels = None
depends_on = None
expand_contract = "expand"

TABLE = "support_health_consent"
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _create_table():
    op.create_table(
        TABLE,
        sa.Column("message_id", _ID,
                  sa.ForeignKey("support_message.id", ondelete="CASCADE"),
                  primary_key=True, autoincrement=False),
        sa.Column("version", sa.String(40), nullable=False),
        sa.CheckConstraint("version IN ('support-health-consent-v1')",
                           name="ck_support_health_consent_version"),
    )


def _verify(inspector):
    columns = {column["name"]: column for column in inspector.get_columns(TABLE)}
    if set(columns) != {"message_id", "version"} or columns["version"]["nullable"]:
        raise RuntimeError(f"{TABLE} schema mismatch")
    if inspector.get_pk_constraint(TABLE).get("constrained_columns") != ["message_id"]:
        raise RuntimeError(f"{TABLE} schema mismatch")
    foreign = inspector.get_foreign_keys(TABLE)
    if [(fk["referred_table"], fk["constrained_columns"],
         (fk.get("options") or {}).get("ondelete", "").upper()) for fk in foreign] != [
            ("support_message", ["message_id"], "CASCADE")]:
        raise RuntimeError(f"{TABLE} schema mismatch")
    checks = {item.get("name") for item in inspector.get_check_constraints(TABLE)}
    if "ck_support_health_consent_version" not in checks:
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
        raise RuntimeError(f"{TABLE} downgrade would lose recorded health consents")
    op.drop_table(TABLE)
