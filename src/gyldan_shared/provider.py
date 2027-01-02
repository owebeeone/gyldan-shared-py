"""Native Shared Core Py storage sessions and logging controls."""

import importlib
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from threading import RLock
import time
from weakref import WeakValueDictionary

from gyldan_core import (
    DatabaseIdentity, LoggingControl, NotAllowed, StorageIf,
    TransactionOutcome, TransactionStatus,
)
from gyldan_core.migrations import in_migration_callback, reject_migration_reentry
from gyldan_core.values import _text, _uuid, _validate_tree_layout

from . import _logging


class HandleState(Enum):
    """What Main records about a handle ID."""

    ACTIVE = "active"
    #: Permanently refused, while an open reader or writer still holds files.
    WAITING = "waiting"
    DELETED = "deleted"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class HandleDeletion:
    """The outcome of one deletion request. The ID stays the same on retry."""

    operation_id: str
    state: HandleState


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


_identities = WeakValueDictionary()
_identity_lock = RLock()


@dataclass(frozen=True, slots=True)
class CreationWarning:
    code: str
    filesystem: str
    path: str
    message: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TreeLayout:
    """Physical tree sizes for a rebuilt handle."""

    bplus_node_size: int = 14
    radix_node_size: int = 32

    def __post_init__(self):
        _validate_tree_layout(self.bplus_node_size, self.radix_node_size)


