from celery import Celery
from celery.signals import setup_logging

from app.core.config import get_settings
from app.core.logging import configure_logging

settings = get_settings()

celery_app = Celery("dcm", broker=settings.redis_url, include=["app.workers.tasks"])
celery_app.conf.update(
    task_acks_late=True,  # a run interrupted by a worker restart is retried
    worker_prefetch_multiplier=1,
    task_time_limit=300,
    broker_connection_retry_on_startup=True,
    timezone="UTC",
)

celery_app.conf.beat_schedule = {
    # Starts scheduled jobs, expires missed windows, recovers lost or interrupted jobs.
    "dispatch-jobs": {"task": "dcm.dispatch_jobs", "schedule": 60.0},
}
if settings.discovery_interval_minutes > 0:
    celery_app.conf.beat_schedule["rediscover-devices"] = {
        "task": "dcm.discover_stale_devices",
        "schedule": 60.0,  # checks every minute which devices are due
    }
if settings.audit_retention_days > 0:
    celery_app.conf.beat_schedule["purge-audit"] = {
        "task": "dcm.purge_audit",
        "schedule": 6 * 3600.0,
    }
if settings.storage_readiness_interval_hours > 0:
    # Queues the update-readiness checks of the arrays whose last check is too old.
    celery_app.conf.beat_schedule["storage-readiness"] = {
        "task": "dcm.queue_storage_readiness",
        "schedule": 3600.0,
    }
if settings.alert_evaluation_seconds > 0:
    # Raises and resolves alerts, and sends them to the notification channels.
    celery_app.conf.beat_schedule["evaluate-alerts"] = {
        "task": "dcm.evaluate_alerts",
        "schedule": float(settings.alert_evaluation_seconds),
    }


@setup_logging.connect
def _logging(**_: object) -> None:
    configure_logging()
