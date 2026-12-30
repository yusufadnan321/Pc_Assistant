"""Small rotating log: at most about 1 MB in total."""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def start_logging(log_file: Path) -> RotatingFileHandler:
    handler = RotatingFileHandler(
        log_file, maxBytes=256 * 1024, backupCount=3, encoding="utf-8",
        errors="backslashreplace")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    return handler
