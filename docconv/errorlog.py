r"""errorlog.py - keeps the details of unexpected errors in a small log file.

The installed DocConv.exe has no black window, so a programming error would
leave no trace. Its details (never the document's contents) go into

    C:\Users\<name>\AppData\Local\DocConv\error_log.txt

so the person can send that file when reporting a problem. The log keeps at
most about 400 KB (the file and one older copy).

When DocConv runs from Command Prompt (python run_app.py), errors are simply
shown there instead.
"""

import logging
import platform
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import APP_VERSION
from .updater import app_home

LOG_NAME = "error_log.txt"
_logger = logging.getLogger("docconv")
_to_file = False


def log_path() -> Path:
    return app_home() / LOG_NAME


def use_log_file() -> None:
    """Send errors, and anything printed, to the log file (no black window)."""
    global _to_file
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=200_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.WARNING, handlers=[handler])
    logging.raiseExceptions = False           # a problem with the log must never loop
    sys.stdout = _Printed(logging.INFO)       # not kept: only warnings and errors are
    sys.stderr = _Printed(logging.ERROR)
    _to_file = True


def log_error(context: str) -> Path | None:
    """Record the error being handled. Returns the log file, or None if not logging
    to a file (then the details appear in Command Prompt)."""
    _logger.error("%s (DocConv %s, Windows %s)", context, APP_VERSION,
                  platform.version(), exc_info=True)
    return log_path() if _to_file else None


class _Printed:
    """Takes the place of the black window: printed text goes to the log."""

    def __init__(self, level: int) -> None:
        self.level = level

    def write(self, text: str) -> int:
        if text.strip():
            _logger.log(self.level, text.rstrip())
        return len(text)

    def flush(self) -> None:
        pass
