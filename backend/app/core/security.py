from datetime import UTC, datetime, timedelta
from typing import Literal

import bcrypt
import jwt

from app.core.config import get_settings

TokenType = Literal["access", "refresh"]
ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode(), password_hash.encode())


def create_token(subject: str, token_type: TokenType, version: int = 0) -> str:
    settings = get_settings()
    lifetime = (
        timedelta(minutes=settings.access_token_minutes)
        if token_type == "access"
        else timedelta(days=settings.refresh_token_days)
    )
    now = datetime.now(UTC)
    payload = {
        "sub": subject,
        "type": token_type,
        "ver": version,
        "iat": now,
        "exp": now + lifetime,
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)


def decode_claims(token: str, expected_type: TokenType) -> dict:
    """The token's claims, or raise jwt.InvalidTokenError."""
    payload = jwt.decode(token, get_settings().secret_key, algorithms=[ALGORITHM])
    if payload.get("type") != expected_type:
        raise jwt.InvalidTokenError("wrong token type")
    return payload


def decode_token(token: str, expected_type: TokenType) -> str:
    """Return the token subject, or raise jwt.InvalidTokenError."""
    return decode_claims(token, expected_type)["sub"]


# Lowercase, letters only: "Password123!" is refused as "password".
COMMON_PASSWORDS = frozenset(
    "password passw0rd admin administrator welcome changeme letmein qwerty qwertyuiop "
    "azerty abc abcdef iloveyou monkey dragon master secret root toor default guest "
    "login senha palavrapasse datacenter netapp cisco brocade manager summer winter "
    "spring autumn".split()
)


def password_problem(password: str, username: str | None = None) -> str | None:
    """Why ``password`` is refused for ``username``, or None when it is acceptable."""
    minimum = get_settings().password_min_length
    if len(password) < minimum:
        return f"the password must have at least {minimum} characters"
    if len(password) > 128:
        return "the password must have at most 128 characters"
    lowered = password.lower()
    if username and len(username) >= 3 and username.lower() in lowered:
        return "the password must not contain the username"
    letters = "".join(c for c in lowered if c.isalpha())
    if letters in COMMON_PASSWORDS or (not letters and len(set(password)) < 4):
        return "the password is too common"
    if password.isdigit():
        return "the password must not be only digits"
    if len(set(password)) < 4:
        return "the password must not repeat the same few characters"
    return None
