from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbSession, require_roles
from app.core.config import get_settings
from app.core.security import (
    create_token,
    decode_claims,
    hash_password,
    password_problem,
    verify_password,
)
from app.models.user import Role, User
from app.schemas.auth import (
    PasswordChange,
    PasswordReset,
    RefreshRequest,
    TokenPair,
    UserCreate,
    UserOut,
    UserUpdate,
)

router = APIRouter(prefix="/auth", tags=["auth"])
admin_only = require_roles()

# The same answer for every failed login: it tells nobody whether the user exists, the
# password was wrong or the account is locked.
LOGIN_FAILED = "Incorrect username or password, or the account is temporarily locked"
# Compared against when the user does not exist, so that answer takes as long.
_DUMMY_HASH = hash_password("dummy-password-for-timing")


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    # SQLite gives naive datetimes back.
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _tokens_for(user: User) -> TokenPair:
    sub = str(user.id)
    return TokenPair(
        access_token=create_token(sub, "access", user.token_version),
        refresh_token=create_token(sub, "refresh", user.token_version),
    )


def _check_password(password: str, username: str) -> None:
    problem = password_problem(password, username)
    if problem:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, problem)


def _set_password(user: User, password: str, must_change: bool) -> None:
    user.password_hash = hash_password(password)
    user.password_changed_at = _now()
    user.must_change_password = must_change
    user.token_version += 1  # every existing session ends
    user.failed_logins = 0
    user.locked_until = None


@router.post("/login", response_model=TokenPair)
async def login(db: DbSession, form: Annotated[OAuth2PasswordRequestForm, Depends()]) -> TokenPair:
    settings = get_settings()
    user = await db.scalar(select(User).where(User.username == form.username))
    if user is None:
        verify_password(form.password, _DUMMY_HASH)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, LOGIN_FAILED)
    locked_until = _aware(user.locked_until)
    if locked_until and locked_until > _now():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, LOGIN_FAILED)
    if not verify_password(form.password, user.password_hash) or not user.is_active:
        user.failed_logins += 1
        if settings.login_max_failures and user.failed_logins >= settings.login_max_failures:
            user.locked_until = _now() + timedelta(minutes=settings.login_lockout_minutes)
            user.failed_logins = 0
        await db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, LOGIN_FAILED)
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = _now()
    await db.commit()
    return _tokens_for(user)


@router.post("/refresh", response_model=TokenPair)
async def refresh(db: DbSession, body: RefreshRequest) -> TokenPair:
    invalid = HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    try:
        claims = decode_claims(body.refresh_token, "refresh")
        user = await db.get(User, int(claims["sub"]))
    except (jwt.InvalidTokenError, ValueError, KeyError):
        raise invalid from None
    if user is None or not user.is_active or claims.get("ver", 0) != user.token_version:
        raise invalid
    return _tokens_for(user)


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> User:
    return user


@router.post("/password", response_model=TokenPair)
async def change_password(db: DbSession, user: CurrentUser, body: PasswordChange) -> TokenPair:
    """Change one's own password. Every session ends; the new tokens keep this one going."""
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The current password is wrong")
    if body.new_password == body.current_password:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "The new password must be different"
        )
    _check_password(body.new_password, user.username)
    _set_password(user, body.new_password, must_change=False)
    await db.commit()
    return _tokens_for(user)


# --- user management (admin) ----------------------------------------------------------------


async def _get_user(db: DbSession, user_id: int) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return user


async def _other_active_admins(db: DbSession, user: User) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(User)
            .where(User.role == Role.ADMIN, User.is_active.is_(True), User.id != user.id)
        )
        or 0
    )


@router.get("/users", response_model=list[UserOut], dependencies=[admin_only])
async def list_users(db: DbSession) -> list[User]:
    return list(await db.scalars(select(User).order_by(User.username)))


@router.post(
    "/users",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[admin_only],
)
async def create_user(db: DbSession, body: UserCreate) -> User:
    if await db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Username already exists")
    _check_password(body.password, body.username)
    user = User(
        username=body.username,
        full_name=body.full_name,
        password_hash=hash_password(body.password),
        role=body.role,
        must_change_password=body.must_change_password,
        password_changed_at=_now(),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user(
    db: DbSession, user_id: int, body: UserUpdate, admin: User = admin_only
) -> User:
    user = await _get_user(db, user_id)
    data = body.model_dump(exclude_unset=True)
    demoted = "role" in data and data["role"] != Role.ADMIN
    disabled = data.get("is_active") is False
    if user.id == admin.id and disabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "You cannot disable your own account")
    if (
        user.role == Role.ADMIN
        and user.is_active
        and (demoted or disabled)
        and not await _other_active_admins(db, user)
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "This is the last active admin")
    if disabled and user.is_active:
        user.token_version += 1  # signed out now, not when the token expires
    if data.get("role") not in (None, user.role):
        user.token_version += 1  # permissions changed: log in again
    for key, value in data.items():
        setattr(user, key, value)
    await db.commit()
    await db.refresh(user)
    return user


@router.post("/users/{user_id}/password", response_model=UserOut, dependencies=[admin_only])
async def reset_password(db: DbSession, user_id: int, body: PasswordReset) -> User:
    """Set a (temporary) password; the user's sessions end and the account is unlocked."""
    user = await _get_user(db, user_id)
    _check_password(body.password, user.username)
    _set_password(user, body.password, must_change=body.must_change_password)
    await db.commit()
    await db.refresh(user)
    return user


@router.post("/users/{user_id}/unlock", response_model=UserOut, dependencies=[admin_only])
async def unlock_user(db: DbSession, user_id: int) -> User:
    user = await _get_user(db, user_id)
    user.locked_until = None
    user.failed_logins = 0
    await db.commit()
    await db.refresh(user)
    return user


@router.post("/users/{user_id}/sign-out", response_model=UserOut, dependencies=[admin_only])
async def sign_out_user(db: DbSession, user_id: int) -> User:
    """End every session of the user (e.g. a lost laptop); the password stays."""
    user = await _get_user(db, user_id)
    user.token_version += 1
    await db.commit()
    await db.refresh(user)
    return user
