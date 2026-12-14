"""ONTAP software update through the REST API, as a firmware-upgrade job.

Steps, with the names the job page shows:

    pre-checks   cluster version, update not already running, every node up, package present,
                 and the storage health checks of app.storage.readiness (HA, takeover /
                 giveback, aggregates, LIFs, SAN paths through both nodes, disks...)
    copy         POST /api/cluster/software/download (the cluster fetches the package)
    verify       PATCH /api/cluster/software?validate_only=true: ONTAP's own update checks
    upgrade      PATCH /api/cluster/software {version}: automated non-disruptive update,
                 node by node (takeover / giveback), followed until it completes
    post-checks  every node runs the new version, and the health checks again (giveback
                 done, LIFs home, host paths back)

A dry run stops after the pre-checks, and also runs the update checks when the package is
already on the cluster (they change nothing). Without "reload" the job stops after the
checks: the package is left on the cluster, ready. Errors in the checks stop the job;
warnings are logged and the update goes on (they usually ask for manual checks).
A cancellation during the update pauses it on the array; resume or cancel it in ONTAP.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import structlog
from sqlalchemy import select

from app.core.config import get_settings
from app.discovery.service import run_discovery
from app.jobs.upgrade import Cancelled, ImageSpec, Options, Outcome, same_version
from app.models import (
    Credential,
    Device,
    DeviceStatus,
    DiscoveryRun,
    Job,
    JobTarget,
    RunStatus,
    TargetStatus,
)
from app.san.service import fabrics_of_wwpns
from app.storage.base import Hooks, StorageError
from app.storage.ontap import OntapDriver, _get
from app.storage.readiness import Report, check_readiness
from app.storage.service import driver_for_device
from app.vault.credentials import unusable

logger = structlog.get_logger("dcm.storage")

PLATFORM = "netapp_ontap"
SOFTWARE_FIELDS = "version,state,pending_version,nodes,update_details,status_details"
RUNNING_STATES = (
    "in_progress",
    "pause_pending",
    "cancel_pending",
    "paused_by_user",
    "paused_on_error",
)
STOPPED_STATES = ("paused_on_error", "paused_by_user", "failed", "canceled", "cancelled")


@dataclass(frozen=True)
class UpdateTimes:
    copy_timeout: float = 3600
    poll_interval: float = 30
    update_timeout: float = 5 * 3600
    post_check_attempts: int = 5


async def _software(driver: OntapDriver) -> dict:
    return await driver.request("GET", "/api/cluster/software", params={"fields": SOFTWARE_FIELDS})


def _progress(software: dict) -> str:
    nodes = software.get("update_details") or []
    states = ", ".join(f"{_get(d, 'node.name')} {d.get('state')}" for d in nodes)
    return f"update {software.get('state')}" + (f": {states}" if states else "")


def _problems(software: dict) -> str:
    messages = []
    for detail in software.get("status_details") or []:
        issues = detail.get("issue") or []
        for issue in issues if isinstance(issues, list) else [issues]:
            if issue.get("message"):
                messages.append(issue["message"])
    return "; ".join(messages) or "no details from the array"


async def _validate(driver: OntapDriver, version: str, hooks: Hooks, times: UpdateTimes) -> str:
    """ONTAP's update checks. Raises on errors; returns a summary of the warnings."""
    await driver.wait(
        await driver.request(
            "PATCH",
            "/api/cluster/software",
            params={"validate_only": "true"},
            json={"version": version},
        ),
        "update checks",
        timeout=times.copy_timeout,
    )
    software = await driver.request(
        "GET", "/api/cluster/software", params={"fields": "validation_results"}
    )
    results = software.get("validation_results") or []
    errors, warnings = [], []
    for r in results:
        line = f"{r.get('update_check')}: {_get(r, 'issue.message') or ''}".strip()
        action = _get(r, "action.message")
        await hooks.log(f"  [{r.get('status')}] {line}" + (f" → {action}" if action else "") + "\n")
        if r.get("status") == "error":
            errors.append(line)
        elif r.get("status") == "warning":
            warnings.append(r.get("update_check") or line)
    if errors:
        raise StorageError("update checks failed: " + "; ".join(errors))
    return (
        f"update checks passed ({len(warnings)} warning(s): {', '.join(warnings)})"
        if warnings
        else "update checks passed"
    )


