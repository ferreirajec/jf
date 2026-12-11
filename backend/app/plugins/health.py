"""Environmental health over SNMP: ENTITY-SENSOR-MIB (and Cisco's twin of it) and
CISCO-ENVMON-MIB. Readings become ``HealthSensorInfo``; ``overall_status`` folds them
into one status for the device."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.plugins.base import HealthSensorInfo

if TYPE_CHECKING:
    from app.discovery.snmp import SnmpClient, Value

OK, WARNING, CRITICAL, UNKNOWN, NOT_PRESENT = "ok", "warning", "critical", "unknown", "not-present"
SEVERITY = {OK: 1, WARNING: 2, CRITICAL: 3}

# entPhySensorEntry (RFC 3433) and entSensorValueEntry (CISCO-ENTITY-SENSOR-MIB) share
# the first five columns: type, scale, precision, value, status.
ENTITY_SENSOR = "1.3.6.1.2.1.99.1.1.1"
CISCO_ENTITY_SENSOR = "1.3.6.1.4.1.9.9.91.1.1.1.1"
ENT_PHYSICAL_NAME = "1.3.6.1.2.1.47.1.1.1.1.7"
ENT_PHYSICAL_CLASS = "1.3.6.1.2.1.47.1.1.1.1.5"
ENT_PHYSICAL_CONTAINED_IN = "1.3.6.1.2.1.47.1.1.1.1.4"

# SensorDataType -> (kind, unit)
SENSOR_TYPES: dict[int, tuple[str, str | None]] = {
    3: ("voltage", "V AC"),
    4: ("voltage", "V DC"),
    5: ("current", "A"),
    6: ("power", "W"),
    7: ("other", "Hz"),
    8: ("temperature", "°C"),
    9: ("other", "%RH"),
    10: ("fan", "RPM"),
    11: ("fan", "CMM"),
}
SENSOR_STATUS = {1: OK, 2: UNKNOWN, 3: CRITICAL}  # ok, unavailable, nonoperational
# Sensors of type other/unknown/truthvalue take their kind from the parent entity.
PARENT_KINDS = {6: "power-supply", 7: "fan"}

ENVMON = "1.3.6.1.4.1.9.9.13.1"
ENVMON_TEMP, ENVMON_FAN, ENVMON_SUPPLY = f"{ENVMON}.3.1", f"{ENVMON}.4.1", f"{ENVMON}.5.1"
# CiscoEnvMonState: normal, warning, critical, shutdown, notPresent, notFunctioning
ENVMON_STATES = {1: OK, 2: WARNING, 3: CRITICAL, 4: CRITICAL, 5: NOT_PRESENT, 6: CRITICAL}


def table_rows(walked: dict[str, Value], base: str) -> dict[int, dict[int, Value]]:
    """Single-index table rows: {row index: {column: value}}."""
    rows: dict[int, dict[int, Value]] = {}
    prefix = base + "."
    for oid, value in walked.items():
        if not oid.startswith(prefix):
            continue
        parts = oid[len(prefix) :].split(".")
        if len(parts) != 2:
            continue
        rows.setdefault(int(parts[1]), {})[int(parts[0])] = value
    return rows


def _str(value: Value) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if value is None:
        return None
    return str(value).strip("\x00 ") or None


def scaled(value: Value, scale: Value, precision: Value) -> float | None:
    """Apply SensorDataScale (9 = units, 8 = milli, 10 = kilo...) and precision."""
    if not isinstance(value, int):
        return None
    exponent = 3 * ((scale if isinstance(scale, int) else 9) - 9)
    exponent -= precision if isinstance(precision, int) and 0 < precision <= 9 else 0
    return round(value * 10.0**exponent, 3)


def apply_thresholds(sensor: HealthSensorInfo) -> None:
    """Raise an ``ok`` reading to warning/critical when it crosses a high threshold."""
    if sensor.status != OK or sensor.value is None:
        return
    if sensor.threshold_critical is not None and sensor.value >= sensor.threshold_critical:
        sensor.status = CRITICAL
    elif sensor.threshold_warning is not None and sensor.value >= sensor.threshold_warning:
        sensor.status = WARNING


async def entity_sensors(
    client: SnmpClient, base: str = ENTITY_SENSOR, source: str = "entity-sensor"
) -> list[HealthSensorInfo]:
    table = table_rows(await client.walk(base), base)
    if not table:
        return []
    names = table_rows(await client.walk(ENT_PHYSICAL_NAME), ENT_PHYSICAL_NAME.rsplit(".", 1)[0])
    classes = table_rows(
        await client.walk(ENT_PHYSICAL_CLASS), ENT_PHYSICAL_CLASS.rsplit(".", 1)[0]
    )
    parents = table_rows(
        await client.walk(ENT_PHYSICAL_CONTAINED_IN), ENT_PHYSICAL_CONTAINED_IN.rsplit(".", 1)[0]
    )

    sensors = []
    for index in sorted(table):
        row = table[index]
        sensor_type = row.get(1)
        kind, unit = SENSOR_TYPES.get(
            sensor_type if isinstance(sensor_type, int) else 0, (None, None)
        )
        if kind is None:
            parent = parents.get(index, {}).get(4)
            parent_class = classes.get(parent, {}).get(5) if isinstance(parent, int) else None
            kind = PARENT_KINDS.get(parent_class if isinstance(parent_class, int) else 0, "other")
        status = SENSOR_STATUS.get(row.get(5) if isinstance(row.get(5), int) else 0, UNKNOWN)
        sensors.append(
            HealthSensorInfo(
                kind=kind,
                name=_str(names.get(index, {}).get(7)) or f"sensor {index}",
                status=status,
                source=source,
                # An unavailable sensor reports a meaningless value (often 0).
                value=scaled(row.get(4), row.get(2), row.get(3))
                if unit and status != UNKNOWN
                else None,
                unit=unit,
                ent_index=index,
            )
        )
    return sensors


async def cisco_envmon(client: SnmpClient) -> list[HealthSensorInfo]:
    walked = await client.walk(ENVMON)
    sensors = []
    for base, kind, state_col in (
        (ENVMON_TEMP, "temperature", 6),
        (ENVMON_FAN, "fan", 3),
        (ENVMON_SUPPLY, "power-supply", 3),
    ):
        for index, row in sorted(table_rows(walked, base).items()):
            state = row.get(state_col)
            sensor = HealthSensorInfo(
                kind=kind,
                name=_str(row.get(2)) or f"{kind} {index}",
                status=ENVMON_STATES.get(state if isinstance(state, int) else 0, UNKNOWN),
                source="cisco-envmon",
                ent_index=None,
            )
            if kind == "temperature":
                value, threshold = row.get(3), row.get(4)
                sensor.value = float(value) if isinstance(value, int) else None
                sensor.unit = "°C"
                sensor.threshold_critical = float(threshold) if isinstance(threshold, int) else None
            sensors.append(sensor)
    return sensors


def overall_status(sensors: list[HealthSensorInfo] | None) -> str:
    """Worst status of the sensors; unknown when none of them reports ok/warning/critical."""
    worst = max((SEVERITY.get(s.status, 0) for s in sensors or ()), default=0)
    return {1: OK, 2: WARNING, 3: CRITICAL}.get(worst, UNKNOWN)
