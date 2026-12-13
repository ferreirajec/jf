"""compute inventory from virtualisation managers; ONTAP LUN serial numbers

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "compute_networks",
    "compute_datastores",
    "compute_vms",
    "compute_hosts",
    "compute_clusters",
)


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
        sa.Column("datacenter", sa.String(255), nullable=True),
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
        "compute_clusters",
        sa.Column("host_count", sa.Integer(), nullable=True),
        sa.Column("cpu_mhz", sa.BigInteger(), nullable=True),
        sa.Column("memory_bytes", sa.BigInteger(), nullable=True),
        sa.Column("ha_enabled", sa.Boolean(), nullable=True),
        sa.Column("drs_enabled", sa.Boolean(), nullable=True),
    )
    _owned(
        "compute_hosts",
        sa.Column("cluster", sa.String(255), nullable=True),
        sa.Column("uuid", sa.String(64), nullable=True),
        sa.Column("vendor", sa.String(128), nullable=True),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("serial_number", sa.String(128), nullable=True),
        sa.Column("cpu_model", sa.String(128), nullable=True),
        sa.Column("cpu_sockets", sa.Integer(), nullable=True),
        sa.Column("cpu_cores", sa.Integer(), nullable=True),
        sa.Column("cpu_threads", sa.Integer(), nullable=True),
        sa.Column("cpu_mhz", sa.Integer(), nullable=True),
        sa.Column("memory_bytes", sa.BigInteger(), nullable=True),
        sa.Column("hypervisor", sa.String(128), nullable=True),
        sa.Column("version", sa.String(64), nullable=True),
        sa.Column("connection_state", sa.String(32), nullable=True),
        sa.Column("power_state", sa.String(32), nullable=True),
        sa.Column("maintenance", sa.Boolean(), nullable=False),
        sa.Column("management_ip", sa.String(45), nullable=True),
        sa.Column("vm_count", sa.Integer(), nullable=False),
        sa.Column("nics", sa.JSON(), nullable=False),
        sa.Column("hbas", sa.JSON(), nullable=False),
    )
    op.create_index("ix_compute_hosts_serial_number", "compute_hosts", ["serial_number"])
    _owned(
        "compute_vms",
        sa.Column("uuid", sa.String(64), nullable=True),
        sa.Column("instance_uuid", sa.String(64), nullable=True),
        sa.Column("host", sa.String(255), nullable=True),
        sa.Column("cluster", sa.String(255), nullable=True),
        sa.Column("folder", sa.String(512), nullable=True),
        sa.Column("power_state", sa.String(32), nullable=True),
        sa.Column("template", sa.Boolean(), nullable=False),
        sa.Column("guest_os", sa.String(255), nullable=True),
        sa.Column("guest_hostname", sa.String(255), nullable=True),
        sa.Column("ip_addresses", sa.JSON(), nullable=False),
        sa.Column("cpu_count", sa.Integer(), nullable=True),
        sa.Column("memory_bytes", sa.BigInteger(), nullable=True),
        sa.Column("provisioned_bytes", sa.BigInteger(), nullable=True),
        sa.Column("used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("tools_status", sa.String(64), nullable=True),
        sa.Column("version", sa.String(32), nullable=True),
        sa.Column("nics", sa.JSON(), nullable=False),
        sa.Column("disks", sa.JSON(), nullable=False),
        sa.Column("datastores", sa.JSON(), nullable=False),
        sa.Column("networks", sa.JSON(), nullable=False),
    )
    op.create_index("ix_compute_vms_uuid", "compute_vms", ["uuid"])
    op.create_index("ix_compute_vms_host", "compute_vms", ["host"])
    op.create_index("ix_compute_vms_power_state", "compute_vms", ["power_state"])
    _owned(
        "compute_datastores",
        sa.Column("kind", sa.String(32), nullable=True),
        sa.Column("capacity_bytes", sa.BigInteger(), nullable=True),
        sa.Column("free_bytes", sa.BigInteger(), nullable=True),
        sa.Column("url", sa.String(512), nullable=True),
        sa.Column("accessible", sa.Boolean(), nullable=True),
        sa.Column("remote_host", sa.String(255), nullable=True),
        sa.Column("remote_path", sa.String(512), nullable=True),
        sa.Column("devices", sa.JSON(), nullable=False),
        sa.Column("hosts", sa.JSON(), nullable=False),
        sa.Column("vm_count", sa.Integer(), nullable=False),
    )
    _owned(
        "compute_networks",
        sa.Column("kind", sa.String(32), nullable=True),
        sa.Column("switch", sa.String(255), nullable=True),
        sa.Column("vlan", sa.String(64), nullable=True),
        sa.Column("hosts", sa.JSON(), nullable=False),
        sa.Column("vm_count", sa.Integer(), nullable=False),
    )
    with op.batch_alter_table("storage_luns") as batch:
        batch.add_column(sa.Column("serial_number", sa.String(64), nullable=True))
    # devices.device_type gains "hypervisor": the column is a plain VARCHAR(10) without a
    # CHECK constraint (non-native enum), so no change is needed.


def downgrade() -> None:
    with op.batch_alter_table("storage_luns") as batch:
        batch.drop_column("serial_number")
    for name in TABLES:
        op.drop_table(name)
