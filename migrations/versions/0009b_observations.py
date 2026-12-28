"""Preserve repeated drift and explicit query evidence for delivery metrics."""

import sqlalchemy as sa
from alembic import op

revision = "0009b"
down_revision = "0009a"


def upgrade() -> None:
    # Pre-migration marks could include later observations. Treat them as
    # freshly seen so an old candidate cannot silently clear them.
    op.add_column(
        "metadata_stale_mark",
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.clock_timestamp(),
        ),
    )
    # Historical requests lack these signals. NULL means unknown, not false.
    op.add_column("query_execution", sa.Column("has_edits", sa.Boolean()))
    op.add_column("query_execution", sa.Column("used_draft", sa.Boolean()))


def downgrade() -> None:
    op.drop_column("query_execution", "used_draft")
    op.drop_column("query_execution", "has_edits")
    op.drop_column("metadata_stale_mark", "last_seen_at")
