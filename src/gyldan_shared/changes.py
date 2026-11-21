"""Catalog.open_changes: change handles over native Shared, timer first.

Stage one of dev-docs/CHANGE_NOTIFICATIONS_PROPOSAL.md (workspace root). One
read-only observation session and one `gyldan_core.changes.ChangeMonitor` serve
every change handle on the same catalog, database and handle in this process.
The monitor checks the live committed version periodically. Filesystem
wakeups from gyldan-fsmon are a later stage; they will call the monitor's
`wake()` and leave the periodic check as the guarantee.
"""

import os
import threading

from gyldan_core.changes import ChangeHandle, ChangeMonitor

__all__ = ["open_changes"]

_LOCK = threading.Lock()
_MONITORS = {}


def _monitor(path, database_id, handle, interval):
    from .provider import open_database

    key = (os.path.normcase(os.path.abspath(path)), database_id, handle)
    entry = _MONITORS.get(key)
    if entry is not None:
        return entry
    session = open_database(path, database_id=database_id, read_only=True)
    observed = session.get_handle(handle)

    def close():
        with _LOCK:
            current = _MONITORS.get(key)
            if current is None or current[0]._handles:
                return
            del _MONITORS[key]
        session.close()

    try:
        monitor = ChangeMonitor(observed.get_version, interval, on_close=close)
    except BaseException:
        session.close()
        raise
    entry = (monitor, observed)
    _MONITORS[key] = entry
    return entry


def open_changes(path, database_id, *, handle="main", include_initial=False, interval=1.0):
    """Open a change handle on `handle` of `database_id` in the catalog at `path`.

    `open_reader()` on the result opens a separate read-only session handle
    for queries; the caller closes its session when done.
    """
    from .provider import open_database

    path = os.fspath(path)
    with _LOCK:
        monitor, observed = _monitor(path, database_id, handle, interval)

        def open_reader():
            return open_database(path, database_id=database_id, read_only=True).get_handle(handle)

        return ChangeHandle(
            monitor, database_id, observed.get_id(),
            include_initial=include_initial, open_reader=open_reader,
        )
