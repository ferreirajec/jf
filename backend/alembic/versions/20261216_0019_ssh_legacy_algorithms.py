"""Per device: allow legacy SSH algorithms (SHA-1 key exchange, ssh-rsa, 3DES, MD5) for
old switches that know nothing newer

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("devices") as batch:
        batch.add_column(
            sa.Column("ssh_legacy_algorithms", sa.Boolean(), server_default="0", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("devices") as batch:
        batch.drop_column("ssh_legacy_algorithms")
