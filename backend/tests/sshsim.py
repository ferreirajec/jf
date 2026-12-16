"""A tiny SSH server that imitates network-device CLIs with recorded output from
``tests/sshdata/<platform>/``. Used by the tests and by the CI smoke test.

    python -m tests.sshsim --host 127.0.0.1 --base-port 2200

serves cisco_ios on 2200, cisco_nxos on 2201, arista_eos on 2202 and two Fibre Channel
switches, one per fabric: a Brocade FOS switch on 2203 and a Cisco MDS on 2204. Login with
``SSH_USER``/``SSH_PASSWORD`` (or a key passed to ``start``); the Cisco IOS device
also asks for the enable secret.

The devices also play along with a firmware upgrade: ``dir``, ``copy <url> flash:``
(the file server offers the images in ``IMAGES``), ``verify /md5``, the boot variable in
configuration mode, saving the configuration and ``reload``, after which the device
refuses logins for a moment and comes back running the image it booted.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import asyncssh

DATA = Path(__file__).resolve().parent / "sshdata"
SSH_USER = "netops"
SSH_PASSWORD = "sshpass123"
ENABLE_SECRET = "enablepass123"


@dataclass(frozen=True)
class SimImage:
    """A firmware image the fake file server offers. Booting it rewrites the recorded
    ``show version`` with these replacements."""

    platform: str
    replacements: dict[str, str]
    size: int

    def md5(self, name: str) -> str:
        return hashlib.md5(name.encode()).hexdigest()  # noqa: S324 - not security


IMAGES = {
    "cat9k_iosxe.17.12.04.SPA.bin": SimImage(
        "cisco_ios", {"17.9.4a": "17.12.4", "17.09.04a": "17.12.04"}, 1_002_334_208
    ),
    "nxos64-cs.10.3.5.M.bin": SimImage(
        "cisco_nxos", {"9.3(12)": "10.3(5)", "9.3.12": "10.3.5"}, 1_503_219_712
    ),
    "EOS-4.32.2F.swi": SimImage(
        "arista_eos", {"4.31.2F": "4.32.2F", "4312F": "4322F"}, 1_098_907_648
    ),
}


@dataclass(frozen=True)
class Flash:
    name: str  # "flash:" or "bootflash:"
    total: int
    free: int  # before any copy
    files: tuple[tuple[str, int], ...]  # (name, size) already there
    boot: str  # boot variable


FLASH = {
    "cisco_ios": Flash(
        "flash:",
        1_621_966_848,
        1_124_659_200,
        (("packages.conf", 7_391), ("cat9k_iosxe.17.09.04a.SPA.bin", 494_272_512)),
        "flash:packages.conf",
    ),
    "cisco_nxos": Flash(
        "bootflash:",
        3_397_890_048,
        2_385_068_032,
        (("nxos.9.3.12.bin", 1_012_822_016),),
        "bootflash:nxos.9.3.12.bin",
    ),
    "arista_eos": Flash(
        "flash:",
        3_957_878_784,
        2_311_458_816,
        (("EOS-4.31.2F.swi", 1_046_478_848),),
        "flash:EOS-4.31.2F.swi",
    ),
    # The FC switches are only discovered, not updated: a nominal flash.
    "brocade_fos": Flash("", 0, 0, (), ""),
    "cisco_mds": Flash(
        "bootflash:",
        4_001_760_000,
        3_000_000_000,
        (("m9100-s5ek9-mz.8.4.2c.bin", 238_000_000),),
        "bootflash:m9100-s5ek9-mz.8.4.2c.bin",
    ),
}


@dataclass
class SimDevice:
    platform: str
    hostname: str
    enable_secret: str | None = None
    reload_seconds: float = 2.0
    # State an upgrade changes; reset() puts it back.
    files: dict[str, tuple[int, str]] = field(default_factory=dict)  # name -> (size, md5)
    boot: str = ""
    saved_boot: str = ""
    running_image: str | None = None  # an IMAGES key once upgraded
    down_until: float = 0.0
    reloads: int = 0

    def __post_init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        flash = self.flash
        self.files = {
            name: (size, hashlib.md5(name.encode()).hexdigest()) for name, size in flash.files
        }  # noqa: S324
        self.boot = self.saved_boot = flash.boot
        self.running_image = None
        self.down_until = 0.0
        self.reloads = 0

    @property
    def flash(self) -> Flash:
        return FLASH[self.platform]

    @property
    def is_down(self) -> bool:
        return time.monotonic() < self.down_until

    @property
    def free(self) -> int:
        added = sum(
            size for name, (size, _) in self.files.items() if name not in dict(self.flash.files)
        )
        return self.flash.free - added

    @property
    def outputs(self) -> dict[str, str]:
        folder = DATA / self.platform
        outputs = {f.stem.replace("_", " "): f.read_text() for f in folder.glob("*.txt")}
        if self.running_image:
            for old, new in IMAGES[self.running_image].replacements.items():
                outputs["show version"] = outputs["show version"].replace(old, new)
        return outputs

    # --- generated output ---------------------------------------------------------

    def dir_listing(self) -> str:
        fs = self.flash.name
        if self.platform == "cisco_nxos":
            lines = [
                f"  {size:>12}    Dec 01 10:00:00 2026  {name}"
                for name, (size, _) in self.files.items()
            ]
            used = self.flash.total - self.free
            return "\n".join(
                [
                    *lines,
                    "",
                    f"Usage for {fs}//sup-local",
                    f" {used} bytes used",
                    f" {self.free} bytes free",
                    f" {self.flash.total} bytes total",
                ]
            )
        lines = [
            f"{n:>5}  -rw-  {size:>12}  Dec 1 2026 10:00:00 +00:00  {name}"
            for n, (name, (size, _)) in enumerate(self.files.items(), start=1)
        ]
        return "\n".join(
            [
                f"Directory of {fs}/",
                "",
                *lines,
                "",
                f"{self.flash.total} bytes total ({self.free} bytes free)",
            ]
        )

    def running_config(self) -> str:
        lines = [f"hostname {self.hostname}"]
        if self.boot:
            keyword = "boot nxos" if self.platform == "cisco_nxos" else "boot system"
            lines.append(f"{keyword} {self.boot}")
        return "\n".join(lines)

    def copy(self, url: str, dest: str) -> str:
        image = IMAGES.get(url.rstrip("/").rsplit("/", 1)[-1])
        if image is None:
            return f"%Error opening {url} (No such file or directory)"
        name = dest.split(":", 1)[-1].lstrip("/")
        if image.size > self.free:
            return f"%Error copying {url} (Not enough space on device)"
        self.files[name] = (image.size, image.md5(url.rsplit("/", 1)[-1]))
        if self.platform == "cisco_nxos":
            return "Copy complete, now saving to disk (please wait)...\nCopy complete."
        if self.platform == "arista_eos":
            return "Copy completed successfully."
        return (
            f"Accessing {url}...\n{'!' * 32}\n[OK - {image.size} bytes]\n\n"
            f"{image.size} bytes copied in 41.120 secs"
        )

    def md5(self, path: str) -> str | None:
        entry = self.files.get(path.split(":", 1)[-1].lstrip("/"))
        return entry[1] if entry else None

    def do_reload(self) -> None:
        name = self.saved_boot.split(":", 1)[-1].lstrip("/")
        if name in IMAGES and name in self.files:
            self.running_image = name
        elif name in dict(self.flash.files):
            self.running_image = None
        self.boot = self.saved_boot
        self.reloads += 1
        self.down_until = time.monotonic() + self.reload_seconds


DEVICES = (
    ("cisco_ios", "lab-sw-02", ENABLE_SECRET),
    ("cisco_nxos", "lab-nx-01", None),
    ("arista_eos", "lab-leaf-02", None),
    ("brocade_fos", "fabA-sw01", None),
    ("cisco_mds", "fabB-mds01", None),
)

# Replies some session-preparation commands wait for.
SETUP_REPLIES = {
    "arista_eos": {
        "terminal width 511": "Width set to 511 columns.",
        "terminal length 0": "Pagination disabled.",
    },
}
INVALID = "% Invalid input detected at '^' marker."
CONFIG_COMMANDS = {"configure terminal", "configure", "config terminal", "config term", "conf t"}
SAVE_COMMANDS = {"write memory", "write", "wr", "copy running-config startup-config"}
SAVED = {
    "cisco_ios": "Building configuration...\n[OK]",
    "cisco_nxos": "[########################################] 100%\nCopy complete.",
    "arista_eos": "Copy completed successfully.",
}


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
    config = False
    stdout = process.stdout

    def prompt() -> str:
        if device.platform == "brocade_fos":
            return f"{device.hostname}:FID128:admin> "
        if config:
            return f"{device.hostname}(config)#"
        return f"{device.hostname}{'#' if enabled else '>'}"

    async def ask(question: str) -> str:
        stdout.write(question)
        return (await process.stdin.readline()).strip()

    stdout.write(f"\r\n{prompt()}")
    try:
        while True:
            line = await process.stdin.readline()
            if not line:
                break
            command = " ".join(line.strip().split())
            reply = ""
            if command in ("exit", "quit", "logout") and not config:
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
            elif config:
                if command in ("end", "exit"):
                    config = False
                elif command == "no boot system":
                    device.boot = ""
                elif m := re.fullmatch(r"boot (?:system|nxos) (\S+)", command):
                    device.boot = m.group(1)
            elif command in CONFIG_COMMANDS:
                config = True
                reply = "Enter configuration commands, one per line.  End with CNTL/Z."
            elif command in SAVE_COMMANDS:
                device.saved_boot = device.boot
                reply = SAVED[device.platform]
            elif command in ("reload", "reload now"):
                if device.platform == "cisco_nxos":
                    answer = await ask("This command will reboot the system. (y/n)?  [n] ")
                    if answer.lower() != "y":
                        reply = ""
                        stdout.write(prompt())
                        continue
                else:
                    if device.boot != device.saved_boot:
                        await ask("System configuration has been modified. Save? [yes/no]: ")
                    answer = await ask("Proceed with reload? [confirm]")
                    if answer.lower() not in ("", "y", "yes"):
                        stdout.write(prompt())
                        continue
                stdout.write("\r\nReload requested\r\n")
                device.do_reload()
                break
            elif command:
                base, _, pipe = command.partition("|")
                base = base.strip()
                if base in ("dir", f"dir {device.flash.name}"):
                    output = device.dir_listing()
                elif base == "show running-config":
                    output = device.running_config()
                elif m := re.fullmatch(r"copy (\S+://\S+) (\S+:\S*)(?: vrf \S+)?", base):
                    url, dest = m.groups()
                    default = url.rsplit("/", 1)[-1]
                    if device.platform == "cisco_ios":
                        name = await ask(f"Destination filename [{default}]? ") or default
                        dest = f"{device.flash.name}{name}"
                    output = device.copy(url, dest)
                elif m := re.fullmatch(r"verify /md5 (\S+)", base):
                    digest = device.md5(m.group(1))
                    output = (
                        f"{'.' * 20}Done!\nverify /md5 ({m.group(1)}) = {digest}"
                        if digest
                        else f"%Error verifying {m.group(1)} (No such file or directory)"
                    )
                elif m := re.fullmatch(r"show file (\S+) md5sum", base):
                    output = device.md5(m.group(1)) or "No such file or directory"
                elif base in outputs:
                    output = outputs[base]
                elif base in replies:
                    output = replies[base]
                elif base.startswith("terminal "):
                    output = ""
                elif device.platform == "brocade_fos":
                    output = f"rbash: {base.split()[0]}: command not found"
                else:
                    output = INVALID
                reply = _filtered(output, pipe) if pipe else output
            body = reply.rstrip("\n").replace("\n", "\r\n")
            stdout.write((body + "\r\n" if body else "") + prompt())
    except (asyncssh.BreakReceived, asyncssh.TerminalSizeChanged, BrokenPipeError):
        pass
    process.exit(0)


class _Server(asyncssh.SSHServer):
    def __init__(self, device: SimDevice, authorized_keys: asyncssh.SSHAuthorizedKeys | None):
        self._device = device
        self._keys = authorized_keys

    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        # A device that is reloading refuses every login.
        return not self._device.is_down and username == SSH_USER and password == SSH_PASSWORD

    def public_key_auth_supported(self) -> bool:
        return self._keys is not None

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        return (
            not self._device.is_down
            and username == SSH_USER
            and self._keys is not None
            and self._keys.validate(key, "", "") is not None
        )


async def start(
    host: str = "127.0.0.1",
    base_port: int = 0,
    authorized_key: str | None = None,
    reload_seconds: float = 2.0,
) -> list[tuple[SimDevice, int, asyncssh.SSHAcceptor]]:
    """Start one listener per device. Returns (device, port, server); the device holds
    the state an upgrade changes (``device.reset()`` puts it back)."""
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    keys = asyncssh.import_authorized_keys(authorized_key) if authorized_key else None
    started = []
    for offset, (platform, hostname, secret) in enumerate(DEVICES):
        device = SimDevice(platform, hostname, secret, reload_seconds)
        server = await asyncssh.create_server(
            lambda d=device: _Server(d, keys),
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


# What an old IOS 12.x / 15.x SSH server offers: SHA-1 key exchange and ssh-rsa only.
LEGACY_KEX = ("diffie-hellman-group14-sha1", "diffie-hellman-group1-sha1")
LEGACY_HOST_KEY_ALGS = ("ssh-rsa",)


async def start_legacy(
    host: str = "127.0.0.1", port: int = 0
) -> tuple[SimDevice, int, asyncssh.SSHAcceptor]:
    """One old Cisco IOS switch that only knows legacy algorithms."""
    device = SimDevice("cisco_ios", "old-sw-01", ENABLE_SECRET, 0.5)
    key = asyncssh.generate_private_key("ssh-rsa", key_size=2048)
    key.sig_algorithms = tuple(a.encode() for a in LEGACY_HOST_KEY_ALGS)  # no rsa-sha2-*
    server = await asyncssh.create_server(
        lambda: _Server(device, None),
        host,
        port,
        server_host_keys=[key],
        kex_algs=list(LEGACY_KEX),
        process_factory=lambda p: _cli(p, device),
        line_editor=True,
        line_echo=True,
        encoding="utf-8",
    )
    return device, server.sockets[0].getsockname()[1], server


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
