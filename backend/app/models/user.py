import enum
from datetime import datetime

from sqlalchemy import DateTime, Enum, String, false, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class Role(enum.StrEnum):
    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"
    NETWORK_ENGINEER = "network-engineer"
    STORAGE_ENGINEER = "storage-engineer"
    AUTOMATION = "automation"
    AUDITOR = "auditor"  # read-only, plus the audit trail


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    full_name: Mapped[str | None] = mapped_column(String(128))
    password_hash: Mapped[str] = mapped_column(String(128))
    role: Mapped[Role] = mapped_column(
        Enum(Role, values_callable=lambda e: [m.value for m in e], native_enum=False)
    )
    is_active: Mapped[bool] = mapped_column(default=True)
    # Must set a new password before doing anything else (initial admin, password reset).
    must_change_password: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Part of every token: raising it ends all the user's sessions (password change, disable).
    token_version: Mapped[int] = mapped_column(default=0, server_default="0")
    failed_logins: Mapped[int] = mapped_column(default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
