"""Storage array drivers by API platform."""

from __future__ import annotations

from app.storage.ontap import OntapDriver

DRIVERS = {OntapDriver.platform: OntapDriver}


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
) -> OntapDriver:
    cls = DRIVERS.get(platform or OntapDriver.platform)
    if cls is None:
        from app.storage.base import StorageError

        raise StorageError(f"no storage driver for platform {platform!r}")
    return cls(host, port, username, password, verify_tls, timeout)
