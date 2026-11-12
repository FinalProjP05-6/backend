import logging
import signal
import time
from collections.abc import Callable

from app.config import settings

log = logging.getLogger("worker")


class JobCrashed(Exception):
    """An unexpected error while processing a claimed job. Carries only the job id; the original
    exception is __cause__ and is never logged as text unless LOG_TRACEBACKS is set."""

    def __init__(self, job_id: int) -> None:
        super().__init__(f"job {job_id} crashed")
        self.job_id = job_id


def run_step(name: str, step: Callable[[], bool]) -> bool:
    """Run one step; on an unexpected error log only the exception type and job id.
    Exception messages are not logged: they can carry OCR text, file names or SQL values."""
    try:
        return step()
    except JobCrashed as e:
        log.error("%s job error job_id=%s type=%s", name, e.job_id, type(e.__cause__).__name__,
                  exc_info=settings.log_tracebacks)
    except Exception as e:
        log.error("%s loop error type=%s", name, type(e).__name__, exc_info=settings.log_tracebacks)
    return False


def run_forever(name: str, step: Callable[[], bool]) -> None:
    """Call step() until SIGTERM/SIGINT. step returns False when there was nothing to do."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stopping = False

    def _stop(signum, _frame) -> None:
        nonlocal stopping
        stopping = True
        log.info("signal %s received; finishing current job", signum)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("%s started", name)
    while not stopping:
        did_work = run_step(name, step)
        if not did_work:
            time.sleep(settings.worker_poll_seconds)
    log.info("%s stopped", name)
