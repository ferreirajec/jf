"""NimbleOS software update (HPE Alletra 5000 / 6000, Nimble) through the REST API, as a
firmware-upgrade job. Same steps, and the same job runner, as the ONTAP update
(app.storage.upgrade):

    pre-checks   group version, no update or download already running, the version
                 offered to the group (software_versions) and not blocked, and the
                 readiness checks of app.storage.hpe_readiness (controllers active /
                 standby, data and FC ports on both controllers, host logins, alarms...)
    copy         POST /v1/groups/{id}/actions/software_download {version}: the array fetches
                 the package from HPE (InfoSight) itself, followed until it is downloaded
    verify       POST .../actions/software_update_precheck: NimbleOS's own update checks
    upgrade      POST .../actions/software_update_start: the non-disruptive update, one
                 controller at a time with a failover, followed until the group runs the
                 new version
    post-checks  every array runs the new version, and the readiness checks again

The image of a NimbleOS update names the version (6.1.2.300 or 6.1.2.300-1045123-opt); its
file name and URL are not used, because the array downloads the package itself.

A dry run stops after the pre-checks (and runs NimbleOS's update checks when the package is
already on the array). Without "reload" the job stops after the checks, with the package
downloaded. NimbleOS cannot pause an update: a cancellation while it runs stops DCM
following it, not the update.

The WSAPI arrays (Alletra MP / 9000, Primera, 3PAR) have no OS-update call: they are
updated through the Service Processor / SSMC or DSCC; DCM offers the readiness checks.
"""

from __future__ import annotations

import asyncio
import time

from app.jobs.upgrade import Cancelled, ImageSpec, Options, Outcome, same_version
from app.storage.base import Hooks, StorageError
from app.storage.hpe_nimble import NimbleDriver, short_version
from app.storage.hpe_readiness import NIMBLE_IDLE_UPDATE, nimble_readiness
from app.storage.readiness import Report
from app.storage.upgrade import UpdateTimes, _first

PLATFORM = "hpe_nimble"
DOWNLOADED = ("downloaded", "ready", "installed")
FAILED_UPDATE = ("failed", "error", "aborted", "paused", "stopped")


def matches(version: str | None, wanted: str) -> bool:
    """6.1.2.300-1045123-opt matches 6.1.2.300 and itself."""
    return same_version(version, wanted) or same_version(short_version(version), wanted)


async def _group(driver: NimbleDriver) -> dict:
    groups = await driver.list("groups")
    if not groups:
        raise StorageError("the array returned no group")
    return groups[0]


async def _action(driver: NimbleDriver, group: dict, action: str, **params: object) -> dict:
    return await driver.request(
        "POST",
        f"/v1/groups/{group['id']}/actions/{action}",
        json={"data": {"id": group["id"], **params}},
    )


async def _offered(driver: NimbleDriver, version: str) -> tuple[dict | None, list[dict]]:
    versions = await driver.list("software_versions")
    return next((v for v in versions if matches(v.get("version"), version)), None), versions


async def _health(
    driver: NimbleDriver, hooks: Hooks, when: str, fabrics: dict[str, set[str]] | None
) -> Report:
    report = await nimble_readiness(driver, fabrics)
    await hooks.log(f"Storage health checks {when}: {report.summary()}\n{report.text()}")
    return report


async def _download(
    driver: NimbleDriver, group: dict, version: str, hooks: Hooks, times: UpdateTimes
) -> None:
    await _action(driver, group, "software_download", version=version)
    deadline = time.monotonic() + times.copy_timeout
    last = ""
    while True:
        offered, _ = await _offered(driver, version)
        group = await _group(driver)
        status = (offered or {}).get("status")
        total, done = (offered or {}).get("total_bytes"), (offered or {}).get("downloaded_bytes")
        line = f"download {status or '?'}" + (
            f": {100 * done / total:.0f}%" if total and done is not None else ""
        )
        if line != last:
            await hooks.log(f"[{time.strftime('%H:%M:%S')}] {line}\n")
            last = line
        else:
            await hooks.step("copy")
        if status in DOWNLOADED:
            return
        if group.get("update_download_error_code") or status in ("failed", "error"):
            raise StorageError(
                f"the download of {version} failed "
                f"(error {group.get('update_download_error_code') or status})"
            )
        try:
            await hooks.check_cancel()
        except Cancelled:
            await _action(driver, group, "software_cancel_download")
            raise Cancelled("cancelled: the download was stopped on the array") from None
        if time.monotonic() > deadline:
            raise StorageError(f"the download did not finish within {times.copy_timeout:.0f} s")
        await asyncio.sleep(times.poll_interval)


async def _precheck(driver: NimbleDriver, group: dict, hooks: Hooks) -> str:
    try:
        answer = await _action(driver, group, "software_update_precheck")
    except StorageError as exc:
        raise StorageError(f"NimbleOS update checks failed: {exc}") from None
    answer = answer if isinstance(answer, dict) else {}
    for message in answer.get("messages") or []:
        await hooks.log(f"  [{message.get('severity') or 'info'}] {message.get('text')}\n")
    return "NimbleOS update checks passed"


