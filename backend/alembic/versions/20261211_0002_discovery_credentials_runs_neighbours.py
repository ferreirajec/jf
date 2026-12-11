"""discovery: credentials, runs, neighbours

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ts(name: str, nullable: bool = False, default: bool = True) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if default else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "credentials",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("snmp-v2c", "snmp-v3", name="credentialkind", native_enum=False),
            nullable=False,
        ),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("snmp_username", sa.String(64), nullable=True),
        sa.Column("auth_protocol", sa.String(16), nullable=True),
        sa.Column("priv_protocol", sa.String(16), nullable=True),
        sa.Column("context_name", sa.String(64), nullable=True),
        sa.Column("secret", sa.Text(), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
    )
    op.create_index("ix_credentials_name", "credentials", ["name"], unique=True)

    with op.batch_alter_table("devices") as batch:
        batch.add_column(sa.Column("credential_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("snmp_port", sa.Integer(), server_default="161", nullable=False))
        batch.add_column(sa.Column("sys_name", sa.String(255), nullable=True))
        batch.add_column(sa.Column("sys_description", sa.Text(), nullable=True))
        batch.add_column(sa.Column("sys_object_id", sa.String(128), nullable=True))
        batch.add_column(sa.Column("sys_location", sa.String(255), nullable=True))
        batch.add_column(sa.Column("uptime_seconds", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("discovery_plugin", sa.String(64), nullable=True))
        batch.add_column(_ts("last_discovered_at", nullable=True, default=False))
        batch.add_column(sa.Column("last_discovery_error", sa.Text(), nullable=True))
        batch.create_foreign_key(
            "fk_devices_credential_id",
            "credentials",
            ["credential_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_index("ix_devices_credential_id", ["credential_id"])

    op.create_table(
        "discovery_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer(),
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum("pending", "running", "success", "failed", name="runstatus", native_enum=False),
            nullable=False,
        ),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column(
            "requested_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("plugin", sa.String(64), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        _ts("created_at"),
        _ts("started_at", nullable=True, default=False),
        _ts("finished_at", nullable=True, default=False),
    )
    op.create_index("ix_discovery_runs_device_id", "discovery_runs", ["device_id"])

    op.create_table(
        "device_neighbors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer(),
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("local_port", sa.String(128), nullable=True),
        sa.Column("remote_system_name", sa.String(255), nullable=True),
        sa.Column("remote_port", sa.String(128), nullable=True),
        sa.Column("remote_port_description", sa.String(255), nullable=True),
        sa.Column("remote_chassis_id", sa.String(128), nullable=True),
        sa.Column("remote_management_ip", sa.String(45), nullable=True),
        sa.Column("remote_system_description", sa.Text(), nullable=True),
        sa.Column(
            "remote_device_id",
            sa.Integer(),
            sa.ForeignKey("devices.id", ondelete="SET NULL"),
            nullable=True,
        ),
        _ts("discovered_at"),
    )
    op.create_index("ix_device_neighbors_device_id", "device_neighbors", ["device_id"])
    op.create_index(
        "ix_device_neighbors_remote_device_id", "device_neighbors", ["remote_device_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_device_neighbors_remote_device_id", table_name="device_neighbors")
    op.drop_index("ix_device_neighbors_device_id", table_name="device_neighbors")
    op.drop_table("device_neighbors")
    op.drop_index("ix_discovery_runs_device_id", table_name="discovery_runs")
    op.drop_table("discovery_runs")
    with op.batch_alter_table("devices") as batch:
        batch.drop_index("ix_devices_credential_id")
        batch.drop_constraint("fk_devices_credential_id", type_="foreignkey")
        for column in (
            "last_discovery_error",
            "last_discovered_at",
            "discovery_plugin",
            "uptime_seconds",
            "sys_location",
            "sys_object_id",
            "sys_description",
            "sys_name",
            "snmp_port",
            "credential_id",
        ):
            batch.drop_column(column)
    op.drop_index("ix_credentials_name", table_name="credentials")
    op.drop_table("credentials")
