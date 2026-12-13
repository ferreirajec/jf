"""Run VMware's vCenter simulator (vcsim, from govmomi) for the tests and the smoke test.

vcsim is a Go binary, not a Python package: the tests look for it in $VCSIM, on the PATH
or in /var/tmp/vcsim, and are skipped without it unless REQUIRE_VCSIM is set (CI installs
a pinned release, see .github/workflows/ci.yml).

Inventory (with the defaults below): datacenter DC0 with cluster DC0_C0 (hosts
DC0_C0_H0, DC0_C0_H1), standalone host DC0_H0, one local datastore, the "VM Network"
port group, a distributed switch DVS0 with port group DC0_DVPG0, and two VMs per host.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

USERNAME = "svc-dcm-reader"  # vcsim cannot take an "@" in it
PASSWORD = "vcsim-pass-7731"
VERSION = "v0.56.2"  # pinned in CI with its checksum


def binary() -> str | None:
    for candidate in (os.environ.get("VCSIM"), shutil.which("vcsim"), "/var/tmp/vcsim/vcsim"):
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Running:
    process: subprocess.Popen
    host: str
    port: int

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()


def start(host: str = "127.0.0.1", port: int | None = None, path: str | None = None) -> Running:
    path = path or binary()
    if path is None:
        raise FileNotFoundError("vcsim not found (set VCSIM to its path)")
    port = port or _free_port()
    process = subprocess.Popen(
        [
            path,
            "-l",
            f"{host}:{port}",
            "-username",
            USERNAME,
            "-password",
            PASSWORD,
            "-dc",
            "1",
            "-cluster",
            "1",
            "-host",
            "2",
            "-standalone-host",
            "1",
            "-vm",
            "2",
            "-ds",
            "1",
            "-pg",
            "1",
        ],  # fmt: skip
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return Running(process, host, port)
        except OSError:
            if process.poll() is not None:
                raise RuntimeError(f"vcsim exited: {process.stdout.read()}") from None
            time.sleep(0.2)
    process.kill()
    raise RuntimeError("vcsim did not start")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8989)
    args = parser.parse_args()
    running = start(args.host, args.port)
    print(f"vcsim listening on {args.host}:{args.port} as {USERNAME}", flush=True)
    try:
        running.process.wait()
    except KeyboardInterrupt:
        running.stop()
