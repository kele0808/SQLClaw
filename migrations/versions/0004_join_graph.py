"""Pin immutable join graphs to the snapshot used for validation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
FK = "fk_metadata_release_join_graph_version_id_join_graph_version"


def upgrade() -> None:
    op.create_table(
        "join_graph_version",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("datasource_id", sa.String(64), nullable=False),
        sa.Column(
            "snapshot_id", sa.BigInteger, sa.ForeignKey("metadata_snapshot.id"), nullable=False
        ),
        sa.Column("model_name", sa.String(128), nullable=False),
        sa.Column("content_hash", sa.CHAR(64), nullable=False),
        sa.Column("edges", JSONB, nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("trace_id", sa.String(64)),
        sa.UniqueConstraint("datasource_id", "snapshot_id", "content_hash"),
    )
    op.execute(
        "CREATE TRIGGER join_graph_version_immutable BEFORE UPDATE OR DELETE "
        "ON join_graph_version FOR EACH ROW EXECUTE FUNCTION metadata_snapshot_immutable()"
    )
    op.create_foreign_key(
        FK, "metadata_release", "join_graph_version", ["join_graph_version_id"], ["id"]
    )


def downgrade() -> None:
    op.drop_constraint(FK, "metadata_release", type_="foreignkey")
    op.drop_table("join_graph_version")
