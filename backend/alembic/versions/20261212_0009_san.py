"""Fibre Channel SAN: switches, ports, logins and active zoning

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _owned(name: str, *columns: sa.Column) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer(),
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        *columns,
        sa.Column(
            "discovered_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(f"ix_{name}_device_id", name, ["device_id"])


def upgrade() -> None:
    _owned(
        "san_switches",
        sa.Column("switch_wwn", sa.String(32), nullable=True),
        sa.Column("domain_id", sa.Integer(), nullable=True),
        sa.Column("zoneset", sa.String(255), nullable=True),
        sa.Column("fabrics", sa.JSON(), nullable=False),
    )
    op.create_index("ix_san_switches_switch_wwn", "san_switches", ["switch_wwn"])
    _owned(
        "san_ports",
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("index", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(64), nullable=True),
        sa.Column("online", sa.Boolean(), nullable=False),
        sa.Column("port_type", sa.String(8), nullable=True),
        sa.Column("speed", sa.String(16), nullable=True),
        sa.Column("wwpn", sa.String(32), nullable=True),
        sa.Column("vsan", sa.Integer(), nullable=True),
        sa.Column("neighbor", sa.String(255), nullable=True),
        sa.Column("port_channel", sa.String(64), nullable=True),
        sa.Column("detail", sa.String(255), nullable=True),
        sa.Column("crc_errors", sa.Integer(), nullable=True),
        sa.Column("link_failures", sa.Integer(), nullable=True),
        sa.Column("sync_losses", sa.Integer(), nullable=True),
        sa.Column("signal_losses", sa.Integer(), nullable=True),
    )
    _owned(
        "san_logins",
        sa.Column("port", sa.String(64), nullable=True),
        sa.Column("wwpn", sa.String(32), nullable=False),
        sa.Column("wwnn", sa.String(32), nullable=True),
        sa.Column("fcid", sa.String(16), nullable=True),
        sa.Column("vsan", sa.Integer(), nullable=True),
        sa.Column("fabric", sa.String(32), nullable=True),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("alias", sa.String(255), nullable=True),
        sa.Column("symbolic", sa.String(255), nullable=True),
        sa.Column("vendor", sa.String(64), nullable=True),
    )
    op.create_index("ix_san_logins_wwpn", "san_logins", ["wwpn"])
    op.create_index("ix_san_logins_fabric", "san_logins", ["fabric"])
    _owned(
        "san_zones",
        sa.Column("zoneset", sa.String(255), nullable=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("vsan", sa.Integer(), nullable=True),
        sa.Column("members", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    for name in ("san_zones", "san_logins", "san_ports", "san_switches"):
        op.drop_table(name)
