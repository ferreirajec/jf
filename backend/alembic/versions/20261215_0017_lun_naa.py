"""The SCSI id (naa / eui) of storage LUNs, for arrays whose id is not derived from the
serial number (HPE Alletra, Primera, 3PAR, Nimble)

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("storage_luns") as batch:
        batch.add_column(sa.Column("naa", sa.String(64)))
        batch.create_index("ix_storage_luns_naa", ["naa"])


def downgrade() -> None:
    with op.batch_alter_table("storage_luns") as batch:
        batch.drop_index("ix_storage_luns_naa")
        batch.drop_column("naa")
