"""One JSON line per processed job, for metrics (queue wait, processing time, attempts).

Kept apart from the human-readable worker log so each line parses as JSON as-is. Never put file
names, field values, error messages or other personal data here: ids, codes and timings only.
"""

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

_log = logging.getLogger("job-metrics")


def _setup() -> None:
    if _log.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))
    _log.addHandler(handler)
    _log.setLevel(logging.INFO)
    _log.propagate = False


def emit(event: dict[str, Any], *, warning: bool = False) -> None:
    _setup()
    level = logging.WARNING if warning else logging.INFO
    line = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": logging.getLevelName(level), **event}
    _log.log(level, json.dumps(line, ensure_ascii=False, separators=(",", ":")))
