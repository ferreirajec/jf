"""Thin async SNMP client over pysnmp, for SNMP v2c and v3."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pysnmp.hlapi.v3arch.asyncio import (
    CommunityData,
    ContextData,
    ObjectIdentity,
    ObjectType,
    SnmpEngine,
    UdpTransportTarget,
    UsmUserData,
    bulk_walk_cmd,
    get_cmd,
    usm3DESEDEPrivProtocol,
    usmAesCfb128Protocol,
    usmAesCfb192Protocol,
    usmAesCfb256Protocol,
    usmDESPrivProtocol,
    usmHMAC128SHA224AuthProtocol,
    usmHMAC192SHA256AuthProtocol,
    usmHMAC256SHA384AuthProtocol,
    usmHMAC384SHA512AuthProtocol,
    usmHMACMD5AuthProtocol,
    usmHMACSHAAuthProtocol,
)
from pysnmp.proto.rfc1902 import Integer, ObjectIdentifier, OctetString, TimeTicks

AuthProtocol = Literal["MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512"]
PrivProtocol = Literal["DES", "3DES", "AES", "AES192", "AES256"]

AUTH_PROTOCOLS = {
    "MD5": usmHMACMD5AuthProtocol,
    "SHA": usmHMACSHAAuthProtocol,
    "SHA224": usmHMAC128SHA224AuthProtocol,
    "SHA256": usmHMAC192SHA256AuthProtocol,
    "SHA384": usmHMAC256SHA384AuthProtocol,
    "SHA512": usmHMAC384SHA512AuthProtocol,
}
PRIV_PROTOCOLS = {
    "DES": usmDESPrivProtocol,
    "3DES": usm3DESEDEPrivProtocol,
    "AES": usmAesCfb128Protocol,
    "AES192": usmAesCfb192Protocol,
    "AES256": usmAesCfb256Protocol,
}


class SnmpError(Exception):
    pass


@dataclass(frozen=True)
class SnmpV2c:
    community: str


@dataclass(frozen=True)
class SnmpV3:
    username: str
    auth_protocol: AuthProtocol | None = None
    auth_password: str | None = None
    priv_protocol: PrivProtocol | None = None
    priv_password: str | None = None
    context_name: str = ""


SnmpAuth = SnmpV2c | SnmpV3

Value = str | int | bytes | None


def _convert(value: object) -> Value:
    if isinstance(value, ObjectIdentifier):
        return str(value)
    if isinstance(value, TimeTicks | Integer):
        return int(value)
    if isinstance(value, OctetString):
        return bytes(value.asOctets())
    if value.__class__.__name__ in ("NoSuchObject", "NoSuchInstance", "EndOfMibView"):
        return None
    try:
        return int(value)  # Counter32, Gauge32, ...
    except (TypeError, ValueError):
        return str(value)


class SnmpClient:
    def __init__(
        self, host: str, auth: SnmpAuth, port: int = 161, timeout: float = 3, retries: int = 1
    ):
        self.host = host
        self.port = port
        self.auth = auth
        self.timeout = timeout
        self.retries = retries
        self._engine = SnmpEngine()

    def _auth_data(self) -> CommunityData | UsmUserData:
        if isinstance(self.auth, SnmpV2c):
            return CommunityData(self.auth.community, mpModel=1)
        a = self.auth
        kwargs: dict = {}
        if a.auth_protocol:
            kwargs["authKey"] = a.auth_password
            kwargs["authProtocol"] = AUTH_PROTOCOLS[a.auth_protocol]
        if a.priv_protocol:
            kwargs["privKey"] = a.priv_password
            kwargs["privProtocol"] = PRIV_PROTOCOLS[a.priv_protocol]
        return UsmUserData(a.username, **kwargs)

    def _context(self) -> ContextData:
        name = self.auth.context_name if isinstance(self.auth, SnmpV3) else ""
        return ContextData(contextName=name)

    async def _target(self) -> UdpTransportTarget:
        try:
            return await UdpTransportTarget.create(
                (self.host, self.port), timeout=self.timeout, retries=self.retries
            )
        except Exception as exc:
            raise SnmpError(f"cannot resolve {self.host}: {exc}") from exc

    async def get(self, *oids: str) -> dict[str, Value]:
        error_indication, error_status, error_index, var_binds = await get_cmd(
            self._engine,
            self._auth_data(),
            await self._target(),
            self._context(),
            *(ObjectType(ObjectIdentity(o)) for o in oids),
        )
        if error_indication:
            raise SnmpError(str(error_indication))
        if error_status:
            raise SnmpError(f"{error_status.prettyPrint()} at index {error_index}")
        return {str(name): _convert(value) for name, value in var_binds}

    async def walk(self, oid: str, max_rows: int = 10_000) -> dict[str, Value]:
        """Walk a subtree. Returns {full_oid: value}, empty if the device has no such table."""
        result: dict[str, Value] = {}
        async for error_indication, error_status, error_index, var_binds in bulk_walk_cmd(
            self._engine,
            self._auth_data(),
            await self._target(),
            self._context(),
            0,
            25,
            ObjectType(ObjectIdentity(oid)),
            lexicographicMode=False,
        ):
            if error_indication:
                raise SnmpError(str(error_indication))
            if error_status:
                raise SnmpError(f"{error_status.prettyPrint()} at index {error_index}")
            for name, value in var_binds:
                result[str(name)] = _convert(value)
            if len(result) >= max_rows:
                break
        return result

    def close(self) -> None:
        self._engine.close_dispatcher()
