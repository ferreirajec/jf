from __future__ import annotations

from typing import TypeVar

from app.plugins.base import SnmpDiscoveryPlugin

_plugins: dict[str, SnmpDiscoveryPlugin] = {}

P = TypeVar("P", bound=type[SnmpDiscoveryPlugin])

GENERIC_SNMP = "generic_snmp"


def register_plugin(cls: P) -> P:
    """Class decorator: instantiate and register a plugin under its metadata name."""
    name = cls.metadata.name
    if name in _plugins:
        raise ValueError(f"plugin {name!r} already registered")
    _plugins[name] = cls()
    return cls


def all_plugins() -> list[SnmpDiscoveryPlugin]:
    return list(_plugins.values())


def get_plugin(name: str) -> SnmpDiscoveryPlugin | None:
    return _plugins.get(name)


def select_snmp_plugin(
    sys_object_id: str | None, sys_description: str | None
) -> SnmpDiscoveryPlugin:
    for plugin in _plugins.values():
        if plugin.metadata.name != GENERIC_SNMP and plugin.matches(sys_object_id, sys_description):
            return plugin
    return _plugins[GENERIC_SNMP]
