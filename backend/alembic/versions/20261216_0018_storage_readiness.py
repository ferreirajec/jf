"""The results of the storage update-readiness checks (manual and scheduled)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "storage_readiness",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer,
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "checked_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("ready", sa.Boolean, nullable=False),
        sa.Column("errors", sa.Integer, nullable=False),
        sa.Column("warnings", sa.Integer, nullable=False),
        sa.Column("summary", sa.String(255), nullable=False),
        sa.Column("checks", sa.JSON, nullable=False),
        sa.Column("failure", sa.Text),
    )
    op.create_index("ix_storage_readiness_device_id", "storage_readiness", ["device_id"])
    op.create_index("ix_storage_readiness_checked_at", "storage_readiness", ["checked_at"])


def downgrade() -> None:
    op.drop_index("ix_storage_readiness_checked_at", "storage_readiness")
    op.drop_index("ix_storage_readiness_device_id", "storage_readiness")
    op.drop_table("storage_readiness")
