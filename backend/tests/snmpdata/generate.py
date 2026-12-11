"""Generate the simulated devices served by snmpsim in the tests.

Run from this directory after editing: python3 generate.py
Each <community>.snmprec file is one device; with SNMP v3 the community name is the
context name.
"""

from pathlib import Path

HERE = Path(__file__).resolve().parent


def _key(oid: str) -> tuple[int, ...]:
    return tuple(int(x) for x in oid.split("."))


def _hex(text: str) -> str:
    return text.encode().hex()


def write(name: str, rows: dict[str, tuple[str, str]]) -> None:
    with open(HERE / f"{name}.snmprec", "w") as f:
        for oid in sorted(rows, key=_key):
            tag, value = rows[oid]
            f.write(f"{oid}|{tag}|{value}\n")


def cisco_switch() -> dict[str, tuple[str, str]]:
    rows = {
        "1.3.6.1.2.1.1.1.0": (
            "4",
            "Cisco IOS Software, C3750E Software (C3750E-UNIVERSALK9-M), Version 15.2(4)E10, "
            "RELEASE SOFTWARE (fc2)",
        ),
        "1.3.6.1.2.1.1.2.0": ("6", "1.3.6.1.4.1.9.1.1227"),
        "1.3.6.1.2.1.1.3.0": ("67", "123456789"),
        "1.3.6.1.2.1.1.4.0": ("4", "noc@example.net"),
        "1.3.6.1.2.1.1.5.0": ("4", "lab-sw-01.example.net"),
        "1.3.6.1.2.1.1.6.0": ("4", "LIS1 Rack A12"),
    }

    # ENTITY-MIB entPhysicalTable. Columns: 2 descr, 4 containedIn, 5 class, 7 name,
    # 8 hardwareRev, 9 firmwareRev, 10 softwareRev, 11 serialNum, 12 mfgName,
    # 13 modelName, 16 isFRU (1 true, 2 false).
    # Classes: 3 chassis, 5 container, 6 powerSupply, 7 fan, 8 sensor, 9 module, 10 port.
    entities = [
        # index, parent, class, name, descr, hw, fw, sw, serial, mfg, model, fru
        (
            1001,
            0,
            3,
            "1",
            "WS-C3750X-48P",
            "V07",
            "12.2(58r)SE",
            "15.2(4)E10",
            "FOC1234X0AB",
            "Cisco",
            "WS-C3750X-48P-S",
            2,
        ),
        (
            1002,
            1001,
            9,
            "Network module 1",
            "C3KX-NM-10G",
            "V02",
            "",
            "",
            "FOC9999Z9ZZ",
            "Cisco",
            "C3KX-NM-10G",
            1,
        ),
        (
            1003,
            1001,
            6,
            "Switch 1 - Power Supply 0",
            "FRU Power Supply",
            "V03",
            "",
            "",
            "LIT1111A1AA",
            "Cisco",
            "C3KX-PWR-1100WAC",
            1,
        ),
        (
            1004,
            1001,
            6,
            "Switch 1 - Power Supply 1",
            "FRU Power Supply",
            "V03",
            "",
            "",
            "LIT2222B2BB",
            "Cisco",
            "C3KX-PWR-1100WAC",
            1,
        ),
        (1005, 1001, 7, "Switch 1 - FAN 1", "FAN", "", "", "", "", "Cisco", "C3KX-FAN-23CFM", 1),
        (1006, 1001, 7, "Switch 1 - FAN 2", "FAN", "", "", "", "", "Cisco", "C3KX-FAN-23CFM", 1),
        (1007, 1001, 8, "Switch 1 - Temp Sensor 0", "Temp Sensor", "", "", "", "", "", "", 2),
        (1010, 1002, 10, "Te1/1/1", "TenGigabitEthernet1/1/1", "", "", "", "", "", "", 2),
        (
            1011,
            1010,
            9,
            "Te1/1/1 Transceiver",
            "SFP-10GBase-SR",
            "V03",
            "",
            "",
            "AVD1234567A",
            "CISCO-FINISAR",
            "SFP-10G-SR",
            1,
        ),
        (1012, 1002, 10, "Te1/1/2", "TenGigabitEthernet1/1/2", "", "", "", "", "", "", 2),
        (
            1013,
            1012,
            9,
            "Te1/1/2 Transceiver",
            "SFP-10GBase-LR",
            "V02",
            "",
            "",
            "ECL9876543B",
            "CISCO-AVAGO",
            "SFP-10G-LR",
            1,
        ),
    ]
    e = "1.3.6.1.2.1.47.1.1.1.1"
    for idx, parent, cls, name, descr, hw, fw, sw, serial, mfg, model, fru in entities:
        for col, tag, value in [
            (2, "4", descr),
            (4, "2", str(parent)),
            (5, "2", str(cls)),
            (7, "4", name),
            (8, "4", hw),
            (9, "4", fw),
            (10, "4", sw),
            (11, "4", serial),
            (12, "4", mfg),
            (13, "4", model),
            (16, "2", str(fru)),
        ]:
            rows[f"{e}.{col}.{idx}"] = (tag, value)

    # LLDP-MIB: local ports and two neighbours.
    loc = "1.0.8802.1.1.2.1.3.7.1"
    for num, port_id, desc in [
        (49, "Gi1/0/49", "uplink core-sw-01"),
        (50, "Gi1/0/50", "uplink core-sw-02"),
    ]:
        rows[f"{loc}.2.{num}"] = ("2", "5")
        rows[f"{loc}.3.{num}"] = ("4x", _hex(port_id))
        rows[f"{loc}.4.{num}"] = ("4", desc)
    rem = "1.0.8802.1.1.2.1.4.1.1"
    for num, rem_idx, chassis, port_subtype, port, name in [
        (49, 1, "001c7300aa01", "5", _hex("Ethernet49/1"), "core-sw-01"),
        (50, 3, "001c7300bb02", "3", "001c7300bb31", "core-sw-02"),
    ]:
        i = f"0.{num}.{rem_idx}"
        rows[f"{rem}.4.{i}"] = ("2", "4")
        rows[f"{rem}.5.{i}"] = ("4x", chassis)
        rows[f"{rem}.6.{i}"] = ("2", port_subtype)
        rows[f"{rem}.7.{i}"] = ("4x", port)
        rows[f"{rem}.8.{i}"] = ("4", "to lab-sw-01")
        rows[f"{rem}.9.{i}"] = ("4", name)
        rows[f"{rem}.10.{i}"] = ("4", "Arista Networks EOS version 4.30.1F")
    # Management address 10.0.0.2 of the first neighbour, encoded in the index.
    rows["1.0.8802.1.1.2.1.4.2.1.3.0.49.1.1.4.10.0.0.2"] = ("2", "2")

    # CISCO-CDP-MIB cache (index ifIndex.deviceIndex) and the IF-MIB names of those ports.
    # ifIndex 10102 has no ifName, so the local port comes from ifDescr.
    rows["1.3.6.1.2.1.31.1.1.1.1.10101"] = ("4", "Gi1/0/1")
    rows["1.3.6.1.2.1.2.2.1.2.10101"] = ("4", "GigabitEthernet1/0/1")
    rows["1.3.6.1.2.1.2.2.1.2.10102"] = ("4", "GigabitEthernet1/0/2")
    cdp = "1.3.6.1.4.1.9.9.23.1.2.1.1"
    for idx, address, version, device_id, port, platform in [
        (
            "10101.1",
            "0a000107",
            "Cisco IOS Software, C2960X Software, Version 15.2(7)E8",
            "access-sw-07.example.net",
            "GigabitEthernet1/0/52",
            "cisco WS-C2960X-48FPD-L",
        ),
        (
            "10102.3",
            "0a00000b",
            "Cisco Nexus Operating System (NX-OS) Software, Version 9.3(12)",
            "lab-nx-01(FDO23040ABC)",
            "Ethernet1/2",
            "N9K-C93180YC-FX",
        ),
    ]:
        rows[f"{cdp}.3.{idx}"] = ("2", "1")  # address type ip
        rows[f"{cdp}.4.{idx}"] = ("4x", address)
        rows[f"{cdp}.5.{idx}"] = ("4", version)
        rows[f"{cdp}.6.{idx}"] = ("4", device_id)
        rows[f"{cdp}.7.{idx}"] = ("4", port)
        rows[f"{cdp}.8.{idx}"] = ("4", platform)

    # CISCO-ENVMON-MIB. State: 1 normal, 2 warning, 3 critical, 5 notPresent.
    env = "1.3.6.1.4.1.9.9.13.1"
    rows[f"{env}.3.1.2.1008"] = ("4", "Switch 1 - Inlet Temp Sensor")
    rows[f"{env}.3.1.3.1008"] = ("66", "38")  # Gauge32, celsius
    rows[f"{env}.3.1.4.1008"] = ("2", "60")  # shutdown threshold
    rows[f"{env}.3.1.6.1008"] = ("2", "1")
    for idx, name, state in [(1005, "Switch 1 - FAN 1", 1), (1006, "Switch 1 - FAN 2", 2)]:
        rows[f"{env}.4.1.2.{idx}"] = ("4", name)
        rows[f"{env}.4.1.3.{idx}"] = ("2", str(state))
    for idx, name, state in [
        (1003, "Sw1, PS1 Normal, RPS Not Present", 1),
        (1004, "Sw1, PS2 Not Present", 5),
    ]:
        rows[f"{env}.5.1.2.{idx}"] = ("4", name)
        rows[f"{env}.5.1.3.{idx}"] = ("2", str(state))
    return rows


