"""Store structured AI analysis for incidents.

Revision ID: 20261201_0003
Revises: 20261201_0002
Create Date: 2026-12-01
"""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0003"
down_revision = "20261201_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "incident_analyses",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "incident_id",
            sa.String(length=36),
            sa.ForeignKey("incidents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("analysis_json", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_incident_analyses_incident_created",
        "incident_analyses",
        ["incident_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_incident_analyses_incident_created", table_name="incident_analyses")
    op.drop_table("incident_analyses")
