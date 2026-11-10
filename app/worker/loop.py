import logging
import signal
import time
from collections.abc import Callable

from app.config import settings

log = logging.getLogger("worker")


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
        try:
            did_work = step()
        except Exception:
            log.exception("%s loop error", name)
            did_work = False
        if not did_work:
            time.sleep(settings.worker_poll_seconds)
    log.info("%s stopped", name)
