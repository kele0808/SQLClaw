"""Distinguish public semantic declarations from unscoped MySQL samples."""

import sqlalchemy as sa
from alembic import op

revision = "0005a"
down_revision = "0005"


def upgrade() -> None:
    op.add_column(
        "metadata_value",
        sa.Column("is_declared", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("metadata_value", "is_declared")
