"""Python configuration of native logging; never a Python delivery thread."""

import atexit
import os
import threading
from pathlib import Path

from gyldan_core import NotAllowed

_LEVELS = frozenset({"trace", "debug", "info", "warning", "error", "critical", "off"})
_CATEGORIES = frozenset({"files", "mapped", "journal", "shared"})
_lock = threading.RLock()
_active = {}
_registered = False
_stopping = False


def _level(value):
    if not isinstance(value, str):
        raise TypeError("log level must be a string")
    result = value.strip().lower()
    if result not in _LEVELS:
        raise ValueError(f"unknown log level: {value!r}")
    return result


def _environment_level(environ=None):
    value = (os.environ if environ is None else environ).get("GYLDAN_ENABLE_LOGS", "")
    value = value.strip().lower()
    if value in {"", "0", "false", "no", "off"}:
        return None
    if value in {"1", "true", "yes", "on"}:
        return "warning"
    return _level(value)


def _control(database):
    getter = getattr(database, "logging_control", None)
    control = getter() if getter is not None else None
    if control is None:
        raise NotAllowed("logging_not_supported")
    return control


def _remember(control):
    global _registered
    with _lock:
        if _stopping:
            control.shutdown()
            raise RuntimeError("native logging is shutting down")
        if not _registered:
            atexit.register(_shutdown_logging)
            _registered = True
        _active[id(control)] = control


def enable_logging(database, level="warning"):
    """Enable the database's native default directory and return its file path."""
    control = _control(database)
    with _lock:
        if _stopping:
            raise RuntimeError("native logging is shutting down")
        path = control.enable_logging(_level(level))
        _remember(control)
    return Path(path)


def enable_logging_in(database, directory, level="warning"):
    """Create/select a log directory, retaining the root-journal-based filename."""
    path = os.fspath(directory)
    if not isinstance(path, str):
        raise TypeError("logging directory must be a text path")
    if not path or "\0" in path:
        raise ValueError("logging directory must be nonempty and contain no NUL")
    control = _control(database)
    with _lock:
        if _stopping:
            raise RuntimeError("native logging is shutting down")
        result = control.enable_logging_in(path, _level(level))
        _remember(control)
    return Path(result)


def set_log_level(database, level, *, category=None):
    if category is not None and category not in _CATEGORIES:
        raise ValueError(f"unknown native logging category: {category!r}")
    _control(database).set_log_level(_level(level), category)


def disable_logging(database):
    """Drain/join the native worker; a subsequent enable may start another."""
    control = _control(database)
    with _lock:
        control.disable_logging()
        _active.pop(id(control), None)


def _closed(control):
    with _lock:
        control.shutdown()
        _active.pop(id(control), None)


def _shutdown_logging():
    global _stopping
    with _lock:
        if _stopping:
            return
        _stopping = True
        controls = tuple(_active.values())
        _active.clear()
    failures = []
    for control in controls:
        try:
            control.shutdown()
        except Exception as error:
            failures.append(error)
    if failures:
        raise ExceptionGroup("native logging shutdown failed", failures)


__all__ = ["enable_logging", "enable_logging_in", "set_log_level", "disable_logging"]
