from app.jobs.base import JobQueue
from app.jobs.postgres import PostgresJobQueue

_queue = PostgresJobQueue()


def get_job_queue() -> JobQueue:
    return _queue
