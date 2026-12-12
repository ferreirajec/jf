"""Hand jobs to the Celery worker. Kept separate so tests can replace it."""


def enqueue_job(job_id: int) -> None:
    from app.workers.tasks import run_job_task

    run_job_task.delay(job_id)
