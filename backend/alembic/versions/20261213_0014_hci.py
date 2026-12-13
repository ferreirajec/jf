"""HPE SimpliVity federations: OmniStack clusters, nodes and datastores

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("hci_datastores", "hci_hosts", "hci_clusters")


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
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("ref", sa.String(128), nullable=True),
        *columns,
        sa.Column(
            "discovered_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(f"ix_{name}_device_id", name, ["device_id"])
    op.create_index(f"ix_{name}_name", name, ["name"])


def upgrade() -> None:
    _owned(
        "hci_clusters",
        sa.Column("datacenter", sa.String(255), nullable=True),
        sa.Column("version", sa.String(64), nullable=True),
        sa.Column("hypervisor_type", sa.String(32), nullable=True),
        sa.Column("members", sa.JSON(), nullable=False),
        sa.Column("arbiter_address", sa.String(255), nullable=True),
        sa.Column("arbiter_configured", sa.Boolean(), nullable=True),
        sa.Column("arbiter_required", sa.Boolean(), nullable=True),
        sa.Column("arbiter_connected", sa.Boolean(), nullable=True),
        sa.Column("upgrade_state", sa.String(32), nullable=True),
        sa.Column("allocated_bytes", sa.BigInteger(), nullable=True),
        sa.Column("used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("free_bytes", sa.BigInteger(), nullable=True),
        sa.Column("stored_vm_data_bytes", sa.BigInteger(), nullable=True),
        sa.Column("capacity_savings_bytes", sa.BigInteger(), nullable=True),
        sa.Column("efficiency_ratio", sa.String(32), nullable=True),
        sa.Column("deduplication_ratio", sa.String(32), nullable=True),
        sa.Column("compression_ratio", sa.String(32), nullable=True),
        sa.Column("time_zone", sa.String(64), nullable=True),
    )
    _owned(
        "hci_hosts",
        sa.Column("cluster", sa.String(255), nullable=True),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("version", sa.String(64), nullable=True),
        sa.Column("state", sa.String(32), nullable=True),
        sa.Column("upgrade_state", sa.String(32), nullable=True),
        sa.Column("can_rollback", sa.Boolean(), nullable=True),
        sa.Column("current_feature_level", sa.Integer(), nullable=True),
        sa.Column("potential_feature_level", sa.Integer(), nullable=True),
        sa.Column("management_ip", sa.String(45), nullable=True),
        sa.Column("storage_ip", sa.String(45), nullable=True),
        sa.Column("federation_ip", sa.String(45), nullable=True),
        sa.Column("virtual_controller_name", sa.String(255), nullable=True),
        sa.Column("hypervisor_management_system", sa.String(255), nullable=True),
        sa.Column("hypervisor_management_system_name", sa.String(255), nullable=True),
        sa.Column("compute_cluster_name", sa.String(255), nullable=True),
        sa.Column("allocated_bytes", sa.BigInteger(), nullable=True),
        sa.Column("used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("free_bytes", sa.BigInteger(), nullable=True),
        sa.Column("serial_number", sa.String(128), nullable=True),
        sa.Column("manufacturer", sa.String(128), nullable=True),
        sa.Column("firmware_revision", sa.String(64), nullable=True),
        sa.Column("hardware_status", sa.String(32), nullable=True),
        sa.Column("raid_status", sa.String(32), nullable=True),
        sa.Column("battery_status", sa.String(32), nullable=True),
        sa.Column("disks", sa.JSON(), nullable=False),
        sa.Column("hardware_error", sa.String(500), nullable=True),
    )
    op.create_index("ix_hci_hosts_serial_number", "hci_hosts", ["serial_number"])
    _owned(
        "hci_datastores",
        sa.Column("cluster", sa.String(255), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("policy", sa.String(255), nullable=True),
        sa.Column("single_replica", sa.Boolean(), nullable=True),
        sa.Column("mount_directory", sa.String(500), nullable=True),
    )


def downgrade() -> None:
    for name in TABLES:
        op.drop_table(name)
