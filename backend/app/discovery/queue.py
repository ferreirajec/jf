"""Hand discovery runs to the Celery worker. Kept separate so tests can replace it."""


def enqueue_discovery(run_id: int) -> None:
    from app.workers.tasks import discover_device

    discover_device.delay(run_id)
