"""Firmware upgrade of one device over SSH (Netmiko). Synchronous: the job runner calls
it in a worker thread and follows its progress through ``Progress``.

Steps: pre-checks (version, free space, file already there) -> copy the image from the
file server -> verify the MD5 -> set the boot variable and save -> reload -> wait for the
device -> post-checks (the version it now runs). A dry run stops after the pre-checks;
without reload the image is left staged and set to boot.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import ClassVar

import paramiko
from netmiko import ConnectHandler, SSHDetect
from netmiko.base_connection import BaseConnection
from netmiko.exceptions import NetmikoBaseException

from app.discovery.hostkeys import HostKey, HostKeyError, pinned, verify
from app.discovery.ssh import (
    SshAuth,
    _first_line,
    _params,
    ssh_error_text,
    supported_platforms,
)
from app.plugins.registry import get_ssh_plugin

SSH_ERRORS = (NetmikoBaseException, paramiko.SSHException, OSError, EOFError, ValueError)
FREE_BYTES = re.compile(r"(\d+) bytes free")
MD5 = re.compile(r"\b([0-9a-fA-F]{32})\b")
ERROR = re.compile(r"^\s*%\s*Error|^%|\bError\b|No such file|Invalid input", re.MULTILINE)


class UpgradeError(Exception):
    """A step failed; the message says which and why."""


class Cancelled(Exception):
    """The job was cancelled before a step that changes the device."""


@dataclass(frozen=True)
class ImageSpec:
    version: str
    filename: str
    source_url: str | None = None
    size_bytes: int | None = None
    md5: str | None = None
    platform: str | None = None


@dataclass(frozen=True)
class Options:
    reload: bool = True
    dry_run: bool = False
    copy_vrf: str | None = None
    ssh_timeout: float = 15
    copy_timeout: float = 3600
    reload_wait: float = 120
    poll_interval: float = 30
    reload_timeout: float = 1800
    ssh_extra: dict = field(default_factory=dict)  # host key pinning (set by upgrade())


@dataclass
class Progress:
    """What the runner sees: callbacks for the step and the transcript, and an event it
    sets to cancel before the next step that changes the device."""

    on_step: Callable[[str], None] = lambda step: None
    on_log: Callable[[str], None] = lambda text: None
    on_version_before: Callable[[str | None], None] = lambda version: None
    cancel: threading.Event = field(default_factory=threading.Event)

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled("cancelled before this step")


@dataclass(frozen=True)
class Outcome:
    status: str  # succeeded | skipped | failed (ONTAP: updated, but post-update checks failed)
    message: str
    version_before: str | None
    version_after: str | None
    platform: str
    reloaded: bool = False


def same_version(a: str | None, b: str | None) -> bool:
    return bool(a and b) and a.strip().casefold() == b.strip().casefold()  # type: ignore[union-attr]


def compatible(device_platform: str | None, image_platform: str) -> bool:
    if not device_platform:
        return True
    family = {"cisco_ios": "ios", "cisco_xe": "ios"}
    return family.get(device_platform, device_platform) == family.get(
        image_platform, image_platform
    )


def _mb(size: int) -> str:
    return f"{size / 1_000_000:,.0f} MB"


# --- vendor drivers ---------------------------------------------------------------------


class Driver:
    filesystem: ClassVar[str] = "flash:"
    boot_keyword: ClassVar[str] = "boot system"
    save_command: ClassVar[str] = "write memory"
    # (pattern at the end of the output, reply)
    reload_answers: ClassVar[list[tuple[str, str]]] = [
        (r"Save\?\s*\[yes/no[^\]]*\]:?\s*$", "no"),
        (r"\[confirm\]\s*$", ""),
    ]
    copy_answers: ClassVar[list[tuple[str, str]]] = [
        (r"Destination filename \[[^\]]*\]\?\s*$", ""),
        (r"over\s*write\?\s*\[confirm\]\s*$", ""),
    ]

    def __init__(self, conn: BaseConnection, platform: str, run: Callable[..., str]):
        self.conn = conn
        self.platform = platform
        self.run = run

    def path(self, filename: str) -> str:
        return f"{self.filesystem}{filename}"

    def version(self) -> str | None:
        plugin = get_ssh_plugin(self.platform)
        if plugin is None:
            raise UpgradeError(f"no SSH plugin for platform {self.platform!r}")
        output = self.run("show version")
        try:
            return plugin.parse({"show version": output}).firmware_version
        except Exception as exc:  # TextFSM errors on unexpected output
            raise UpgradeError(f"could not read the version: {exc}") from None

    def directory(self) -> str:
        return self.run(f"dir {self.filesystem}")

    def md5(self, filename: str) -> str | None:
        output = self.run(f"verify /md5 {self.path(filename)}", timeout=600)
        match = re.search(r"=\s*([0-9a-fA-F]{32})", output) or MD5.search(output)
        return match.group(1).lower() if match else None

    def copy_command(self, image: ImageSpec, vrf: str | None) -> str:
        command = f"copy {image.source_url} {self.path(image.filename)}"
        return f"{command} vrf {vrf}" if vrf else command

    def boot_lines(self, filename: str) -> list[str]:
        return [f"no {self.boot_keyword}", f"{self.boot_keyword} {self.path(filename)}"]

    def reload_command(self) -> str:
        return "reload"


class IosDriver(Driver):
    """IOS and IOS-XE in bundle mode (``boot system flash:<image>``)."""


class NxosDriver(Driver):
    filesystem = "bootflash:"
    boot_keyword = "boot nxos"
    save_command = "copy running-config startup-config"
    reload_answers = [(r"\(y/n\)\?\s*\[n\]\s*$", "y")]
    copy_answers = [(r"\(y/n\)\?\s*\[n\]\s*$", "y")]

    def md5(self, filename: str) -> str | None:
        output = self.run(f"show file {self.path(filename)} md5sum", timeout=600)
        match = MD5.search(output)
        return match.group(1).lower() if match else None

    def boot_lines(self, filename: str) -> list[str]:
        return [f"{self.boot_keyword} {self.path(filename)}"]


class EosDriver(Driver):
    pass


DRIVERS: dict[str, type[Driver]] = {
    "cisco_ios": IosDriver,
    "cisco_xe": IosDriver,
    "cisco_nxos": NxosDriver,
    "arista_eos": EosDriver,
}


# Through the array API: app/storage/upgrade.py (ONTAP), app/storage/hpe_upgrade.py (NimbleOS).
API_UPGRADE_PLATFORMS = ("netapp_ontap", "hpe_nimble")
# Arrays whose OS the API cannot update: why, for the image form.
NO_API_UPGRADE = {
    "hpe_alletra": "the WSAPI arrays (Alletra MP / 9000, Primera, 3PAR) are updated through "
    "the Service Processor / SSMC or DSCC, not through their API; run their readiness checks "
    "from the Storage page before and after"
}


def upgrade_platforms() -> list[str]:
    return [*DRIVERS, *API_UPGRADE_PLATFORMS]


# --- the flow ---------------------------------------------------------------------------


class Session:
    """One SSH login with a transcript of every command."""

    def __init__(
        self,
        host: str,
        port: int,
        auth: SshAuth,
        platform: str,
        options: Options,
        progress: Progress,
    ):
        self.progress = progress
        params = _params(host, port, auth, options.ssh_timeout, options.ssh_extra)
        self.conn: BaseConnection = ConnectHandler(device_type=platform, **params)
        if auth.enable_secret and not self.conn.check_enable_mode():
            self.conn.enable()
        self.driver = DRIVERS[platform](self.conn, platform, self.run)

    def _log(self, command: str, output: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.progress.on_log(
            f"[{stamp}] $ {command}\n{output.strip()}\n"
            if output.strip()
            else f"[{stamp}] $ {command}\n"
        )

    def run(self, command: str, timeout: float = 60) -> str:
        output = self.conn.send_command(command, read_timeout=timeout)
        self._log(command, output)
        return output

    def dialog(self, command: str, answers: list[tuple[str, str]], timeout: float) -> str:
        """Send a command that may ask questions, answer them, and read up to the prompt.
        Raises EOFError/OSError when the device closes the session (reload)."""
        prompt = re.compile(re.escape(self.conn.base_prompt) + r"[^\n]*[>#]\s*$")
        self.conn.write_channel(self.conn.normalize_cmd(command))
        output = pending = ""
        deadline = time.monotonic() + timeout
        try:
            while True:
                chunk = self.conn.read_channel()
                if chunk:
                    output += chunk
                    pending += chunk
                    answer = next((r for p, r in answers if re.search(p, pending)), None)
                    if answer is not None:
                        self.conn.write_channel(answer + self.conn.RETURN)
                        pending = ""
                        continue
                    if prompt.search(pending):
                        return output
                elif getattr(self.conn.remote_conn, "closed", False):
                    raise EOFError("the device closed the session")
                if time.monotonic() > deadline:
                    raise UpgradeError(f"no answer to {command!r} within {timeout:.0f} s")
                time.sleep(0.2)
        finally:
            self._log(command, output)

    def config(self, lines: list[str]) -> str:
        output = self.conn.send_config_set(lines)
        self._log("configure: " + "; ".join(lines), output)
        return output

    def close(self) -> None:
        try:
            self.conn.disconnect()
        except Exception:  # noqa: BLE001 - the device may already have closed it
            pass


def detect_platform(
    host: str, port: int, auth: SshAuth, timeout: float, extra: dict | None = None
) -> str:
    detector = SSHDetect(device_type="autodetect", **_params(host, port, auth, timeout, extra))
    try:
        platform = detector.autodetect()
    finally:
        detector.connection.disconnect()
    if not platform:
        platforms = ", ".join(supported_platforms())
        raise UpgradeError(f"could not detect the platform; set it on the device ({platforms})")
    return platform


def _check_output(step: str, output: str) -> None:
    if ERROR.search(output):
        line = next((l for l in output.splitlines() if ERROR.search(l)), output)  # noqa: E741
        raise UpgradeError(f"{step}: {line.strip()}")


def _has_file(listing: str, filename: str) -> bool:
    return re.search(rf"(^|\s|/){re.escape(filename)}\s*$", listing, re.MULTILINE) is not None


def upgrade(
    host: str,
    port: int,
    auth: SshAuth,
    platform: str | None,
    image: ImageSpec,
    options: Options,
    progress: Progress,
    host_key: str | None = None,
    legacy_algorithms: bool = False,
) -> Outcome:
    """``host_key`` is the key stored on the device: the device must present it (or, with
    none stored, the policy decides) and every login of the upgrade is pinned to it."""
    try:
        key = HostKey(expected=host_key, legacy=legacy_algorithms)
        verify(host, port, key, options.ssh_timeout)
        with pinned(host, port, key) as extra:
            options = replace(options, ssh_extra=extra)
            return _upgrade(host, port, auth, platform, image, options, progress)
    except HostKeyError as exc:
        raise UpgradeError(str(exc)) from None
    except (UpgradeError, Cancelled):
        raise
    except SSH_ERRORS as exc:
        raise UpgradeError(ssh_error_text(exc, legacy_algorithms)) from None


def _upgrade(host, port, auth, platform, image, options, progress) -> Outcome:  # noqa: C901
    progress.on_step("pre-checks")
    if not platform:
        platform = detect_platform(host, port, auth, options.ssh_timeout, options.ssh_extra)
        progress.on_log(f"Detected platform: {platform}\n")
    if platform not in DRIVERS:
        raise UpgradeError(f"upgrades are not supported on {platform!r}")
    if image.platform and not compatible(platform, image.platform):
        raise UpgradeError(f"the image is for {image.platform}, the device is {platform}")

    session = Session(host, port, auth, platform, options, progress)
    try:
        driver = session.driver
        before = driver.version()
        progress.on_version_before(before)
        if same_version(before, image.version):
            return Outcome("skipped", f"already running {before}", before, before, platform)

        listing = driver.directory()
        present = _has_file(listing, image.filename)
        if present and image.md5:
            digest = driver.md5(image.filename)
            if digest != image.md5.lower():
                raise UpgradeError(
                    f"{driver.path(image.filename)} is already on the device but its MD5 is "
                    f"{digest or 'unknown'}, not {image.md5}; delete it and try again"
                )
        if not present:
            if not image.source_url:
                raise UpgradeError(
                    f"{driver.path(image.filename)} is not on the device and the image has no URL"
                )
            free = FREE_BYTES.search(listing)
            if image.size_bytes and free and int(free.group(1)) < image.size_bytes:
                raise UpgradeError(
                    f"not enough space on {driver.filesystem} {_mb(int(free.group(1)))} free, "
                    f"the image needs {_mb(image.size_bytes)}"
                )

        if options.dry_run:
            plan = (
                "is already on the device"
                if present
                else f"would be copied from {image.source_url}"
            )
            return Outcome(
                "succeeded",
                f"pre-checks passed: running {before}; {image.filename} {plan}"
                + ("; then reload" if options.reload else ""),
                before,
                None,
                platform,
            )

        if not present:
            progress.check_cancel()
            progress.on_step("copy")
            output = session.dialog(
                driver.copy_command(image, options.copy_vrf),
                driver.copy_answers,
                timeout=options.copy_timeout,
            )
            _check_output("copy", output)
            if not _has_file(driver.directory(), image.filename):
                raise UpgradeError(f"copy: {driver.path(image.filename)} is not on the device")
            if image.md5:
                progress.on_step("verify")
                digest = driver.md5(image.filename)
                if digest != image.md5.lower():
                    raise UpgradeError(
                        f"verify: the MD5 of the copied file is {digest or 'unknown'}, "
                        f"not {image.md5}"
                    )

        progress.check_cancel()
        progress.on_step("boot")
        _check_output("boot", session.config(driver.boot_lines(image.filename)))
        _check_output("save", session.run(driver.save_command, timeout=300))
        boot = session.run(f"show running-config | include {driver.boot_keyword}")
        if image.filename not in boot:
            raise UpgradeError(f"boot: the boot variable does not point to {image.filename}")

        if not options.reload:
            return Outcome(
                "succeeded",
                f"{image.filename} staged and set to boot; the device still runs {before} "
                "until it reloads",
                before,
                before,
                platform,
            )

        progress.check_cancel()
        progress.on_step("reload")
        try:
            output = session.dialog(driver.reload_command(), driver.reload_answers, timeout=60)
        except SSH_ERRORS:
            pass  # the device closed the session: it is reloading
        else:
            raise UpgradeError(f"reload: the device did not reload ({output.strip()[-200:]})")
    finally:
        session.close()

    progress.on_step("waiting")
    started = time.monotonic()
    time.sleep(options.reload_wait)
    last_error = "no answer"
    while True:
        try:
            session = Session(host, port, auth, platform, options, progress)
            break
        except SSH_ERRORS as exc:
            last_error = _first_line(exc)
        if time.monotonic() - started > options.reload_timeout:
            raise UpgradeError(
                f"the device did not come back within {options.reload_timeout:.0f} s "
                f"after the reload ({last_error})"
            )
        time.sleep(options.poll_interval)
    progress.on_log(f"Device back after {time.monotonic() - started:.0f} s\n")

    progress.on_step("post-checks")
    try:
        after = session.driver.version()
    finally:
        session.close()
    if not same_version(after, image.version):
        raise UpgradeError(f"the device came back running {after}, not {image.version}")
    return Outcome("succeeded", f"upgraded {before} → {after}", before, after, platform, True)
