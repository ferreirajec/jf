"""health sensors, SSH collection settings, generic credential username

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "health_sensors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer(),
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("value", sa.Float(), nullable=True),
        sa.Column("unit", sa.String(16), nullable=True),
        sa.Column("threshold_warning", sa.Float(), nullable=True),
        sa.Column("threshold_critical", sa.Float(), nullable=True),
        sa.Column("ent_index", sa.Integer(), nullable=True),
        sa.Column(
            "collected_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_health_sensors_device_id", "health_sensors", ["device_id"])

    with op.batch_alter_table("devices") as batch:
        batch.add_column(sa.Column("ssh_credential_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("ssh_port", sa.Integer(), server_default="22", nullable=False))
        batch.add_column(sa.Column("ssh_platform", sa.String(32), nullable=True))
        batch.add_column(
            sa.Column("health_status", sa.String(16), server_default="unknown", nullable=False)
        )
        batch.add_column(sa.Column("health_checked_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_foreign_key(
            "fk_devices_ssh_credential_id",
            "credentials",
            ["ssh_credential_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_index("ix_devices_ssh_credential_id", ["ssh_credential_id"])
        batch.create_index("ix_devices_health_status", ["health_status"])

    with op.batch_alter_table("credentials") as batch:
        batch.alter_column("snmp_username", new_column_name="username", existing_type=sa.String(64))


def downgrade() -> None:
    with op.batch_alter_table("devices") as batch:
        batch.drop_index("ix_devices_health_status")
        batch.drop_index("ix_devices_ssh_credential_id")
        batch.drop_constraint("fk_devices_ssh_credential_id", type_="foreignkey")
        for column in (
            "health_checked_at",
            "health_status",
            "ssh_platform",
            "ssh_port",
            "ssh_credential_id",
        ):
            batch.drop_column(column)
    # SSH credentials cannot exist before this revision.
    op.execute("DELETE FROM credentials WHERE kind = 'ssh'")
    with op.batch_alter_table("credentials") as batch:
        batch.alter_column("username", new_column_name="snmp_username", existing_type=sa.String(64))
    op.drop_index("ix_health_sensors_device_id", table_name="health_sensors")
    op.drop_table("health_sensors")