def entity_rows(entities: list[tuple]) -> dict[str, tuple[str, str]]:
    rows = {}
    e = "1.3.6.1.2.1.47.1.1.1.1"
    for idx, parent, cls, name, descr, hw, fw, sw, serial, mfg, model, fru in entities:
        for col, tag, value in [
            (2, "4", descr),
            (4, "2", str(parent)),
            (5, "2", str(cls)),
            (7, "4", name),
            (8, "4", hw),
            (9, "4", fw),
            (10, "4", sw),
            (11, "4", serial),
            (12, "4", mfg),
            (13, "4", model),
            (16, "2", str(fru)),
        ]:
            rows[f"{e}.{col}.{idx}"] = (tag, value)
    return rows


def arista_leaf() -> dict[str, tuple[str, str]]:
    """Arista leaf with standard ENTITY-SENSOR-MIB readings and Arista thresholds."""
    rows = {
        "1.3.6.1.2.1.1.1.0": (
            "4",
            "Arista Networks EOS version 4.30.1F running on an Arista Networks DCS-7050SX3-48YC8",
        ),
        "1.3.6.1.2.1.1.2.0": ("6", "1.3.6.1.4.1.30065.1.3011.7050.3741.48"),
        "1.3.6.1.2.1.1.3.0": ("67", "98765432"),
        "1.3.6.1.2.1.1.5.0": ("4", "lab-leaf-01"),
        "1.3.6.1.2.1.1.6.0": ("4", "LIS1 Rack B03"),
    }
    m = "Arista Networks"
    rows |= entity_rows(
        [
            (
                1,
                0,
                3,
                "Chassis",
                "DCS-7050SX3-48YC8",
                "11.02",
                "",
                "4.30.1F",
                "JPE21330511",
                m,
                "DCS-7050SX3-48YC8",
                2,
            ),
            (100006001, 1, 8, "Cpu temp sensor", "", "", "", "", "", "", "", 2),
            (100006002, 1, 8, "Switch chip temp sensor", "", "", "", "", "", "", "", 2),
            (
                100601110,
                1,
                6,
                "PowerSupply1",
                "PowerSupply1",
                "",
                "",
                "",
                "EEWT2140311",
                m,
                "PWR-500AC-F",
                1,
            ),
            (100601111, 100601110, 8, "PowerSupply1/1", "", "", "", "", "", "", "", 2),
            (
                100601120,
                1,
                6,
                "PowerSupply2",
                "PowerSupply2",
                "",
                "",
                "",
                "EEWT2140312",
                m,
                "PWR-500AC-F",
                1,
            ),
            (100601121, 100601120, 8, "PowerSupply2/1", "", "", "", "", "", "", "", 2),
            (100701110, 1, 7, "Fan1/1", "Fan1/1", "", "", "", "", m, "FAN-7002-F", 1),
            (100701111, 100701110, 8, "Fan1/1 sensor", "", "", "", "", "", "", "", 2),
            (100701210, 1, 7, "Fan2/1", "Fan2/1", "", "", "", "", m, "FAN-7002-F", 1),
            (100701211, 100701210, 8, "Fan2/1 sensor", "", "", "", "", "", "", "", 2),
        ]
    )
    # ENTITY-SENSOR-MIB: 1 type (8 celsius, 10 rpm, 12 truthvalue), 2 scale (9 units),
    # 3 precision, 4 value, 5 operStatus (1 ok, 2 unavailable, 3 nonoperational).
    s, t = "1.3.6.1.2.1.99.1.1.1", "1.3.6.1.4.1.30065.3.12.1.1.1"
    for idx, sensor_type, precision, value, status, warn, crit in [
        (100006001, 8, 1, 512, 1, 850, 950),  # 51.2 °C, warn 85, crit 95
        (100006002, 8, 1, 885, 1, 850, 1000),  # 88.5 °C: above the warning threshold
        (100601111, 12, 0, 1, 1, None, None),  # power supply 1 OK
        (100601121, 12, 0, 2, 3, None, None),  # power supply 2 failed
        (100701111, 10, 0, 7800, 1, None, None),
        (100701211, 10, 0, 0, 2, None, None),  # fan 2 unavailable
    ]:
        for col, val in ((1, sensor_type), (2, 9), (3, precision), (4, value), (5, status)):
            rows[f"{s}.{col}.{idx}"] = ("2", str(val))
        rows[f"{s}.6.{idx}"] = ("4", {8: "Celsius", 10: "RPM", 12: ""}[sensor_type])
        for col, val in ((3, warn), (4, crit)):
            # Arista reports a missing threshold as a huge sentinel value.
            rows[f"{t}.{col}.{idx}"] = ("2", str(val if val is not None else 2147483647))

    # LLDP: two uplinks to the core.
    loc, rem = "1.0.8802.1.1.2.1.3.7.1", "1.0.8802.1.1.2.1.4.1.1"
    for num, port, core, chassis in [
        (49, "Ethernet49/1", "core-sw-01", "001c7300aa01"),
        (50, "Ethernet50/1", "core-sw-02", "001c7300bb02"),
    ]:
        rows[f"{loc}.2.{num}"] = ("2", "5")
        rows[f"{loc}.3.{num}"] = ("4x", _hex(port))
        i = f"0.{num}.1"
        rows[f"{rem}.4.{i}"] = ("2", "4")
        rows[f"{rem}.5.{i}"] = ("4x", chassis)
        rows[f"{rem}.6.{i}"] = ("2", "5")
        rows[f"{rem}.7.{i}"] = ("4x", _hex("Ethernet3/1"))
        rows[f"{rem}.9.{i}"] = ("4", f"{core}.example.net")
    return rows


if __name__ == "__main__":
    write("cisco-switch", cisco_switch())
    write("arista-leaf", arista_leaf())
    print("written cisco-switch.snmprec, arista-leaf.snmprec")
