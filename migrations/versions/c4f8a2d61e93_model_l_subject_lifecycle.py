"""Model L subject lifecycle on ``product_analytics_preference`` (INACTIVE).

Revision ID: c4f8a2d61e93
Revises: 47742cf2ff11

Founder FD-7(a), #547 c7271303104 F5: ONE additional expand-only revision on
``47742cf2ff11`` for the owner-scoped random Model L pseudonym, its issue and
vendor-exposure instants and a fencing generation. Expand only:

* four new columns, all nullable except ``generation`` (NOT NULL with a
  server default ``0``, so the serving revision's inserts keep working);
* one NON-unique lookup index on ``subject`` (the expand gate admits no unique
  or CHECK constraint; the invariants are enforced by the owning store,
  ``product_analytics.preference``).

No backfill: no subject is minted, no event or exposure is inferred, no
objection or notice row is touched. Model C tables are unchanged. Model L stays
closed (``model_l.MODEL_L_AVAILABLE`` False), so nothing writes these columns.

Downgrade refuses to drop a column that holds state (a minted or retired
subject, an exposure instant or a generation above 0): a retired subject is
the owner's only link to a pending vendor erasure.
"""

import sqlalchemy as sa
from alembic import op


revision = "c4f8a2d61e93"
down_revision = "47742cf2ff11"
branch_labels = None
depends_on = None
expand_contract = "expand"

TABLE = "product_analytics_preference"
INDEX = "ix_product_analytics_preference_subject"
_NEW = {"subject", "subject_issued_at", "vendor_exposed_at", "generation"}


def _verify(inspector):
    reflected = {column["name"]: column for column in inspector.get_columns(TABLE)}
    indexes = {item["name"]: item for item in inspector.get_indexes(TABLE)}
    index = indexes.get(INDEX)
    if (not _NEW <= set(reflected)
            or reflected["subject"]["nullable"] is not True
            or not isinstance(reflected["subject"]["type"], sa.String)
            or reflected["subject"]["type"].length != 36
            or reflected["subject_issued_at"]["nullable"] is not True
            or reflected["vendor_exposed_at"]["nullable"] is not True
            or reflected["generation"]["nullable"] is not False
            or index is None or index["column_names"] != ["subject"] or index.get("unique")):
        raise RuntimeError(f"{TABLE} subject lifecycle schema mismatch")


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    present = {column["name"] for column in inspector.get_columns(TABLE)} & _NEW
    if not present:
        op.add_column(TABLE, sa.Column("subject", sa.String(36), nullable=True))
        op.add_column(TABLE, sa.Column("subject_issued_at", sa.DateTime(), nullable=True))
        op.add_column(TABLE, sa.Column("vendor_exposed_at", sa.DateTime(), nullable=True))
        op.add_column(TABLE, sa.Column("generation", sa.Integer(), nullable=False,
                                       server_default="0"))
        op.create_index(INDEX, TABLE, ["subject"], unique=False)
    # A fresh create_all-first boot already holds the current model columns:
    # verify instead of replaying (a partial set is a mismatch, never patched).
    _verify(sa.inspect(bind))


def downgrade():
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE"))
    if connection.execute(sa.text(
            f"SELECT 1 FROM {TABLE} WHERE subject IS NOT NULL OR subject_issued_at IS NOT NULL "
            "OR vendor_exposed_at IS NOT NULL OR generation <> 0 LIMIT 1")).scalar():
        raise RuntimeError(f"{TABLE} downgrade would lose Model L subject lifecycle state")
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_index(INDEX)
        batch.drop_column("generation")
        batch.drop_column("vendor_exposed_at")
        batch.drop_column("subject_issued_at")
        batch.drop_column("subject")
