"""Virtualisation manager drivers by API platform."""

from __future__ import annotations

from app.compute.base import ComputeError
from app.compute.hyperv import HypervDriver
from app.compute.morpheus import MorpheusDriver
from app.compute.simplivity import SimplivityDriver
from app.compute.vcenter import VcenterDriver

DRIVERS = {
    VcenterDriver.platform: VcenterDriver,
    HypervDriver.platform: HypervDriver,
    MorpheusDriver.platform: MorpheusDriver,
    SimplivityDriver.platform: SimplivityDriver,
}

# Default API port of each platform, for the device form.
DEFAULT_PORTS = {
    VcenterDriver.platform: 443,
    HypervDriver.platform: 5986,
    MorpheusDriver.platform: 443,
    SimplivityDriver.platform: 443,
}

# Hyperconverged federations: their inventory goes to the HCI tables, not to the compute
# inventory of a virtualisation manager.
HCI_PLATFORMS = {SimplivityDriver.platform}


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
    if cls is HypervDriver:
        from app.core.config import get_settings

        return cls(host, port, username, password, verify_tls, timeout, get_settings().winrm_auth)
    return cls(host, port, username, password, verify_tls, timeout)
