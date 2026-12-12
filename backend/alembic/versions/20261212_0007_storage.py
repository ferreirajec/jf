"""API credentials on devices and storage inventory (pools, SVMs, volumes, LUNs)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _common(table: str, *columns: sa.Column) -> None:
    op.create_table(
        table,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "device_id",
            sa.Integer(),
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("uuid", sa.String(64), nullable=True),
        sa.Column("state", sa.String(32), nullable=True),
        sa.Column(
            "discovered_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        *columns,
    )
    op.create_index(f"ix_{table}_device_id", table, ["device_id"])


def upgrade() -> None:
    with op.batch_alter_table("devices") as batch:
        batch.add_column(sa.Column("api_credential_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("api_port", sa.Integer(), server_default="443", nullable=False))
        batch.add_column(sa.Column("api_platform", sa.String(32), nullable=True))
        batch.add_column(
            sa.Column("api_verify_tls", sa.Boolean(), server_default="1", nullable=False)
        )
        batch.create_index("ix_devices_api_credential_id", ["api_credential_id"])
        batch.create_foreign_key(
            "fk_devices_api_credential_id",
            "credentials",
            ["api_credential_id"],
            ["id"],
            ondelete="RESTRICT",
        )
    _common(
        "storage_pools",
        sa.Column("node", sa.String(255), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("available_bytes", sa.BigInteger(), nullable=True),
    )
    _common("storage_svms", sa.Column("protocols", sa.JSON(), nullable=False))
    _common(
        "storage_volumes",
        sa.Column("svm", sa.String(255), nullable=True),
        sa.Column("pool", sa.String(255), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("available_bytes", sa.BigInteger(), nullable=True),
        sa.Column("nas_path", sa.String(255), nullable=True),
        sa.Column("export_policy", sa.String(255), nullable=True),
        sa.Column("is_svm_root", sa.Boolean(), nullable=False),
    )
    _common(
        "storage_luns",
        sa.Column("svm", sa.String(255), nullable=True),
        sa.Column("volume", sa.String(255), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("os_type", sa.String(32), nullable=True),
        sa.Column("igroups", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    for table in ("storage_luns", "storage_volumes", "storage_svms", "storage_pools"):
        op.drop_table(table)
    with op.batch_alter_table("devices") as batch:
        batch.drop_constraint("fk_devices_api_credential_id", type_="foreignkey")
        batch.drop_index("ix_devices_api_credential_id")
        batch.drop_column("api_verify_tls")
        batch.drop_column("api_platform")
        batch.drop_column("api_port")
        batch.drop_column("api_credential_id")
    # Without the column nothing can use an API credential any more.
    op.execute("DELETE FROM credentials WHERE kind = 'api'")
