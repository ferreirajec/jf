"""A tiny SSH server that imitates network-device CLIs with recorded output from
``tests/sshdata/<platform>/``. Used by the tests and by the CI smoke test.

    python -m tests.sshsim --host 127.0.0.1 --base-port 2200

serves cisco_ios on 2200, cisco_nxos on 2201 and arista_eos on 2202. Login with
``SSH_USER``/``SSH_PASSWORD`` (or a key passed to ``start``); the Cisco IOS device
also asks for the enable secret.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from dataclasses import dataclass
from pathlib import Path

import asyncssh

DATA = Path(__file__).resolve().parent / "sshdata"
SSH_USER = "netops"
SSH_PASSWORD = "sshpass123"
ENABLE_SECRET = "enablepass123"


@dataclass(frozen=True)
class SimDevice:
    platform: str
    hostname: str
    enable_secret: str | None = None

    @property
    def outputs(self) -> dict[str, str]:
        folder = DATA / self.platform
        return {f.stem.replace("_", " "): f.read_text() for f in folder.glob("*.txt")}


DEVICES = (
    SimDevice("cisco_ios", "lab-sw-02", ENABLE_SECRET),
    SimDevice("cisco_nxos", "lab-nx-01"),
    SimDevice("arista_eos", "lab-leaf-02"),
)

# Replies some session-preparation commands wait for.
SETUP_REPLIES = {
    "arista_eos": {
        "terminal width 511": "Width set to 511 columns.",
        "terminal length 0": "Pagination disabled.",
    },
}
INVALID = "% Invalid input detected at '^' marker."


def _filtered(output: str, pipe: str) -> str:
    """Support ``| include <regex>``."""
    verb, _, arg = pipe.strip().partition(" ")
    if verb in ("i", "inc", "include") and arg:
        return "\n".join(line for line in output.splitlines() if re.search(arg, line))
    return output


async def _cli(process: asyncssh.SSHServerProcess, device: SimDevice) -> None:
    outputs = device.outputs
    replies = SETUP_REPLIES.get(device.platform, {})
    enabled = device.enable_secret is None
    stdout = process.stdout

    def prompt() -> str:
        return f"{device.hostname}{'#' if enabled else '>'}"

    stdout.write(f"\r\n{prompt()}")
    try:
        while True:
            line = await process.stdin.readline()
            if not line:
                break
            command = " ".join(line.strip().split())
            reply = ""
            if command in ("exit", "quit", "logout"):
                break
            if command == "enable" and not enabled:
                stdout.write("Password: ")
                process.channel.set_echo(False)
                secret = (await process.stdin.readline()).strip()
                process.channel.set_echo(True)
                if secret == device.enable_secret:
                    enabled = True
                else:
                    reply = "% Access denied"
            elif command:
                base, _, pipe = command.partition("|")
                base = base.strip()
                if base in outputs:
                    reply = _filtered(outputs[base], pipe) if pipe else outputs[base]
                elif base in replies:
                    reply = replies[base]
                elif base.startswith("terminal "):
                    reply = ""
                else:
                    reply = INVALID
            body = reply.rstrip("\n").replace("\n", "\r\n")
            stdout.write((body + "\r\n" if body else "") + prompt())
    except (asyncssh.BreakReceived, asyncssh.TerminalSizeChanged, BrokenPipeError):
        pass
    process.exit(0)


class _Server(asyncssh.SSHServer):
    def __init__(self, authorized_keys: asyncssh.SSHAuthorizedKeys | None):
        self._keys = authorized_keys

    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return username == SSH_USER and password == SSH_PASSWORD

    def public_key_auth_supported(self) -> bool:
        return self._keys is not None

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        return (
            username == SSH_USER
            and self._keys is not None
            and self._keys.validate(key, "", "") is not None
        )


async def start(
    host: str = "127.0.0.1", base_port: int = 0, authorized_key: str | None = None
) -> list[tuple[SimDevice, int, asyncssh.SSHAcceptor]]:
    """Start one listener per device. Returns (device, port, server)."""
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    keys = asyncssh.import_authorized_keys(authorized_key) if authorized_key else None
    started = []
    for offset, device in enumerate(DEVICES):
        server = await asyncssh.create_server(
            lambda: _Server(keys),
            host,
            base_port + offset if base_port else 0,
            server_host_keys=[host_key],
            process_factory=lambda p, d=device: _cli(p, d),
            line_editor=True,
            line_echo=True,
            encoding="utf-8",
        )
        port = server.sockets[0].getsockname()[1]
        started.append((device, port, server))
    return started


async def _main(host: str, base_port: int) -> None:
    for device, port, _ in await start(host, base_port):
        print(f"{device.platform} {device.hostname} listening on {host}:{port}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--base-port", type=int, default=2200)
    args = parser.parse_args()
    asyncio.run(_main(args.host, args.base_port))
