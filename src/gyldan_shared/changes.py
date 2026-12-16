"""Catalog.open_changes: change handles over native Shared.

Stages one and three of dev-docs/CHANGE_NOTIFICATIONS_PROPOSAL.md (workspace
root). One read-only observation session and one
`gyldan_core.changes.ChangeMonitor` serve every change handle on the same
catalog, database and handle in this process. The monitor checks the live
committed version periodically; that check is the guarantee that every
publication is seen.

gyldan-fsmon only shortens the wait. One `_DirectoryWaker` per catalog
directory watches its `.gyldan` folder and calls `wake()` on every monitor for
that directory when something there changes. Activity is a hint: each monitor
reconciles by reading its live version, so activity from another database in
the same directory costs one read and delivers nothing. On macOS, publication
also signals the specific handle directly while its journal remains open.
"""

import logging
import os
import sys
import threading
import time

from gyldan_core.changes import ChangeHandle, ChangeMonitor

__all__ = ["open_changes"]

_LOCK = threading.Lock()
_MONITORS = {}
_WAKERS = {}
_LOG = logging.getLogger("gyldan_shared.changes")
_REPORTED = set()

# How often the waker confirms that the watched path still names the armed
# directory. Windows keeps watching a directory after it is renamed, so a
# replaced `.gyldan` is found by this check rather than by an event.
IDENTITY_PERIOD = 1.0

# Seconds after the latest activity at which the monitors are woken again.
# Activity arrives with the journal append, before the commit is published to
# readers, and publication itself raises no file event (stores into a shared
# mapping are not reported). Measured on Windows: two events within 1 ms of
# each other, both before the new version was visible, and none afterwards.
# The first follow-up normally finds the publication; the rest cover a slow
# writer, and the periodic check covers a writer that stops in between.
FOLLOW_UP = (0.01, 0.05, 0.25, 1.0)


def _report_once(reason, folder, error=None):
    if reason in _REPORTED:
        return
    _REPORTED.add(reason)
    _LOG.warning(
        "directory notifications unavailable for %s, retaining periodic checks (%s)%s",
        folder, reason, f": {error}" if error is not None else "",
    )


class _CommitEvent:
    """One Darwin subscription for one monitor, including its local wakeups."""

    def __init__(self, handle_uuid):
        from . import _native

        self._native = _native
        self._capsule = _native.commit_event(handle_uuid)

    def wait(self, timeout):
        self._native.commit_event_wait(self._capsule, timeout)

    def set(self):
        self._native.commit_event_set(self._capsule, True)

    def clear(self):
        self._native.commit_event_set(self._capsule, False)


def _commit_event(handle_uuid):
    try:
        return _CommitEvent(handle_uuid)
    except (OSError, RuntimeError) as error:
        if "commit_event" not in _REPORTED:
            _REPORTED.add("commit_event")
            _LOG.warning("commit signals unavailable, retaining periodic checks (%s)", error)
        return threading.Event()


class _NativeWatch:
    """A gyldan-fsmon DirectoryWatch through the native module."""

    def __init__(self, folder):
        from . import _native

        self._native = _native
        self._capsule = _native.watch_open(folder)

    def wait(self, timeout):
        return self._native.watch_wait(self._capsule, timeout)

    def check(self):
        return self._native.watch_check(self._capsule)

    def stop(self):
        self._native.watch_stop(self._capsule)

    def close(self):
        self._native.watch_close(self._capsule)


class _DirectoryWaker:
    """Wakes every change monitor on one catalog directory from fsmon.

    The first watch is armed in the constructor, before any monitor captures
    its baseline, so a commit made after the baseline is reported. Activity
    and `rescan` wake every monitor at once and again on the FOLLOW_UP
    backoff, since the event comes before the publication it announces. On `watch_lost`, or when the path no
    longer names the armed directory, every monitor reconciles and the waker
    rearms; until a watch can be armed again, monitors run on their periodic
    check.
    """

    def __init__(self, folder, open_watch=_NativeWatch, identity_period=None):
        self.folder = folder
        self._open_watch = open_watch
        self._period = IDENTITY_PERIOD if identity_period is None else identity_period
        self._lock = threading.Lock()
        self._monitors = set()
        self._stopping = threading.Event()
        self._watch = None
        self.rearms = 0
        self._watch = self._arm()
        try:
            self._thread = threading.Thread(
                target=self._run, name="gyldan-change-waker", daemon=True
            )
            self._thread.start()
        except BaseException:
            self._stopping.set()
            self._drop()
            raise

    @property
    def armed(self):
        with self._lock:
            return self._watch is not None

    def add(self, monitor):
        with self._lock:
            self._monitors.add(monitor)

    def remove(self, monitor):
        """Forget `monitor`; return True when no monitor is left."""
        with self._lock:
            self._monitors.discard(monitor)
            return not self._monitors

    def stop(self):
        """Stop the thread, join it, then release the watch."""
        self._stopping.set()
        with self._lock:
            watch = self._watch
        if watch is not None:
            watch.stop()
        if self._thread is not threading.current_thread():
            self._thread.join()

    def _arm(self):
        try:
            watch = self._open_watch(self.folder)
        except (OSError, RuntimeError) as error:
            _report_once(type(error).__name__, self.folder, error)
            return None
        return watch

    def _wake_all(self):
        with self._lock:
            monitors = tuple(self._monitors)
        for monitor in monitors:
            monitor.wake()

    def _install(self, watch):
        """Make `watch` current unless stopping; return whether it was."""
        with self._lock:
            if self._stopping.is_set():
                current = None
            else:
                self._watch = current = watch
        if current is None and watch is not None:
            watch.close()
        return current is not None

    def _drop(self):
        with self._lock:
            watch, self._watch = self._watch, None
        if watch is not None:
            watch.close()

    def _run(self):
        followups = []
        next_identity = time.monotonic() + self._period
        try:
            while not self._stopping.is_set():
                with self._lock:
                    watch = self._watch
                if watch is None:
                    followups = []
                    if self._stopping.wait(self._period):
                        break
                    if not self._install(self._arm()):
                        continue
                    self.rearms += 1
                    next_identity = time.monotonic() + self._period
                    self._wake_all()
                    continue
                try:
                    deadline = min([next_identity, *followups[:1]])
                    result = watch.wait(max(0.0, deadline - time.monotonic()))
                    if result == "timeout":
                        now = time.monotonic()
                        if followups and followups[0] <= now:
                            followups = [due for due in followups if due > now]
                            self._wake_all()
                        if now >= next_identity:
                            next_identity = now + self._period
                            if watch.check() != "same":
                                result = "watch_lost"
                except (OSError, RuntimeError) as error:
                    _report_once(type(error).__name__, self.folder, error)
                    result = "watch_lost"
                if result == "timeout":
                    continue
                if result == "stopped":
                    break
                if result == "watch_lost":
                    self._drop()
                    followups = []
                else:
                    now = time.monotonic()
                    followups = [now + delay for delay in FOLLOW_UP]
                self._wake_all()
        except Exception as error:  # the periodic check carries on alone
            _report_once("waker_failed", self.folder, error)
        finally:
            self._drop()