async def _health(
    driver: OntapDriver, hooks: Hooks, when: str, fabrics: dict[str, set[str]] | None = None
) -> Report:
    report = await check_readiness(driver, fabrics)
    await hooks.log(f"Storage health checks {when}: {report.summary()}\n{report.text()}")
    return report


def _first(report: Report) -> str:
    errors = report.errors
    more = f" (and {len(errors) - 2} more, see the log)" if len(errors) > 2 else ""
    return "; ".join(f"{c.area}: {c.detail}" for c in errors[:2]) + more


async def update_cluster(
    driver: OntapDriver,
    image: ImageSpec,
    options: Options,
    hooks: Hooks,
    times: UpdateTimes,
    fabrics: dict[str, set[str]] | None = None,
) -> Outcome:
    driver.hooks = hooks
    await hooks.step("pre-checks")
    software = await _software(driver)
    before = software.get("version")
    await hooks.log(f"Cluster runs ONTAP {before}; update state {software.get('state')}\n")
    if same_version(before, image.version):
        return Outcome("skipped", f"already running {before}", before, before, PLATFORM)
    if software.get("state") in RUNNING_STATES:
        raise StorageError(f"an ONTAP update is already {software.get('state')} on the cluster")
    nodes = await driver.records("/api/cluster/nodes", "name,state")
    down = [n.get("name") for n in nodes if n.get("state") not in (None, "up")]
    if down:
        raise StorageError(f"node(s) not up: {', '.join(down)}")
    packages = await driver.records("/api/cluster/software/packages", "version")
    present = any(same_version(p.get("version"), image.version) for p in packages)
    await hooks.log(
        f"{len(nodes)} node(s) up; packages on the cluster: "
        f"{', '.join(p.get('version') or '?' for p in packages) or 'none'}\n"
    )
    if image.md5:
        await hooks.log("MD5 not used: ONTAP verifies the package signature itself.\n")
    if not present and not image.source_url:
        raise StorageError(
            f"package {image.version} is not on the cluster and the image has no URL"
        )
    report = await _health(driver, hooks, "before the update", fabrics)
    if not report.ready:
        raise StorageError("storage not ready for the update: " + _first(report))

    if options.dry_run:
        source = (
            "already on the cluster" if present else f"would be downloaded from {image.source_url}"
        )
        checks = ""
        if present:
            await hooks.step("verify")
            checks = "; " + await _validate(driver, image.version, hooks, times)
        return Outcome(
            "succeeded",
            f"pre-checks passed: {before} → {image.version}, {len(nodes)} node(s); "
            f"package {source}; health checks: {report.summary()}{checks}",
            before,
            None,
            PLATFORM,
        )

    if not present:
        await hooks.check_cancel()
        await hooks.step("copy")
        await driver.wait(
            await driver.request(
                "POST", "/api/cluster/software/download", json={"url": image.source_url}
            ),
            "download the package",
            timeout=times.copy_timeout,
        )
    await hooks.check_cancel()
    await hooks.step("verify")
    checks = await _validate(driver, image.version, hooks, times)
    if not options.reload:
        return Outcome(
            "succeeded",
            f"package {image.version} on the cluster and {checks}; the update was not started",
            before,
            before,
            PLATFORM,
        )

    await hooks.check_cancel()
    await hooks.step("upgrade")
    await driver.wait(
        await driver.request(
            "PATCH",
            "/api/cluster/software",
            json={"version": image.version, "skip_warnings": True},
        ),
        "start the update",
    )
    deadline = time.monotonic() + times.update_timeout
    last = ""
    while True:
        software = await _software(driver)
        line = _progress(software)
        if line != last:
            await hooks.log(f"[{time.strftime('%H:%M:%S')}] {line}\n")
            last = line
        else:
            await hooks.step("upgrade")  # keeps the job's heartbeat
        state = software.get("state")
        if state == "completed":
            break
        if state in STOPPED_STATES:
            raise StorageError(f"the update is {state}: {_problems(software)}")
        try:
            await hooks.check_cancel()
        except Cancelled:
            await driver.request("PATCH", "/api/cluster/software", params={"action": "pause"})
            raise Cancelled(
                "cancelled: the update is paused on the array; resume or cancel it in ONTAP"
            ) from None
        if time.monotonic() > deadline:
            raise StorageError(
                f"the update did not finish within {times.update_timeout / 3600:.1f} h; "
                "it may still be running on the array"
            )
        await asyncio.sleep(times.poll_interval)

    await hooks.step("post-checks")
    software = await _software(driver)
    after = software.get("version")
    behind = [
        f"{n.get('name')} ({n.get('version')})"
        for n in software.get("nodes") or []
        if not same_version(n.get("version"), image.version)
    ]
    if behind or not same_version(after, image.version):
        raise StorageError(
            f"after the update the cluster runs {after}; behind: {', '.join(behind) or '-'}"
        )
    for attempt in range(times.post_check_attempts):
        # After the last giveback, LIFs revert and hosts log back in within a few minutes.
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


