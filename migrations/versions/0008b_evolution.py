"""Persist schema changes and explicit rename mappings."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008b"
down_revision = "0008a"


def upgrade() -> None:
    op.create_table(
        "metadata_change_event",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "datasource_id",
            sa.String(64),
            sa.ForeignKey("metadata_datasource.datasource_id"),
            nullable=False,
        ),
        sa.Column(
            "from_snapshot_id", sa.BigInteger, sa.ForeignKey("metadata_snapshot.id"), nullable=False
        ),
        sa.Column(
            "to_snapshot_id", sa.BigInteger, sa.ForeignKey("metadata_snapshot.id"), nullable=False
        ),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("object_type", sa.String(16), nullable=False),
        sa.Column("object_key", sa.String(300), nullable=False),
        sa.Column("before", JSONB),
        sa.Column("after", JSONB),
        sa.Column("superseded", sa.Boolean, server_default=sa.false(), nullable=False),
        sa.Column("breaking", sa.Boolean, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("trace_id", sa.String(64)),
    )
    op.create_index(
        "ix_change_pair",
        "metadata_change_event",
        ["datasource_id", "from_snapshot_id", "to_snapshot_id"],
    )
    op.create_table(
        "metadata_rename_mapping",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "datasource_id",
            sa.String(64),
            sa.ForeignKey("metadata_datasource.datasource_id"),
            nullable=False,
        ),
        sa.Column("object_type", sa.String(16), nullable=False),
        sa.Column(
            "from_snapshot_id", sa.BigInteger, sa.ForeignKey("metadata_snapshot.id"), nullable=False
        ),
        sa.Column(
            "to_snapshot_id", sa.BigInteger, sa.ForeignKey("metadata_snapshot.id"), nullable=False
        ),
        sa.Column("old_key", sa.String(300), nullable=False),
        sa.Column("new_key", sa.String(300), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_foreign_key(
        "fk_stale_change_event",
        "metadata_stale_mark",
        "metadata_change_event",
        ["change_event_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_stale_change_event", "metadata_stale_mark", type_="foreignkey")
    op.drop_table("metadata_rename_mapping")
    op.drop_table("metadata_change_event")
