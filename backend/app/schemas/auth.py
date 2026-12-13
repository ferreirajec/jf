from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.user import Role


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    full_name: str | None
    role: Role
    is_active: bool
    must_change_password: bool = False
    locked_until: datetime | None = None  # only while the lock lasts
    last_login_at: datetime | None = None
    password_changed_at: datetime | None = None
    created_at: datetime | None = None

    @field_validator("locked_until")
    @classmethod
    def _current_lock(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        aware = value if value.tzinfo else value.replace(tzinfo=UTC)
        return aware if aware > datetime.now(UTC) else None


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    full_name: str | None = Field(default=None, max_length=128)
    password: str = Field(min_length=1, max_length=128)  # policy: PASSWORD_MIN_LENGTH...
    role: Role = Role.VIEWER
    # A temporary password given to a person: they set their own at the first login.
    # Off by default for API callers creating service accounts.
    must_change_password: bool = False


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, max_length=128)
    role: Role | None = None
    is_active: bool | None = None

    @field_validator("role", "is_active")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("may not be null")
        return value


class PasswordReset(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    must_change_password: bool = True


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)
