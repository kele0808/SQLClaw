"""Backfill owned conversation cursors and retain the requested SQL visibility."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008b"


def upgrade() -> None:
    op.create_table(
        "conversation",
        sa.Column("conversation_id", sa.String(40), primary_key=True),
        sa.Column("principal_id", sa.BigInteger, nullable=False),
        sa.Column("tenant_id", sa.Integer, nullable=False),
        sa.Column("datasource_id", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_query_id", sa.String(40), nullable=False),
    )
    # Group by the complete owner. If one historic ID spans owners the primary
    # key aborts this migration instead of assigning another user's history.
    op.execute("""
        INSERT INTO conversation
            (conversation_id, principal_id, tenant_id, datasource_id, created_at, last_query_id)
        SELECT conversation_id, principal_id, tenant_id, datasource_id, min(created_at),
               (array_agg(query_id ORDER BY turn_index DESC, created_at DESC, query_id DESC))[1]
        FROM query_execution WHERE conversation_id IS NOT NULL
        GROUP BY conversation_id, principal_id, tenant_id, datasource_id
    """)
    op.create_foreign_key(
        "fk_query_execution_conversation_id_conversation",
        "query_execution",
        "conversation",
        ["conversation_id"],
        ["conversation_id"],
    )
    # Historical rows have no evidence that the user opted into SQL display.
    op.add_column(
        "query_execution",
        sa.Column("explain_sql", sa.Boolean, server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("query_execution", "explain_sql")
    op.drop_constraint(
        "fk_query_execution_conversation_id_conversation", "query_execution", type_="foreignkey"
    )
    op.drop_table("conversation")
