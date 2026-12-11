import pytest

from app.plugins import select_snmp_plugin
from app.plugins.base import enterprise_number
from app.plugins.snmp_generic import text


@pytest.mark.parametrize(
    ("sys_object_id", "sys_descr", "plugin", "firmware"),
    [
        (
            "1.3.6.1.4.1.9.1.1227",
            "Cisco IOS Software, C3750E Software (C3750E-UNIVERSALK9-M), Version 15.2(4)E10, "
            "RELEASE SOFTWARE (fc2)",
            "cisco",
            "15.2(4)E10",
        ),
        (
            "1.3.6.1.4.1.9.12.3.1.3.1812",
            "Cisco NX-OS(tm) nxos.9.3.10.bin, Software (nxos), Version 9.3(10), RELEASE SOFTWARE",
            "cisco",
            "9.3(10)",
        ),
        (
            "1.3.6.1.4.1.30065.1.3011.7050.3741.48",
            "Arista Networks EOS version 4.30.1F running on an Arista DCS-7050SX3-48YC8",
            "arista",
            "4.30.1F",
        ),
        (
            "1.3.6.1.4.1.2636.1.1.1.2.82",
            "Juniper Networks, Inc. qfx5100-48s-6q Ethernet Switch, kernel JUNOS 21.4R3-S5.4",
            "juniper",
            "21.4R3-S5.4",
        ),
        ("1.3.6.1.4.1.789.2.5", "NetApp Release 9.13.1P5: Tue Mar 12 2024", "netapp", "9.13.1P5"),
        ("1.3.6.1.4.1.8072.3.2.10", "Linux server 6.8.0", "generic_snmp", None),
        (None, None, "generic_snmp", None),
    ],
)
def test_plugin_selection_and_firmware(sys_object_id, sys_descr, plugin, firmware):
    selected = select_snmp_plugin(sys_object_id, sys_descr)
    assert selected.metadata.name == plugin
    assert selected.parse_firmware(sys_descr) == firmware


def test_device_type_defaults():
    assert select_snmp_plugin("1.3.6.1.4.1.1588.2.1.1.1", None).default_device_type == "san-switch"
    assert select_snmp_plugin("1.3.6.1.4.1.12356.101.1.1", None).default_device_type == "firewall"


def test_enterprise_number():
    assert enterprise_number("1.3.6.1.4.1.9.1.1227") == 9
    assert enterprise_number("1.3.6.1.2.1.1") is None
    assert enterprise_number("") is None


def test_text_decoding():
    assert text(b"core-sw-01\x00") == "core-sw-01"
    assert text(b"\x00\x1c\x73\x00\xaa\x01") == "00:1c:73:00:aa:01"
    assert text(b"") is None
    assert text(None) is None
    assert text(42) == "42"
