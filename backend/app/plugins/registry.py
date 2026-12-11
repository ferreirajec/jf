from __future__ import annotations

from typing import Any, TypeVar

from app.plugins.base import SnmpDiscoveryPlugin, SshDiscoveryPlugin

_plugins: dict[str, Any] = {}

P = TypeVar("P", bound=type)

GENERIC_SNMP = "generic_snmp"


def register_plugin(cls: P) -> P:
    """Class decorator: instantiate and register a plugin under its metadata name."""
    name = cls.metadata.name
    if name in _plugins:
        raise ValueError(f"plugin {name!r} already registered")
    _plugins[name] = cls()
    return cls


def all_plugins() -> list[SnmpDiscoveryPlugin | SshDiscoveryPlugin]:
    return list(_plugins.values())


def get_plugin(name: str) -> SnmpDiscoveryPlugin | SshDiscoveryPlugin | None:
    return _plugins.get(name)


def ssh_plugins() -> list[SshDiscoveryPlugin]:
    return [p for p in _plugins.values() if isinstance(p, SshDiscoveryPlugin)]


def get_ssh_plugin(platform: str) -> SshDiscoveryPlugin | None:
    return next((p for p in ssh_plugins() if platform in p.platforms), None)


def select_snmp_plugin(
    sys_object_id: str | None, sys_description: str | None
) -> SnmpDiscoveryPlugin:
    for plugin in _plugins.values():
        if not isinstance(plugin, SnmpDiscoveryPlugin):
            continue
        if plugin.metadata.name != GENERIC_SNMP and plugin.matches(sys_object_id, sys_description):
            return plugin
    return _plugins[GENERIC_SNMP]