async def _follow(driver: NimbleDriver, version: str, hooks: Hooks, times: UpdateTimes) -> dict:
    """Polls the group until it runs ``version``. The management address moves between
    controllers during the update: failed reads are retried (with a new session)."""
    deadline = time.monotonic() + times.update_timeout
    last, errors = "", 0
    while True:
        try:
            group = await _group(driver)
        except StorageError as exc:
            errors += 1
            driver.token = None  # the session may not survive the failover
            line = f"array not answering ({exc})"
        else:
            errors = 0
            state = group.get("update_state")
            progress = group.get("update_progress_msg")
            line = f"update {state or '?'}: NimbleOS {group.get('version_current')}" + (
                f", {progress}" if progress else ""
            )
            if matches(group.get("version_current"), version) and state in NIMBLE_IDLE_UPDATE:
                await hooks.log(f"[{time.strftime('%H:%M:%S')}] {line}\n")
                return group
            if group.get("update_error_code") or (state or "").lower() in FAILED_UPDATE:
                raise StorageError(
                    f"the update is {state}"
                    + (
                        f" (error {group['update_error_code']})"
                        if group.get("update_error_code")
                        else ""
                    )
                    + (f": {progress}" if progress else "")
                    + "; resume it on the array (software_update_resume) or call HPE support"
                )
        if line != last:
            await hooks.log(f"[{time.strftime('%H:%M:%S')}] {line}\n")
            last = line
        else:
            await hooks.step("upgrade")  # keeps the job's heartbeat
        try:
            await hooks.check_cancel()
        except Cancelled:
            raise Cancelled(
                "cancelled: DCM stopped following the update, which goes on on the array "
                "(NimbleOS cannot pause it)"
            ) from None
        if time.monotonic() > deadline:
            raise StorageError(
                f"the update did not finish within {times.update_timeout / 3600:.1f} h; "
                "it may still be running on the array"
            )
        await asyncio.sleep(times.poll_interval)


async def update_nimble(
    driver: NimbleDriver,
    image: ImageSpec,
    options: Options,
    hooks: Hooks,
    times: UpdateTimes,
    fabrics: dict[str, set[str]] | None = None,
) -> Outcome:
    await hooks.step("pre-checks")
    group = await _group(driver)
    before = short_version(group.get("version_current"))
    state = group.get("update_state")
    await hooks.log(
        f"Group {group.get('name')} runs NimbleOS {group.get('version_current')}; "
        f"update state {state or '-'}\n"
    )
    if matches(group.get("version_current"), image.version):
        return Outcome("skipped", f"already running {before}", before, before, PLATFORM)
    if state not in NIMBLE_IDLE_UPDATE:
        raise StorageError(f"a NimbleOS update is already {state} on the group")
    if group.get("update_downloading"):
        raise StorageError("a software download is already under way on the group")
    offered, versions = await _offered(driver, image.version)
    await hooks.log(
        "Versions offered to the group: "
        + (", ".join(f"{v.get('version')} ({v.get('status')})" for v in versions) or "none")
        + "\n"
    )
    if offered is None:
        raise StorageError(
            f"NimbleOS {image.version} is not offered to this group: HPE InfoSight lists the "
            "versions the group can go to (check the array's support connection)"
        )
    if offered.get("blacklist_reason"):
        raise StorageError(
            f"NimbleOS {offered.get('version')} is blocked: {offered['blacklist_reason']}"
        )
    downloaded = offered.get("status") in DOWNLOADED
    if image.source_url or image.md5:
        await hooks.log("URL and MD5 not used: the array downloads and verifies the package.\n")
    report = await _health(driver, hooks, "before the update", fabrics)
    if not report.ready:
        raise StorageError("storage not ready for the update: " + _first(report))

    if options.dry_run:
        checks = ""
        if downloaded:
            await hooks.step("verify")
            checks = "; " + await _precheck(driver, group, hooks)
        source = "already downloaded" if downloaded else "would be downloaded from HPE"
        return Outcome(
            "succeeded",
            f"pre-checks passed: {before} → {offered.get('version')}; package {source}; "
            f"health checks: {report.summary()}{checks}",
            before,
            None,
            PLATFORM,
        )

    if not downloaded:
        await hooks.check_cancel()
        await hooks.step("copy")
        await _download(driver, group, offered["version"], hooks, times)
    await hooks.check_cancel()
    await hooks.step("verify")
    checks = await _precheck(driver, group, hooks)
    if not options.reload:
        return Outcome(
            "succeeded",
            f"NimbleOS {offered.get('version')} downloaded and {checks}; "
            "the update was not started",
            before,
            before,
            PLATFORM,
        )

    await hooks.check_cancel()
    await hooks.step("upgrade")
    await _action(driver, group, "software_update_start")
    await _follow(driver, image.version, hooks, times)

    await hooks.step("post-checks")
    group = await _group(driver)
    after = short_version(group.get("version_current"))
    behind = [
        f"{a.get('name')} ({a.get('version')})"
        for a in await driver.list("arrays")
        if not matches(a.get("version"), image.version)
    ]
    if behind:
        raise StorageError(f"after the update the group runs {after}; behind: {', '.join(behind)}")
    for attempt in range(times.post_check_attempts):
        # Hosts log back in to the restarted controller within a few minutes.
        report = await _health(driver, hooks, "after the update", fabrics)
        if report.ready or attempt == times.post_check_attempts - 1:
            break
        await hooks.log(f"Checking again in {times.poll_interval:.0f} s\n")
        await asyncio.sleep(times.poll_interval)
    if not report.ready:
        return Outcome(
            "failed",
            f"updated from {before} to {after}, but the health checks after the update "
            f"found problems: {_first(report)}",
            before,
            after,
            PLATFORM,
            True,
        )
    return Outcome("succeeded", f"updated from {before} to {after}", before, after, PLATFORM, True)
