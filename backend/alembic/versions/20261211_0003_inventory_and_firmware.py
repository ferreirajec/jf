"""inventory items, firmware changes and baselines

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _device_fk() -> sa.Column:
    return sa.Column(
        "device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "inventory_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        _device_fk(),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("ent_index", sa.Integer(), nullable=False),
        sa.Column("parent_index", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("serial_number", sa.String(128), nullable=True),
        sa.Column("hardware_rev", sa.String(64), nullable=True),
        sa.Column("firmware_rev", sa.String(64), nullable=True),
        sa.Column("software_rev", sa.String(64), nullable=True),
        sa.Column("manufacturer", sa.String(128), nullable=True),
        sa.Column("is_fru", sa.Boolean(), nullable=True),
        sa.Column("port", sa.String(128), nullable=True),
        _now("discovered_at"),
    )
    op.create_index("ix_inventory_items_device_id", "inventory_items", ["device_id"])
    op.create_index("ix_inventory_items_serial_number", "inventory_items", ["serial_number"])

    op.create_table(
        "firmware_changes",
        sa.Column("id", sa.Integer(), primary_key=True),
        _device_fk(),
        sa.Column("previous_version", sa.String(64), nullable=True),
        sa.Column("new_version", sa.String(64), nullable=False),
        sa.Column(
            "discovery_run_id",
            sa.Integer(),
            sa.ForeignKey("discovery_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        _now("detected_at"),
    )
    op.create_index("ix_firmware_changes_device_id", "firmware_changes", ["device_id"])

    op.create_table(
        "firmware_baselines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("vendor", sa.String(64), nullable=False),
        sa.Column("model_pattern", sa.String(128), nullable=True),
        sa.Column("device_type", sa.String(32), nullable=True),
        sa.Column("approved_versions", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        _now("created_at"),
        _now("updated_at"),
    )


def downgrade() -> None:
    op.drop_table("firmware_baselines")
    op.drop_index("ix_firmware_changes_device_id", table_name="firmware_changes")
    op.drop_table("firmware_changes")
    op.drop_index("ix_inventory_items_serial_number", table_name="inventory_items")
    op.drop_index("ix_inventory_items_device_id", table_name="inventory_items")
    op.drop_table("inventory_items")