def _forget_after_fork():
    global _LOCK
    # Threads do not survive fork. A child that opens change handles gets
    # fresh wakers; the inherited watches are left alone (see the native
    # bridge), since closing one would wait on a thread that is not there.
    _LOCK = threading.Lock()
    _WAKERS.clear()
    _MONITORS.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_after_fork)


def _waker(path):
    """The directory's waker, created and armed on first use (under _LOCK)."""
    folder = os.path.join(os.path.normcase(os.path.abspath(path)), ".gyldan")
    waker = _WAKERS.get(folder)
    if waker is None:
        waker = _WAKERS[folder] = _DirectoryWaker(folder)
    return waker


def _release_waker(waker, monitor):
    """Detach the monitor and return an unused waker for the caller to stop."""
    if waker is not None and waker.remove(monitor) and _WAKERS.get(waker.folder) is waker:
        return _WAKERS.pop(waker.folder)
    return None


def open_changes(path, database_id, *, handle="main", include_initial=False, interval=1.0,
                 notify=True, max_pending_transactions=None, max_pending_record_bytes=None):
    """Open a change handle on `handle` of `database_id` in the catalog at `path`.

    `interval` is the periodic check in seconds. With `notify` (the default),
    directory activity and, on macOS, post-commit signals wake the check
    early. With notify=False, only the periodic check runs.

    `open_reader()` on the result opens a separate read-only session handle
    for queries; the caller closes its session when done. The pending journal
    limits apply to both the monitor and the sessions opened by `open_reader()`.
    """
    from .provider import _validate_pending_limits, open_database

    path = os.fspath(path)
    _validate_pending_limits(max_pending_transactions, max_pending_record_bytes)

    def open_session():
        return open_database(path, database_id=database_id, read_only=True,
                             max_pending_transactions=max_pending_transactions,
                             max_pending_record_bytes=max_pending_record_bytes)

    def open_reader():
        return open_session().get_handle(handle)

    notify = bool(notify)
    limits = (max_pending_transactions, max_pending_record_bytes)
    key = (os.path.normcase(os.path.abspath(path)), database_id, handle, notify, limits)
    session = retired_waker = None
    try:
        with _LOCK:
            entry = _MONITORS.get(key)
            if entry is not None:
                monitor, handle_uuid = entry
                return ChangeHandle(monitor, database_id, handle_uuid,
                                    include_initial=include_initial, open_reader=open_reader)

            # Arm before any baseline is captured.
            waker = _waker(path) if notify else None
            monitor = None

            def close():
                with _LOCK:
                    entry = _MONITORS.get(key)
                    if entry is None or entry[0] is not monitor or monitor._has_handles():
                        return
                    del _MONITORS[key]
                    unused = _release_waker(waker, monitor)
                try:
                    if unused is not None:
                        unused.stop()
                finally:
                    session.close()

            try:
                session = open_session()
                observed = session.get_handle(handle)
                handle_uuid = observed.get_id()
                options = {}
                if notify and sys.platform == "darwin":
                    options["wakeup_factory"] = lambda: _commit_event(handle_uuid)
                monitor = ChangeMonitor(observed.get_version, interval, on_close=close, **options)
                if waker is not None:
                    waker.add(monitor)
                _MONITORS[key] = monitor, handle_uuid
                return ChangeHandle(monitor, database_id, handle_uuid,
                                    include_initial=include_initial, open_reader=open_reader)
            except BaseException:
                _MONITORS.pop(key, None)
                retired_waker = _release_waker(waker, monitor)
                raise
    except BaseException as error:
        try:
            try:
                if retired_waker is not None:
                    retired_waker.stop()
            finally:
                if session is not None:
                    session.close()
        except BaseException as cleanup_error:
            error.add_note(f"Closing failed change observation also failed: {cleanup_error}")
        raise
