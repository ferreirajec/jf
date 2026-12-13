"""credentials in HashiCorp Vault

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-13
"""

import sqlalchemy as sa

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.add_column(sa.Column("vault_mount", sa.String(128), nullable=True))
        batch.add_column(sa.Column("vault_path", sa.String(255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.drop_column("vault_path")
        batch.drop_column("vault_mount")
