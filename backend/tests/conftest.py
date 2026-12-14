import os
from pathlib import Path

os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-123"
# Set TEST_DATABASE_URL to run the suite against Postgres (CI does this).
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///./test.db")
os.environ["FIRST_ADMIN_PASSWORD"] = "admin-password-123"
os.environ["FIRST_ADMIN_MUST_CHANGE_PASSWORD"] = "false"
os.environ["LOG_FORMAT"] = "console"
os.environ["SNMP_TIMEOUT_SECONDS"] = "1"
os.environ["SNMP_RETRIES"] = "0"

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
        for table in (
            "audit_events",
            "alerts",
            "notification_channels",
            "job_events",
            "job_targets",
            "jobs",
            "firmware_images",
            "compute_vms",
            "compute_hosts",
            "compute_clusters",
            "compute_datastores",
            "compute_networks",
            "hci_hosts",
            "hci_clusters",
            "hci_datastores",
            "san_zones",
            "san_logins",
            "san_ports",
            "san_switches",
            "storage_readiness_locks",
            "storage_readiness",
            "storage_luns",
            "storage_volumes",
            "storage_svms",
            "storage_pools",
            "health_sensors",
            "topology_positions",
            "firmware_changes",
            "inventory_items",
            "firmware_baselines",
            "switch_ports",
            "mac_entries",
            "device_neighbors",
            "discovery_runs",
            "devices",
            "credentials",
            "users",
        ):
            await conn.execute(text(f"DELETE FROM {table}"))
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


# --- SNMP simulator -------------------------------------------------------------------

import shutil  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

SNMP_DATA = Path(__file__).resolve().parent / "snmpdata"
SNMP_V3 = {
    "username": "dcmuser",
    "auth_protocol": "SHA",
    "auth_password": "authpass123",
    "priv_protocol": "AES",
    "priv_password": "privpass123",
}


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def snmp_agent():
    """Start snmpsim with the simulated switch, for SNMP v2c and v3. Yields the UDP port."""
    responder = shutil.which("snmpsim-command-responder") or str(
        Path(sys.executable).parent / "snmpsim-command-responder"
    )
    if not Path(responder).exists():
        pytest.skip("snmpsim is not installed")
    port = _free_udp_port()
    cache = tempfile.mkdtemp(prefix="snmpsim-")
    cmd = [
        responder,
        f"--data-dir={SNMP_DATA}",
        f"--cache-dir={cache}",
        f"--agent-udpv4-endpoint=127.0.0.1:{port}",
        f"--v3-user={SNMP_V3['username']}",
        f"--v3-auth-key={SNMP_V3['auth_password']}",
        f"--v3-auth-proto={SNMP_V3['auth_protocol']}",
        f"--v3-priv-key={SNMP_V3['priv_password']}",
        f"--v3-priv-proto={SNMP_V3['priv_protocol']}",
    ]
    if os.geteuid() == 0:  # snmpsim refuses to run as root
        os.chmod(cache, 0o777)
        cmd += ["--process-user=nobody", "--process-group=nogroup"]
    # Log to a file: snmpsim logs every request, and an unread pipe would fill up and
    # block it.
    log_path = Path(cache) / "snmpsim.log"
    log = open(log_path, "w")  # noqa: SIM115
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 20
    while "Listening at" not in log_path.read_text():
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            pytest.fail("snmpsim did not start:\n" + log_path.read_text())
        time.sleep(0.2)
    yield port
    proc.terminate()
    proc.wait(timeout=10)
    log.close()
    shutil.rmtree(cache, ignore_errors=True)


@pytest.fixture
def queued_runs(monkeypatch):
    """Capture discovery runs instead of sending them to Celery."""
    from app.discovery import queue

    runs: list[int] = []
    monkeypatch.setattr(queue, "enqueue_discovery", runs.append)
    return runs


# --- SSH simulator --------------------------------------------------------------------


@pytest.fixture(scope="session")
async def ssh_sim():
    """Fake Cisco IOS / NX-OS / Arista CLIs over SSH. Yields {"ports": {platform: port},
    "private_key": OpenSSH key accepted for the SSH user, "devices": {platform: SimDevice}}.
    Reload takes half a second; tests that change a device's state reset it."""
    import asyncssh

    from tests import sshsim

    key = asyncssh.generate_private_key("ssh-ed25519")
    servers = await sshsim.start(
        authorized_key=key.export_public_key().decode(),
        reload_seconds=0.5,
    )
    yield {
        "ports": {device.platform: port for device, port, _ in servers},
        "private_key": key.export_private_key().decode(),
        "devices": {device.platform: device for device, _, _ in servers},
    }
    for _, _, server in servers:
        server.close()


