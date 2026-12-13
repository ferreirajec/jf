"""Switch port VLAN configuration and MAC address tables of Ethernet switches

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "switch_ports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("mode", sa.String(16)),
        sa.Column("access_vlan", sa.Integer()),
        sa.Column("native_vlan", sa.Integer()),
        sa.Column("allowed_vlans", sa.Text()),
        sa.Column("voice_vlan", sa.Integer()),
    )
    op.create_index("ix_switch_ports_device_id", "switch_ports", ["device_id"])
    op.create_table(
        "mac_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("mac", sa.String(17), nullable=False),
        sa.Column("port", sa.String(128), nullable=False),
        sa.Column("vlan", sa.Integer()),
        sa.Column("static", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_mac_entries_device_id", "mac_entries", ["device_id"])
    op.create_index("ix_mac_entries_mac", "mac_entries", ["mac"])


def downgrade() -> None:
    op.drop_table("mac_entries")
    op.drop_table("switch_ports")
