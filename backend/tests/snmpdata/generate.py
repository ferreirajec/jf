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
    return rows


if __name__ == "__main__":
    write("cisco-switch", cisco_switch())
    print("written cisco-switch.snmprec")
