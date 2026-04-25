"""Per-user rotating loggers."""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from typing import Dict

from .config import settings

_LOGGERS: Dict[str, logging.Logger] = {}
_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"


def _build(name: str, filename: str) -> logging.Logger:
    lg = logging.getLogger(name)
    lg.setLevel(logging.INFO)
    lg.propagate = False

    fh = RotatingFileHandler(
        settings.logs_dir / filename,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    fh.setFormatter(logging.Formatter(_FORMAT))
    lg.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter(_FORMAT))
    lg.addHandler(sh)
    return lg


def get_user_logger(user_id: str) -> logging.Logger:
    key = f"user.{user_id}"
    if key not in _LOGGERS:
        _LOGGERS[key] = _build(key, f"{user_id}.log")
    return _LOGGERS[key]


def get_system_logger(component: str) -> logging.Logger:
    key = f"sys.{component}"
    if key not in _LOGGERS:
        _LOGGERS[key] = _build(key, f"system_{component}.log")
    return _LOGGERS[key]
