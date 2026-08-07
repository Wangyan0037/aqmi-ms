import logging
from logging.config import dictConfig
from pathlib import Path
from sys import stdout
from typing import Optional

from aqmi_ms import constant

selected_log_level = logging.INFO


def _setup_logfile() -> "Path":
    """ensure the logger filepath is in place

    Returns: the logfile Path
    """
    logfile = Path(Path(constant.AQMI_MS_DIR) / "logs" / "aqmi_ms.log")
    logfile.parent.mkdir(parents=True, exist_ok=True)
    logfile.touch(exist_ok=True)
    return logfile


DEVELOPMENT_LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {"format": "%(asctime)s - %(name)s - %(levelname)s - %(message)s"},
        "no_datetime": {"format": "%(name)s - %(levelname)s - %(message)s"},
    },
    "handlers": {
        "console": {
            "level": selected_log_level,
            "class": "logging.StreamHandler",
            "stream": stdout,
            "formatter": "no_datetime",
        },
        "file": {
            "level": "DEBUG",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": _setup_logfile(),
            "maxBytes": 1024**2 * 10,
            "backupCount": 3,
            "formatter": "standard",
        },
    },
    "root": {
        "level": selected_log_level,
        "handlers": ["console", "file"],
    },
    "loggers": {
        "aqmi_ms": {
            "level": selected_log_level,
            "propagate": True,
        },
        "uvicorn": {
            "level": "CRITICAL",
            "handlers": ["console"],
            "propagate": True,
        },
    },
}

dictConfig(DEVELOPMENT_LOGGING)


def get_logger(name: Optional[str] = None) -> "logging.Logger":
    """returns the project logger, scoped to a child name if provided

    Args:
        name: will define a child logger
    """
    parent_logger = logging.getLogger("aqmi_ms")
    if name:
        return parent_logger.getChild(name)
    return parent_logger
