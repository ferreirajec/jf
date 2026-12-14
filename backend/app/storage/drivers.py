"""Storage array drivers by API platform."""

from __future__ import annotations

from app.storage.hpe_nimble import NimbleDriver
from app.storage.hpe_wsapi import WsapiDriver
from app.storage.ontap import OntapDriver

DRIVERS = {d.platform: d for d in (OntapDriver, NimbleDriver, WsapiDriver)}
# Volume / LUN provisioning through DCM jobs.
PROVISIONING_PLATFORMS = {OntapDriver.platform, NimbleDriver.platform, WsapiDriver.platform}
# Platforms whose pools all draw on the system's free space (3PAR / Primera / Alletra CPGs).
SHARED_FREE_SPACE = {WsapiDriver.platform}


def api_platforms() -> list[str]:
    """Every platform a device can be discovered through by API: storage arrays and
    virtualisation managers."""
    from app.compute.drivers import compute_platforms

    return list(DRIVERS) + compute_platforms()


def driver_for(
    platform: str | None,
    host: str,
    port: int,
    username: str,
    password: str,
    verify_tls: bool,
    timeout: float = 30,
) -> OntapDriver | NimbleDriver | WsapiDriver:
    cls = DRIVERS.get(platform or OntapDriver.platform)
    if cls is None:
        from app.storage.base import StorageError

        raise StorageError(f"no storage driver for platform {platform!r}")
    return cls(host, port, username, password, verify_tls, timeout)
