import os
from pathlib import Path

os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-123"
# Set TEST_DATABASE_URL to run the suite against Postgres (CI does this).
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///./test.db")
os.environ["FIRST_ADMIN_PASSWORD"] = "admin-password-123"
os.environ["LOG_FORMAT"] = "console"

import pytest  # noqa: E402
from alembic.config import Config  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from alembic import command  # noqa: E402
from app.db.session import engine  # noqa: E402
from app.main import app, seed_admin  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parent.parent


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.attributes["configure_logger"] = False
    return cfg


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    Path("test.db").unlink(missing_ok=True)
    command.upgrade(alembic_config(), "head")
    yield
    Path("test.db").unlink(missing_ok=True)


@pytest.fixture(autouse=True)
async def clean_tables():
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM devices"))
        await conn.execute(text("DELETE FROM users"))
    await seed_admin()
    yield


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", data={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
async def admin_headers(client):
    return await login(client, "admin", "admin-password-123")
