"""Version semantic models against their exact snapshot and join graph."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
FK = "fk_metadata_release_semantic_version_id_semantic_version"


def upgrade() -> None:
    op.create_table(
        "semantic_version",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("datasource_id", sa.String(64), nullable=False),
        sa.Column(
            "snapshot_id", sa.BigInteger, sa.ForeignKey("metadata_snapshot.id"), nullable=False
        ),
        sa.Column(
            "join_graph_version_id",
            sa.BigInteger,
            sa.ForeignKey("join_graph_version.id"),
            nullable=False,
        ),
        sa.Column("model_name", sa.String(128), nullable=False),
        sa.Column("content_hash", sa.CHAR(64), nullable=False),
        sa.Column("git_commit", sa.String(40)),
        sa.Column("definitions", JSONB, nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("trace_id", sa.String(64)),
        sa.UniqueConstraint(
            "datasource_id", "snapshot_id", "join_graph_version_id", "content_hash"
        ),
    )
    op.execute(
        "CREATE TRIGGER semantic_version_immutable BEFORE UPDATE OR DELETE "
        "ON semantic_version FOR EACH ROW EXECUTE FUNCTION metadata_snapshot_immutable()"
    )
    op.create_foreign_key(
        FK, "metadata_release", "semantic_version", ["semantic_version_id"], ["id"]
    )


def downgrade() -> None:
    op.drop_constraint(FK, "metadata_release", type_="foreignkey")
    op.drop_table("semantic_version")
