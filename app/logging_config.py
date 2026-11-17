"""One log setup for the api and the workers: same format, INFO level, written to stderr.

The workers call it in main(); the api calls it when it starts (app/main.py lifespan). Without it the
root logger only passes WARNING and above, so INFO lines such as `storage put ...` never reach the
container log.

No duplicate lines under uvicorn: uvicorn gives its own loggers (uvicorn, uvicorn.error,
uvicorn.access) their own handlers and stops them from propagating to the root logger, so only
application loggers (storage, upload, ...) use the root handler added here.
logging.basicConfig adds a handler only when the root logger has none, so calling this twice, or under
pytest (which already has handlers on the root logger), adds nothing.
"""

import logging

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
