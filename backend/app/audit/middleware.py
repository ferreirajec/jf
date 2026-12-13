"""Records every change made through the API (POST, PUT, PATCH, DELETE) in the audit
trail: who, from where, what, on which object, with which data (secrets masked) and how
it ended. Reads (GET) are not recorded."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import jwt
import structlog
from sqlalchemy import select
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.audit.service import mask, name_in, name_of, outcome_of, record, target_of
from app.core.config import get_settings
from app.core.security import decode_token
from app.db.session import SessionLocal
from app.models import AuditEvent, User

logger = structlog.get_logger("dcm.audit")
WRITES = {"POST", "PUT", "PATCH", "DELETE"}
KEEP = 64_000  # bytes of request / response body looked at


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def _json(raw: bytes) -> object | None:
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _who(scope: Scope, action: str, body: object, form: dict[str, list[str]]):
    """(user id, or username when only that is known) of the request."""
    auth = _header(scope, b"authorization") or ""
    if auth.lower().startswith("bearer "):
        try:
            return int(decode_token(auth[7:].strip(), "access")), None
        except (jwt.InvalidTokenError, ValueError):
            return None, None
    if action == "login":
        return None, (form.get("username") or [None])[0]
    if action == "refresh" and isinstance(body, dict):
        try:
            return int(decode_token(str(body.get("refresh_token")), "refresh")), None
        except (jwt.InvalidTokenError, ValueError):
            return None, None
    return None, None


class AuditMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.prefix = get_settings().api_prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] not in WRITES
            or not scope["path"].startswith(self.prefix)
        ):
            await self.app(scope, receive, send)
            return

        kind, target_id = target_of(scope["path"], self.prefix)
        target_name = None
        if target_id is not None:
            try:
                async with SessionLocal() as db:
                    target_name = await name_of(db, kind, target_id)
            except Exception:  # never stop a request because of the audit lookup
                logger.exception("audit lookup failed")

        request_body = bytearray()
        response_body = bytearray()
        status_code = 500

        async def receive_wrapper() -> Message:
            message = await receive()
            if message["type"] == "http.request" and len(request_body) < KEEP:
                request_body.extend(message.get("body", b"")[: KEEP - len(request_body)])
            return message

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            elif message["type"] == "http.response.body" and len(response_body) < KEEP:
                response_body.extend(message.get("body", b"")[: KEEP - len(response_body)])
            await send(message)

        try:
            await self.app(scope, receive_wrapper, send_wrapper)
        finally:
            try:
                await self._record(
                    scope, kind, target_id, target_name, bytes(request_body),
                    bytes(response_body), status_code,
                )  # fmt: skip
            except Exception:
                logger.exception("audit event could not be recorded", path=scope["path"])

    async def _record(
        self,
        scope: Scope,
        kind: str | None,
        target_id: int | None,
        target_name: str | None,
        raw: bytes,
        response: bytes,
        status_code: int,
    ) -> None:
        endpoint = scope.get("endpoint")
        action = getattr(endpoint, "__name__", None) or f"{scope['method'].lower()}"
        content_type = _header(scope, b"content-type") or ""
        form = parse_qs(raw.decode("utf-8", "replace")) if "form" in content_type else {}
        body = _json(raw) if "json" in content_type else None
        detail: dict = {}
        if body is not None:
            text = json.dumps(mask(body))
            detail["request"] = mask(body) if len(text) <= 16_000 else {"truncated": text[:16_000]}
        if form:
            # Only the user name of a login form; never the password.
            detail["request"] = {"username": (form.get("username") or [None])[0]}
        answer = _json(response)
        if status_code >= 400 and isinstance(answer, dict) and answer.get("detail") is not None:
            detail["error"] = answer["detail"]
        if status_code < 400:
            if target_id is None and isinstance(answer, dict) and isinstance(answer.get("id"), int):
                target_id = answer["id"]  # what was created
            target_name = target_name or name_in(answer) or name_in(body)
        forwarded = _header(scope, b"x-forwarded-for")
        if forwarded:
            detail["forwarded_for"] = forwarded[:255]

        user_id, username = _who(scope, action, body, form)
        async with SessionLocal() as db:
            role = None
            if user_id is not None:
                user = await db.get(User, user_id)
                username, role = (user.username, user.role) if user else (None, None)
            elif username:
                user = await db.scalar(select(User).where(User.username == username))
                if user is not None:
                    user_id, role = user.id, user.role
            await record(
                db,
                AuditEvent(
                    user_id=user_id,
                    username=username[:64] if username else None,
                    role=role,
                    action=action[:64],
                    method=scope["method"],
                    path=scope["path"][:512],
                    status_code=status_code,
                    outcome=outcome_of(status_code, action),
                    target_type=kind,
                    target_id=target_id,
                    target_name=target_name,
                    detail=detail,
                    source_ip=(scope.get("client") or (None,))[0],
                    user_agent=(_header(scope, b"user-agent") or "")[:255] or None,
                    request_id=structlog.contextvars.get_contextvars().get("request_id"),
                ),
            )
