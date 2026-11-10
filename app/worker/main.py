import logging
import signal
import time

from app.config import settings
from app.deps import get_job_queue
from app.worker.extract_mock import MockExtractor
from app.worker.runner import run_once

log = logging.getLogger("worker")
_stopping = False


def _stop(signum, _frame) -> None:
    global _stopping
    _stopping = True
    log.info("signal %s received; finishing current job", signum)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    queue, extractor = get_job_queue(), MockExtractor()
    log.info("worker started")
    while not _stopping:
        try:
            did_work = run_once(queue, extractor)
        except Exception:
            log.exception("worker loop error")
            did_work = False
        if not did_work:
            time.sleep(settings.worker_poll_seconds)
    log.info("worker stopped")


if __name__ == "__main__":
    main()
