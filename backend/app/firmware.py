"""Firmware compliance: match devices to baselines and compare versions."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from fnmatch import fnmatchcase

from app.models import Device, FirmwareBaseline


class Compliance(enum.StrEnum):
    COMPLIANT = "compliant"
    NON_COMPLIANT = "non-compliant"
    UNKNOWN = "unknown"  # a baseline applies, but the device firmware is not known
    NO_BASELINE = "no-baseline"


@dataclass
class ComplianceResult:
    status: Compliance
    baseline: FirmwareBaseline | None = None

    @property
    def target_version(self) -> str | None:
        return self.baseline.approved_versions[0] if self.baseline else None


def _norm(value: str | None) -> str:
    return (value or "").strip().casefold()


def _specificity(b: FirmwareBaseline) -> tuple[int, int, int]:
    pattern = b.model_pattern or ""
    exact_model = bool(pattern) and not any(c in pattern for c in "*?[")
    return (int(exact_model), len(pattern.replace("*", "")), int(bool(b.device_type)))


def matches(baseline: FirmwareBaseline, device: Device) -> bool:
    if _norm(baseline.vendor) != _norm(device.vendor):
        return False
    if baseline.device_type and baseline.device_type != device.device_type:
        return False
    if baseline.model_pattern:
        return fnmatchcase(_norm(device.model), _norm(baseline.model_pattern))
    return True


def select_baseline(device: Device, baselines: list[FirmwareBaseline]) -> FirmwareBaseline | None:
    """The most specific baseline that applies: exact model beats a pattern, a longer
    pattern beats a shorter one, and a device type narrows further."""
    candidates = [b for b in baselines if matches(b, device)]
    return max(candidates, key=_specificity, default=None)


def evaluate(device: Device, baselines: list[FirmwareBaseline]) -> ComplianceResult:
    baseline = select_baseline(device, baselines)
    if baseline is None:
        return ComplianceResult(Compliance.NO_BASELINE)
    if not device.firmware_version:
        return ComplianceResult(Compliance.UNKNOWN, baseline)
    approved = {_norm(v) for v in baseline.approved_versions}
    status = (
        Compliance.COMPLIANT
        if _norm(device.firmware_version) in approved
        else Compliance.NON_COMPLIANT
    )
    return ComplianceResult(status, baseline)
