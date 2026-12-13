from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select

from app import models  # noqa: F401  (register models on Base.metadata)
from app.api.v1.router import api_router
from app.audit.middleware import AuditMiddleware
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.security import hash_password
from app.db.session import SessionLocal, engine
from app.models.user import Role, User

logger = structlog.get_logger("dcm")


async def seed_admin() -> None:
    """Create the first admin when the database has no users. Schema comes from Alembic."""
    settings = get_settings()
    async with SessionLocal() as db:
        if await db.scalar(select(func.count()).select_from(User)):
            return
        if not settings.first_admin_password:
            logger.warning("no users and FIRST_ADMIN_PASSWORD unset; nobody can log in")
            return
        db.add(
            User(
                username=settings.first_admin_username,
                full_name="Administrator",
                password_hash=hash_password(settings.first_admin_password),
                role=Role.ADMIN,
                must_change_password=settings.first_admin_must_change_password,
            )
        )
        await db.commit()
        logger.info("created initial admin", username=settings.first_admin_username)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await seed_admin()
    yield
    await engine.dispose()


def create_app() -> FastAPI:
    configure_logging()
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        lifespan=lifespan,
        docs_url=f"{settings.api_prefix}/docs",
        openapi_url=f"{settings.api_prefix}/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Outermost last: the request id is bound before the audit middleware records it.
    app.add_middleware(AuditMiddleware)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(api_router, prefix=settings.api_prefix)
    return app


app = create_app()
