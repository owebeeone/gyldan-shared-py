"""Optional native Shared session and logging bridge.

The model bridge exposes a script/CLI subset, not the complete Core Py provider.
"""

import importlib
import os

from gyldan_core import LoggingControl

from . import _logging


class _NativeLoggingControl(LoggingControl):
    def __init__(self, extension, capsule):
        self._extension = extension
        self._capsule = capsule

    def enable_logging(self, level):
        return self._enable(_logging._level(level), None)

    def _enable(self, level, directory):
        with _logging._lock:
            if _logging._stopping:
                raise RuntimeError("native logging is shutting down")
            result = self._extension.enable(self._capsule, level, directory)
            _logging._remember(self)
            return result

    def enable_logging_in(self, directory, level):
        path = os.fspath(directory)
        if not isinstance(path, str):
            raise TypeError("logging directory must be a text path")
        if not path or "\0" in path:
            raise ValueError("logging directory must be nonempty and contain no NUL")
        return self._enable(_logging._level(level), path)

    def set_log_level(self, level, category=None):
        if category is not None and category not in _logging._CATEGORIES:
            raise ValueError(f"unknown native logging category: {category!r}")
        self._extension.set_level(self._capsule, _logging._level(level), category)

    def disable_logging(self):
        with _logging._lock:
            self._extension.disable(self._capsule)
            _logging._active.pop(id(self), None)

    def shutdown(self):
        self._extension.shutdown(self._capsule)

    def statistics(self):
        return self._extension.statistics(self._capsule)


class NativeDatabaseSession:
    """Own an actual Shared session; close stops logging before native teardown."""

    def __init__(self, extension, capsule):
        self._extension = extension
        self._capsule = capsule
        self._logging = _NativeLoggingControl(extension, extension.control(capsule))

    def database_id(self):
        return self._extension.database_id(self._capsule)

    def get_handle(self, name="main"):
        from .model import NativeHandle
        return NativeHandle(self, self._extension.get_handle(self._capsule, name))

    def logging_control(self):
        return self._logging

    def is_closed(self):
        return self._extension.is_closed(self._capsule)

    def close(self):
        _logging._closed(self._logging)
        self._extension.close(self._capsule)

    def __enter__(self):
        if self.is_closed():
            raise RuntimeError("native database is closed")
        return self

    def __exit__(self, *_):
        self.close()

    def __del__(self):
        if hasattr(self, "_capsule"):
            # Capsule destruction is the final native fallback. The normal
            # Python close/atexit paths expose errors rather than hiding them.
            try:
                self.close()
            except Exception:
                pass


def open_database(path, *, database_id=None, name=None, root_journal=None,
                  read_only=False, log_level=None, log_directory=None):
    """Open real Shared storage; environment logging is applied before recovery.

    GYLDAN_ENABLE_LOGS accepts a severity, a true value (warning), or a false
    value (disabled). An explicit log_level overrides the environment.
    """
    if sum(x is not None for x in (database_id, name, root_journal)) > 1:
        raise ValueError("specify only one database selector")
    level = _logging._environment_level() if log_level is None else _logging._level(log_level)
    if level == "off":
        level = None
    directory = None if log_directory is None else os.fspath(log_directory)
    if directory is not None and (not isinstance(directory, str) or not directory or "\0" in directory):
        raise ValueError("logging directory must be a nonempty text path without NUL")
    try:
        extension = importlib.import_module("gyldan_shared._native")
    except ImportError as error:
        raise ImportError("native Shared requires the gyldan-shared-py native extension") from error
    path = os.fspath(path)
    if not isinstance(path, str) or not path or "\0" in path:
        raise ValueError("database path must be a nonempty text path without NUL")
    if type(read_only) is not bool:
        raise TypeError("read_only must be bool")
    capsule = extension.open_database(path, database_id, name, root_journal,
                                      bool(read_only), level, directory)
    try:
        database = NativeDatabaseSession(extension, capsule)
        if level is not None:
            _logging._remember(database.logging_control())
        return database
    except BaseException:
        extension.close(capsule)
        raise


def create_database(path, name, *, log_level=None, log_directory=None, segment_size=None):
    """Create through Shared; preserve native durability/capability refusals."""
    from gyldan_core import validate_database_name
    validate_database_name(name)
    path = os.fspath(path)
    if not isinstance(path, str) or not path or "\0" in path:
        raise ValueError("database path must be a nonempty text path without NUL")
    level = _logging._environment_level() if log_level is None else _logging._level(log_level)
    if level == "off":
        level = None
    directory = None if log_directory is None else os.fspath(log_directory)
    if directory is not None and (not isinstance(directory, str) or not directory or "\0" in directory):
        raise ValueError("logging directory must be a nonempty text path without NUL")
    if segment_size is not None and (type(segment_size) is not int or not 0 < segment_size < (1 << 64)):
        raise ValueError("segment_size must be a positive byte count")
    extension = importlib.import_module("gyldan_shared._native")
    capsule = extension.create_database(path, name, level, directory, segment_size or 0)
    try:
        database = NativeDatabaseSession(extension, capsule)
        if level is not None:
            _logging._remember(database.logging_control())
        return database
    except BaseException:
        extension.close(capsule)
        raise


class Catalog:
    """Folder-bound native file catalog. No memory-provider fallback.

    Sessions expose ownership, logging and a native model scripting subset.
    The full Core Py/ObjectHandle provider remains a separate surface.
    """
    def __init__(self, path):
        self.path = os.fspath(path)
        if not isinstance(self.path, str) or not self.path or "\0" in self.path:
            raise ValueError("catalog path must be a nonempty text path without NUL")

    def databases(self):
        from gyldan_core import DatabaseInfo, DatabaseProblem
        extension = importlib.import_module("gyldan_shared._native")
        return [DatabaseInfo(item["name"], item["root_journal"], item["database_id"],
                             tuple(DatabaseProblem(p["reason"], tuple(p["files"]), tuple(p["names"]))
                                   for p in item["problems"]))
                for item in extension.databases(self.path)]

    def create(self, name, **options):
        return create_database(self.path, name, **options)

    def open(self, database_id=None, **options):
        return open_database(self.path, database_id=database_id, **options)


__all__ = ["Catalog", "NativeDatabaseSession", "create_database", "open_database"]
