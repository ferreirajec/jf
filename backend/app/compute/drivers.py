"""Virtualisation manager drivers by API platform."""

from __future__ import annotations

from app.compute.base import ComputeError
from app.compute.vcenter import VcenterDriver

DRIVERS = {VcenterDriver.platform: VcenterDriver}

# Default API port of each platform, for the device form.
DEFAULT_PORTS = {VcenterDriver.platform: 443}


def compute_platforms() -> list[str]:
    return list(DRIVERS)


def driver_for(
    platform: str,
    host: str,
    port: int,
    username: str,
    password: str,
    verify_tls: bool,
    timeout: float = 30,
):
    cls = DRIVERS.get(platform)
    if cls is None:
        raise ComputeError(f"no virtualisation driver for platform {platform!r}")
    return cls(host, port, username, password, verify_tls, timeout)
