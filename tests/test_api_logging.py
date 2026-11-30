"""api log setup: INFO lines from application loggers reach the container log, once, in the workers'
format, and the upload line carries the object key, size and store time only."""

import copy
import contextlib
import logging
import logging.config
import re

from fastapi.testclient import TestClient

from app import main as main_module
from app.logging_config import LOG_FORMAT, configure_logging
from app.main import app
from tests.conftest import make_pdf

PUT_LINE = re.compile(r"storage put backend=(?P<backend>\w+) key=(?P<key>\S+) size=(?P<size>\d+) ms=(?P<ms>\d+)")


def test_upload_logs_one_line_with_key_size_and_store_time_only(client, caplog, tmp_upload_dir):
    claim_id = client.post("/claims").json()["id"]
    pdf = make_pdf()
    with caplog.at_level(logging.INFO):  # the root level the api sets for itself
        r = client.post(f"/claims/{claim_id}/documents",
                        files={"file": ("홍길동_납입증명서.pdf", pdf, "application/pdf")})
    assert r.status_code == 202
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "storage"]
    assert len(lines) == 1  # one line per stored file, not one per layer
    m = PUT_LINE.fullmatch(lines[0])
    assert m is not None, lines[0]
    assert (m["backend"], int(m["size"])) == ("local", len(pdf))
    assert re.fullmatch(rf"{claim_id}/[0-9a-f]{{32}}", m["key"])  # the relative storage key
    assert int(m["ms"]) >= 0
    assert "홍길동" not in caplog.text and "납입증명서" not in caplog.text and ".pdf" not in caplog.text


@contextlib.contextmanager
def fresh_process_loggers():
    """The root logger as in a fresh api process: no handlers, WARNING. It has to be done inside the
    test body: pytest puts its own handlers on the root logger again at the start of each test phase,
    and basicConfig does nothing while the root logger has a handler. The uvicorn loggers are restored
    too, since the uvicorn test reconfigures them."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {n: (logging.getLogger(n).handlers[:], logging.getLogger(n).level, logging.getLogger(n).propagate)
             for n in names}
    root = logging.getLogger()
    root.handlers[:] = []
    root.setLevel(logging.WARNING)
    try:
        yield root
    finally:
        for n, (handlers, level, propagate) in saved.items():
            lg = logging.getLogger(n)
            lg.handlers[:], lg.propagate = handlers, propagate
            lg.setLevel(level)


def test_configure_logging_sets_level_and_workers_format_once():
    with fresh_process_loggers() as root:
        configure_logging()
        configure_logging()  # called again (e.g. api restart in tests): no second handler
        assert root.level == logging.INFO
        assert len(root.handlers) == 1
        assert root.handlers[0].formatter._fmt == LOG_FORMAT == "%(asctime)s %(levelname)s %(name)s %(message)s"


def test_info_line_of_an_application_logger_reaches_stderr_once(capsys):
    with fresh_process_loggers():
        configure_logging()
        logging.getLogger("storage").info("storage put backend=local key=1/abc size=3 ms=1")
    assert capsys.readouterr().err.count("INFO storage storage put backend=local key=1/abc size=3 ms=1") == 1


def test_uvicorn_lines_are_not_printed_twice(capsys):
    from uvicorn.config import LOGGING_CONFIG

    with fresh_process_loggers():
        logging.config.dictConfig(copy.deepcopy(LOGGING_CONFIG))  # what uvicorn does before loading the app
        configure_logging()  # what the app does at start
        # Same arguments uvicorn gives its access logger: client, method, path, http version, status.
        logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", "GET", "/health", "1.1", 200)
        logging.getLogger("uvicorn.error").info("ERROR-LINE")
    out = capsys.readouterr()
    text = out.out + out.err
    assert text.count("GET /health HTTP/1.1") == 1 and text.count("ERROR-LINE") == 1


def test_api_start_sets_up_logging(monkeypatch):
    calls = []
    monkeypatch.setattr(main_module, "configure_logging", lambda: calls.append(1))
    with TestClient(app):
        pass
    assert calls == [1]
