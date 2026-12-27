"""Individual table access. Existing principals start with no grants."""

import sqlalchemy as sa
from alembic import op

revision = "0008a"
down_revision = "0008"


def upgrade() -> None:
    op.create_table(
        "table_access_request",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("principal_id", sa.BigInteger, sa.ForeignKey("principal.id"), nullable=False),
        sa.Column("tenant_id", sa.Integer, nullable=False),
        sa.Column("datasource_id", sa.String(64), nullable=False),
        sa.Column(
            "table_uuid",
            sa.Uuid,
            sa.ForeignKey("metadata_object_identity.object_uuid"),
            nullable=False,
        ),
        sa.Column("table_name", sa.String(300), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.String, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("reviewed_by", sa.BigInteger, sa.ForeignKey("principal.id")),
        sa.Column("review_reason", sa.String),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.BigInteger, sa.ForeignKey("principal.id")),
        sa.Column("revoke_reason", sa.String),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('PENDING','APPROVED','DENIED','REVOKED')", name="status"),
        sa.CheckConstraint(
            "reviewed_by <> principal_id AND revoked_by <> principal_id", name="independent_review"
        ),
    )
    op.create_index(
        "uq_open_table_request",
        "table_access_request",
        ["principal_id", "tenant_id", "datasource_id", "table_uuid"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING','APPROVED')"),
    )
    op.create_index("ix_table_review", "table_access_request", ["tenant_id", "datasource_id", "id"])


def downgrade() -> None:
    op.drop_table("table_access_request")
