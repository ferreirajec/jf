"""Host VMkernel ports and the storage arrays' data interfaces (LIFs), for the iSCSI and
VLAN view of the data center diagram

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing rows get an empty list; every discovery rewrites them.
    with op.batch_alter_table("compute_hosts") as batch:
        batch.add_column(sa.Column("vmkernels", sa.JSON(), nullable=False, server_default="[]"))
    with op.batch_alter_table("storage_svms") as batch:
        batch.add_column(sa.Column("interfaces", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    with op.batch_alter_table("storage_svms") as batch:
        batch.drop_column("interfaces")
    with op.batch_alter_table("compute_hosts") as batch:
        batch.drop_column("vmkernels")