# --- ONTAP simulator -----------------------------------------------------------------------


@pytest.fixture(scope="session")
def ontap_server():
    from tests import ontapsim

    # Two records per page, so every listing goes through the pagination links.
    running = ontapsim.start(page_size=2)
    yield running
    running.stop()


@pytest.fixture
def ontap_sim(ontap_server, monkeypatch):
    """The NetApp ONTAP REST simulator over HTTPS (self-signed), reset for each test."""
    from app.storage.ontap import OntapDriver

    monkeypatch.setattr(OntapDriver, "job_poll_seconds", 0.05)
    ontap_server.state.reset()
    yield ontap_server
    ontap_server.state.reset()


# --- Vault simulator -----------------------------------------------------------------------


@pytest.fixture(scope="session")
def vault_server():
    from tests import vaultsim

    running = vaultsim.start()
    yield running
    running.stop()


@pytest.fixture
def vault(vault_server, monkeypatch):
    """A Vault (KV v2 at secret/, v1 at kv1/) that DCM uses with a token, reset per test."""
    from app.core.config import get_settings
    from app.vault import client
    from tests import vaultsim

    settings = get_settings()
    monkeypatch.setattr(settings, "vault_addr", vault_server.url)
    monkeypatch.setattr(settings, "vault_auth_method", "token")
    monkeypatch.setattr(settings, "vault_token", vaultsim.ROOT_TOKEN)
    vault_server.state.reset()
    client.reset()
    yield vault_server.state
    client.reset()


@pytest.fixture(scope="session")
def vcsim_server():
    from tests import vcsim

    if vcsim.binary() is None:
        if os.environ.get("REQUIRE_VCSIM"):
            pytest.fail("vcsim not found and REQUIRE_VCSIM is set")
        pytest.skip("vcsim (govmomi vCenter simulator) not installed")
    running = vcsim.start()
    yield running
    running.stop()


# --- WinRM (Hyper-V) simulator ------------------------------------------------------------


@pytest.fixture(scope="session")
def winrm_server():
    from tests import winrmsim

    if winrmsim.pwsh() is None:
        if os.environ.get("REQUIRE_PWSH"):
            pytest.fail("pwsh not found and REQUIRE_PWSH is set")
        pytest.skip("PowerShell (pwsh) not installed")
    running = winrmsim.start()
    yield running
    running.stop()


# --- HPE Morpheus simulator ---------------------------------------------------------------


@pytest.fixture(scope="session")
def morpheus_server():
    from tests import morpheussim

    # Two records per page, so every listing goes through the pages.
    running = morpheussim.start(page_size=2)
    yield running
    running.stop()


@pytest.fixture
def morpheus_sim(morpheus_server):
    morpheus_server.state.reset()
    yield morpheus_server
    morpheus_server.state.reset()


@pytest.fixture(scope="session")
def simplivity_server():
    from tests import simplivitysim

    # Two records per page, so every listing goes through the pages.
    running = simplivitysim.start(page_size=2)
    yield running
    running.stop()


@pytest.fixture
def simplivity_sim(simplivity_server):
    simplivity_server.state.reset()
    yield simplivity_server
    simplivity_server.state.reset()


# --- HPE storage simulators (NimbleOS REST, WSAPI) ----------------------------------------


@pytest.fixture(scope="session")
def nimble_server():
    from tests import hpesim

    # Two rows per page, so every listing goes through the pages.
    running = hpesim.start("nimble", page_size=2)
    yield running
    running.stop()


@pytest.fixture
def nimble_sim(nimble_server):
    nimble_server.state.reset()
    yield nimble_server
    nimble_server.state.reset()


@pytest.fixture(scope="session")
def wsapi_server():
    from tests import hpesim

    running = hpesim.start("wsapi")
    yield running
    running.stop()


@pytest.fixture
def wsapi_sim(wsapi_server):
    wsapi_server.state.reset()
    yield wsapi_server
    wsapi_server.state.reset()
