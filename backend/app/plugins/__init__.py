"""Vendor plugins. Importing this package registers every built-in plugin."""

from app.plugins import snmp_generic, ssh_cli, vendors  # noqa: F401
from app.plugins.registry import all_plugins, get_plugin, select_snmp_plugin

__all__ = ["all_plugins", "get_plugin", "select_snmp_plugin"]
