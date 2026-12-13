from fastapi import APIRouter

from app.api.v1 import (
    alerts,
    audit,
    auth,
    compute,
    credentials,
    devices,
    firmware,
    health,
    jobs,
    plugins,
    san,
    storage,
    topology,
    vault,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(devices.router)
api_router.include_router(credentials.router)
api_router.include_router(plugins.router)
api_router.include_router(firmware.router)
api_router.include_router(topology.router)
api_router.include_router(storage.router)
api_router.include_router(san.router)
api_router.include_router(compute.router)
api_router.include_router(jobs.router)
api_router.include_router(alerts.router)
api_router.include_router(audit.router)
api_router.include_router(vault.router)
