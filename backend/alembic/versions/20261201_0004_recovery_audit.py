"""Record authenticated container recovery attempts.

Revision ID: 20261201_0004
Revises: 20261201_0003
Create Date: 2026-12-01
"""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0004"
down_revision = "20261201_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "recovery_attempts",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "incident_id",
            sa.String(length=36),
            sa.ForeignKey("incidents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("container_id", sa.String(length=128), nullable=False),
        sa.Column("container_name", sa.String(length=255), nullable=False),
        sa.Column("operation", sa.String(length=32), nullable=False),
        sa.Column("initiated_by", sa.String(length=128), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(length=24), nullable=False),
        sa.Column("before_status", sa.String(length=32), nullable=True),
        sa.Column("after_status", sa.String(length=32), nullable=True),
        sa.Column("verification", sa.String(length=32), nullable=True),
        sa.Column("message", sa.String(length=500), nullable=False),
    )
    op.create_index(
        "ix_recovery_attempts_incident_created",
        "recovery_attempts",
        ["incident_id", "requested_at"],
    )
    op.create_index(
        "ix_recovery_attempts_container_created",
        "recovery_attempts",
        ["container_id", "requested_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_recovery_attempts_container_created", table_name="recovery_attempts")
    op.drop_index("ix_recovery_attempts_incident_created", table_name="recovery_attempts")
    op.drop_table("recovery_attempts")
