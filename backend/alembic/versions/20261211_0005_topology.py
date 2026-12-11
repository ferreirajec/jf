"""CDP neighbours and saved topology positions

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("device_neighbors") as batch:
        batch.add_column(sa.Column("remote_platform", sa.String(128), nullable=True))
        batch.add_column(sa.Column("protocol", sa.String(8), server_default="lldp", nullable=False))
    op.create_table(
        "topology_positions",
        sa.Column("key", sa.String(300), primary_key=True),
        sa.Column("x", sa.Float(), nullable=False),
        sa.Column("y", sa.Float(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("topology_positions")
    with op.batch_alter_table("device_neighbors") as batch:
        batch.drop_column("protocol")
        batch.drop_column("remote_platform")
