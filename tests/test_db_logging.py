"""A failed statement must not put bound values (OCR text, file names, ...) into errors or logs."""

import logging
import traceback

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DataError

from app.db import engine

SECRET = "SECRET-OCR-HONG-GILDONG"  # ASCII: non-ASCII text shows up escaped in tracebacks


def test_failed_statement_error_has_no_parameter_values(caplog):
    with pytest.raises(DataError) as e, engine.connect() as conn:
        # "value too long": a server message that does not echo the value. Some server messages do
        # (e.g. invalid input syntax, JSON CONTEXT); hide_parameters cannot hide those (docs/real-ocr.md).
        conn.execute(text("CREATE TEMP TABLE leak_probe (v varchar(3))"))
        conn.execute(text("INSERT INTO leak_probe VALUES (:v)"), {"v": SECRET})
    trace = "".join(traceback.format_exception(e.value))
    assert SECRET not in trace
    assert "[SQL parameters hidden due to hide_parameters=True]" in trace

    # The worker loop logs escaped exceptions with log.exception (app/worker/loop.py).
    with caplog.at_level(logging.ERROR):
        logging.getLogger("worker").error("loop error", exc_info=e.value)
    assert SECRET not in caplog.text