# --- the job runner ----------------------------------------------------------------------


def _updater(platform: str | None):
    if platform == "hpe_nimble":
        from app.storage.hpe_upgrade import update_nimble

        return update_nimble
    return update_cluster


async def run_ontap_upgrade_target(factory, job_id: int, target_id: int) -> str:
    """The update job of an array updated through its API: ONTAP or NimbleOS."""
    from app.jobs.service import LOG_LIMIT, _image, _options, utcnow

    settings = get_settings()
    async with factory() as db:
        job = await db.get(Job, job_id)
        target = await db.get(JobTarget, target_id)
        assert job is not None and target is not None
        device = await db.get(Device, target.device_id) if target.device_id else None
        credential = (
            await db.get(Credential, device.api_credential_id)
            if device and device.api_credential_id
            else None
        )
        target.status = TargetStatus.RUNNING
        target.started_at = utcnow()
        problem = await unusable(device, credential, "API")
        if problem:
            target.status = TargetStatus.FAILED
            target.finished_at = utcnow()
            target.message = problem
            await db.commit()
            return target.status
        previous_status = device.status
        if not job.dry_run and job.params.get("reload", True):
            device.status = DeviceStatus.MAINTENANCE
        await db.commit()

        async def step(name: str) -> None:
            target.step = name
            job.heartbeat_at = utcnow()
            await db.commit()

        async def log(text: str) -> None:
            target.log = (target.log + text)[-LOG_LIMIT:]
            job.heartbeat_at = utcnow()
            await db.commit()

        async def check_cancel() -> None:
            if await db.scalar(select(Job.cancel_requested).where(Job.id == job_id)):
                raise Cancelled(f"cancelled before the {target.step} step")

        times = UpdateTimes(
            copy_timeout=settings.upgrade_copy_timeout_seconds,
            poll_interval=settings.upgrade_poll_interval_seconds,
            update_timeout=settings.ontap_update_timeout_seconds,
        )
        logger.info(
            "array update started",
            device=target.hostname,
            platform=device.api_platform,
            dry_run=job.dry_run,
        )
        updated = False
        try:
            async with driver_for_device(device, credential, timeout=60) as driver:
                outcome = await _updater(device.api_platform)(
                    driver,
                    _image(job),
                    _options(job),
                    Hooks(step=step, log=log, check_cancel=check_cancel),
                    times,
                    await fabrics_of_wwpns(db),
                )
        except StorageError as exc:
            target.status = TargetStatus.FAILED
            target.message = str(exc)
            updated = target.step in ("upgrade", "post-checks")
        except Cancelled as exc:
            target.status = TargetStatus.CANCELLED
            target.message = str(exc)
            updated = target.step == "upgrade"
        except Exception as exc:  # noqa: BLE001 - recorded on the target
            logger.exception("array update crashed", device=target.hostname)
            target.status = TargetStatus.FAILED
            target.message = f"internal error: {type(exc).__name__}: {exc}"
            updated = target.step in ("upgrade", "post-checks")
        else:
            target.status = outcome.status
            target.message = outcome.message
            target.version_before = outcome.version_before
            target.version_after = outcome.version_after
            updated = outcome.reloaded
        device.status = previous_status
        target.finished_at = utcnow()
        await db.commit()
        logger.info(
            "array update finished",
            device=target.hostname,
            status=target.status,
            message=target.message,
        )

        if updated:
            # Records the new version (and the firmware history) even after a partial update.
            run = DiscoveryRun(device_id=device.id, trigger="job", status=RunStatus.PENDING)
            db.add(run)
            await db.commit()
            run = await run_discovery(db, run.id)
            target.log = (
                target.log
                + f"Discovery after the update: {run.status}"
                + (f" ({run.error})" if run.error else "")
                + "\n"
            )[-LOG_LIMIT:]
            await db.commit()
        return target.status