class NativeDatabaseSession(StorageIf):
    """Own an actual Shared session; close stops logging before native teardown."""

    def __init__(self, extension, capsule):
        self._extension = extension
        self._capsule = capsule
        self._pid = os.getpid()
        self._handles = {}
        self._creation_warnings = tuple(CreationWarning(*warning)
                                        for warning in extension.creation_warnings(capsule))
        self._logging = _NativeLoggingControl(extension, extension.control(capsule))
        key = self._core("database_identity")
        with _identity_lock:
            identity = _identities.get(key)
            if identity is None:
                identity = DatabaseIdentity()
                _identities[key] = identity
            self._identity = identity

    def _check(self):
        if self._pid != os.getpid():
            raise NotAllowed("forked")
        if self._extension.is_closed(self._capsule):
            raise NotAllowed("storage_closed")

    def _core(self, operation, *arguments):
        self._check()
        return self._extension.core_call(
            self._capsule, None, operation, arguments, in_migration_callback(),
        )

    def database_id(self):
        self._check()
        return self._extension.database_id(self._capsule)

    @property
    def transaction_memory_bytes(self) -> int:
        """Effective in-memory threshold for streamed transaction scratch in this session."""
        self._check()
        return self._extension.transaction_memory_bytes(self._capsule)

    def read_index_statistics(self) -> dict:
        """The engine read index of this open database.

        ``built`` says whether the engine was built with the index, and
        ``enabled`` whether it is on. It is on by default. The other entries
        are counters since this database was opened: ``hits`` and ``fetches``
        for values served and read from storage, ``derived_hits`` and
        ``derived_computed`` for schema facts, ``absorbed_changes``,
        ``restarts``, ``value_drops``, ``history_fetches``, and one
        ``bypass_*`` counter for each reason a read went to storage directly.
        """
        self._check()
        return self._extension.read_index_statistics(self._capsule)

    def set_read_index(self, enabled: bool) -> None:
        """Switch this open database's read index on or off.

        The index is on by default and never changes what a read returns.
        Switching it off drops everything it holds; this is for measurement
        and diagnosis.
        """
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        self._check()
        self._extension.set_read_index(self._capsule, enabled)

    @property
    def creation_warnings(self) -> tuple[CreationWarning, ...]:
        """Diagnostics from this successful creation; empty on open."""
        return self._creation_warnings

    def database_identity(self):
        self._check()
        return self._identity

    def is_read_only(self):
        return self._core("is_read_only")

    def handle_relationships(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """List registered handle IDs with ordered parents, starting at Main.

        The first parent owns the child. No child versions or data are requested.
        This is a discovery result, not a snapshot or a guarantee of future access.
        """
        reject_migration_reentry()
        return tuple((identity, tuple(parents)) for identity, parents in self._core("handle_relationships"))

    def delete_handle(self, identity: str, *, wait: float = 0) -> HandleDeletion:
        """Permanently delete one handle and its files. This cannot be undone.

        The handle disappears for every session at once. Its files go when the
        last open reader or writer releases them. ``wait`` is how many seconds
        to stay for that. After it, the result is still ``WAITING`` and any
        writable session finishes the work. Repeat the call at any time.

        Main cannot be deleted. A handle with children is refused with the
        reason ``handle_has_children``, because deletion never cascades. Values
        already merged into other handles stay there.
        """
        reject_migration_reentry()
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not wait >= 0:
            raise ValueError("wait must be a nonnegative number of seconds")
        identity = _uuid(identity)
        deadline = time.monotonic() + wait
        while True:
            operation, state = self._core("delete_handle", identity)
            result = HandleDeletion(operation, HandleState(state))
            remaining = deadline - time.monotonic()
            if result.state is HandleState.DELETED or remaining <= 0:
                return result
            time.sleep(min(0.1, remaining))

    def handle_state(self, identity: str) -> HandleState:
        """Return a handle's state, including after its files are gone."""
        reject_migration_reentry()
        return HandleState(self._core("handle_state", _uuid(identity)))

    def pending_deletions(self) -> dict[str, str]:
        """Map each deleted handle whose files remain to its operation ID."""
        reject_migration_reentry()
        return dict(self._core("pending_deletions"))

    def unused_handles(self) -> tuple[str, ...]:
        """List handles that have no children and that no session has open.

        This needs a writable session. It is a housekeeping hint, not a
        reservation: another session can open a listed handle at any time.
        """
        reject_migration_reentry()
        return tuple(self._core("unused_handles"))

    def transaction_outcome(self, handle_uuid, transaction_uuid):
        result = self._core("transaction_outcome", _uuid(handle_uuid), _uuid(transaction_uuid))
        return TransactionOutcome(TransactionStatus(result[0]), result[1])

    def get_handle(self, name="main"):
        from .core_provider import CoreHandle
        self._check()
        _text(name, nonempty=True)
        capsule = self._extension.core_get_handle(self._capsule, name, in_migration_callback())
        if name not in self._handles:
            self._handles[name] = CoreHandle(self, capsule)
        return self._handles[name]

    def logging_control(self):
        return self._logging

    def is_closed(self):
        if self._pid != os.getpid():
            raise NotAllowed("forked")
        return self._extension.is_closed(self._capsule)

    def close(self):
        reject_migration_reentry()
        if self._pid != os.getpid():
            raise NotAllowed("forked")
        _logging._closed(self._logging)
        self._extension.close(self._capsule)
        self._handles.clear()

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


def _validate_decode_limit(count, name):
    if type(count) is not int:
        raise TypeError(f"{name} must be a positive integer")
    if not 0 < count <= 2**64 - 1:
        raise ValueError(f"{name} must be between 1 and 2**64 - 1")
    return count



def _validate_segment_size(size):
    if size is not None and (type(size) is not int or not 0 < size < (1 << 64)):
        raise ValueError("segment_size must be a positive byte count")


def _validate_transaction_memory(count):
    if count is None:
        return
    if type(count) is not int:
        raise TypeError("transaction_memory_bytes must be a nonnegative integer")
    if not 0 <= count < 1 << 64:
        raise ValueError("transaction_memory_bytes must be between 0 and 2**64 - 1")


def _validate_pending_limit(count, name):
    if type(count) is not int:
        raise TypeError(f"{name} must be a positive integer")
    if not 0 < count <= 2 * sys.maxsize + 1:
        raise ValueError(f"{name} must be a positive integer that fits the native size type")
    return count


def _validate_pending_limits(transactions, record_bytes):
    if transactions is not None:
        _validate_pending_limit(transactions, "max_pending_transactions")
    if record_bytes is not None:
        _validate_pending_limit(record_bytes, "max_pending_record_bytes")


def open_database(path, *, database_id=None, name=None, root_journal=None,
                  read_only=False, log_level=None, log_directory=None,
                  default_tree_layout=None, replay_tree_layouts=None, max_decode_items=None,
                  segment_size=None, max_pending_transactions=None, max_pending_record_bytes=None,
                  max_decode_record_bytes=None, max_decode_string_bytes=None,
                  transaction_memory_bytes=None):
    """Open real Shared storage; environment logging is applied before recovery.

    GYLDAN_ENABLE_LOGS accepts a severity, a true value (warning), or a false
    value (disabled). An explicit log_level overrides the environment.

    For a fresh journal rebuild, default_tree_layout supplies a TreeLayout
    for all handles. The optional replay_tree_layouts mapping overrides it for
    individual handle UUIDs. segment_size supplies the capacity in bytes for
    a rebuild from journals alone. Working copies retain their recorded sizes.

    max_decode_items, max_decode_record_bytes, and max_decode_string_bytes
    override the journal reader's per-document tree item and byte budgets during
    open and recovery. The encoding 5 decision array counts once. Its rows
    decode directly. Shared admits new writes under the default replay
    budgets, regardless of these read settings.

    max_pending_transactions and max_pending_record_bytes control journal
    assembly limits for this session's reads and writes. The defaults are
    1,000,000 pending transactions and 2 GiB of charged records.

    transaction_memory_bytes sets the streamed scratch spill threshold for
    this session, including each writable recovery plan's effect directory.
    None uses 64 MiB and zero forces spill. Encoding 5 journal
    assembly and decode limits remain independent.
    """
    if max_decode_items is not None:
        _validate_decode_limit(max_decode_items, "max_decode_items")
    if max_decode_record_bytes is not None:
        _validate_decode_limit(max_decode_record_bytes, "max_decode_record_bytes")
    if max_decode_string_bytes is not None:
        _validate_decode_limit(max_decode_string_bytes, "max_decode_string_bytes")
    _validate_segment_size(segment_size)
    _validate_transaction_memory(transaction_memory_bytes)
    _validate_pending_limits(max_pending_transactions, max_pending_record_bytes)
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
    if not read_only:
        reject_migration_reentry()
    if default_tree_layout is not None and type(default_tree_layout) is not TreeLayout:
        raise TypeError("default_tree_layout must be a TreeLayout instance")
    layouts = {}
    if replay_tree_layouts is not None:
        if not isinstance(replay_tree_layouts, Mapping):
            raise TypeError("replay_tree_layouts must map handle UUIDs to TreeLayout values")
        for handle, layout in replay_tree_layouts.items():
            if type(layout) is not TreeLayout:
                raise TypeError("replay_tree_layouts values must be TreeLayout instances")
            layouts[_uuid(handle)] = layout
    capsule = extension.open_database(path, database_id, name, root_journal,
                                      read_only, level, directory, in_migration_callback(),
                                      default_tree_layout, layouts, max_decode_items, segment_size,
                                      max_pending_transactions, max_pending_record_bytes,
                                      max_decode_record_bytes, max_decode_string_bytes,
                                      transaction_memory_bytes)
    try:
        database = NativeDatabaseSession(extension, capsule)
        if level is not None:
            _logging._remember(database.logging_control())
        return database
    except BaseException:
        extension.close(capsule)
        raise


def create_database(path, name, *, log_level=None, log_directory=None, segment_size=None,
                    bplus_node_size=14, radix_node_size=32,
                    directory_durability="required", max_pending_transactions=None,
                    max_pending_record_bytes=None, transaction_memory_bytes=None):
    """Create a database with session-specific journal and scratch limits.

    transaction_memory_bytes sets the streamed scratch spill threshold.
    None uses 64 MiB and zero forces spill. Reopening selects a new threshold.
    """
    from gyldan_core import validate_database_name

    reject_migration_reentry()
    validate_database_name(name)
    _validate_tree_layout(bplus_node_size, radix_node_size)
    path = os.fspath(path)
    if not isinstance(path, str) or not path or "\0" in path:
        raise ValueError("database path must be a nonempty text path without NUL")
    level = _logging._environment_level() if log_level is None else _logging._level(log_level)
    if level == "off":
        level = None
    directory = None if log_directory is None else os.fspath(log_directory)
    if directory is not None and (not isinstance(directory, str) or not directory or "\0" in directory):
        raise ValueError("logging directory must be a nonempty text path without NUL")
    _validate_segment_size(segment_size)
    _validate_transaction_memory(transaction_memory_bytes)
    _validate_pending_limits(max_pending_transactions, max_pending_record_bytes)
    if directory_durability not in ("required", "allow_best_effort"):
        raise ValueError("directory_durability must be 'required' or 'allow_best_effort'")
    extension = importlib.import_module("gyldan_shared._native")
    capsule = extension.create_database(path, name, level, directory, segment_size or 0,
                                        directory_durability == "allow_best_effort",
                                        bplus_node_size, radix_node_size,
                                        max_pending_transactions, max_pending_record_bytes,
                                        transaction_memory_bytes)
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

    Sessions implement Core Py StorageIf and retain the native model scripting
    conveniences for the CLI.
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

    def create(self, name, *, directory_durability="required", **options):
        return create_database(self.path, name, directory_durability=directory_durability, **options)

    def open(self, database_id=None, **options):
        return open_database(self.path, database_id=database_id, **options)

    def open_changes(self, database_id, *, handle="main", include_initial=False, interval=1.0,
                     notify=True, max_pending_transactions=None, max_pending_record_bytes=None):
        """A change handle that wakes when `handle`'s committed view advances.

        See gyldan_shared.changes. The interval is the periodic check, in
        seconds. With `notify`, directory activity and macOS post-commit
        signals wake the check early. The periodic check still runs.
        """
        from .changes import open_changes

        return open_changes(self.path, database_id, handle=handle,
                            include_initial=include_initial, interval=interval, notify=notify,
                            max_pending_transactions=max_pending_transactions,
                            max_pending_record_bytes=max_pending_record_bytes)


__all__ = ["Catalog", "CreationWarning", "NativeDatabaseSession", "TreeLayout",
           "create_database", "open_database"]
