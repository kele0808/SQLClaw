"""Link scheduled and manual schema checks to durable queue jobs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0010"
down_revision = "0009b"


def upgrade() -> None:
    op.create_table(
        "metadata_reconciliation",
        sa.Column("job_id", sa.BigInteger, sa.ForeignKey("jobs.id"), primary_key=True),
        sa.Column("datasource_id", sa.String(64), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("trace_id", sa.String(64), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("outcome", sa.String(32)),
        sa.Column("release_id", sa.BigInteger, sa.ForeignKey("metadata_release.id")),
        sa.Column("from_snapshot_id", sa.BigInteger, sa.ForeignKey("metadata_snapshot.id")),
        sa.Column("to_snapshot_id", sa.BigInteger, sa.ForeignKey("metadata_snapshot.id")),
        sa.Column("mapping_ids", JSONB),
        sa.Column("change_count", sa.Integer),
        sa.Column("stale_count", sa.Integer),
        sa.Column("example_count", sa.Integer),
        sa.UniqueConstraint("datasource_id", "trigger", "request_key", name="uq_reconcile_key"),
        sa.CheckConstraint("trigger IN ('DAILY', 'MANUAL')", name="trigger"),
        sa.CheckConstraint("outcome IN ('CHECKED', 'NO_ACTIVE_RELEASE')", name="outcome"),
    )


def downgrade() -> None:
    op.drop_table("metadata_reconciliation")
