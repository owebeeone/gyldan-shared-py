"""Change handles over native Shared: Catalog.open_changes, timer and fsmon."""

import asyncio
from contextlib import aclosing
import subprocess
import sys
import threading
import time

import gyldan_shared as shared
from gyldan_shared import changes as changes_module
from gyldan_shared import provider
from gyldan_core import NotThere
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V
from gyldan_core import graph
import pytest

INTERVAL = 0.05


def _commit(writer, value):
    writer.start_transaction()
    writer.set_store_property("change-probe", V(value, T.STRING))
    writer.commit()


def test_change_handles_share_one_monitor_and_see_commits(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)
    writer = catalog.open(database_id=identity).get_handle("root")
    with catalog.open_changes(identity, handle="root", interval=INTERVAL) as first, \
            catalog.open_changes(identity, handle="root", interval=INTERVAL,
                                 include_initial=True) as second:
        assert first._monitor is second._monitor
        assert second.read_sync(timeout=10).initial
        assert first.poll() is None
        _commit(writer, "a")
        assert first.read_sync(timeout=30).version == writer.get_version()

        async def read():
            return await second.read(timeout=30)

        assert asyncio.run(read()).version == writer.get_version()
        reader = first.open_reader()
        assert reader.get_version() == writer.get_version()
    with pytest.raises(NotThere):
        first.poll()


def test_a_closed_monitor_is_replaced_by_a_fresh_one(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)
    writer = catalog.open(database_id=identity).get_handle("root")
    with catalog.open_changes(identity, handle="root", interval=INTERVAL) as changes:
        monitor = changes._monitor
    _commit(writer, "b")
    with catalog.open_changes(identity, handle="root", interval=INTERVAL) as changes:
        assert changes._monitor is not monitor
        assert changes.poll() is None


# Set the periodic check far beyond each read's timeout so a read that
# returns was woken by a notification.

SLOW = 30.0

_WRITER = """
import sys
import gyldan_shared as shared
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V
root, identity, value, *record_ids = sys.argv[1:]
session = shared.Catalog(root).open(database_id=identity)
try:
    writer = session.get_handle("root")
    writer.start_transaction()
    if record_ids:
        writer.get_instance(record_ids[0]).set_property("title", V(value, T.STRING))
    else:
        writer.set_store_property("change-probe", V(value, T.STRING))
    writer.commit()
finally:
    session.close()
"""


def _commit_elsewhere(root, identity, value, *record_ids):
    subprocess.run([sys.executable, "-c", _WRITER, str(root), identity, value, *record_ids],
                   check=True, timeout=300)


def _ready(catalog, identity):
    """Create the root handle; a read-only session cannot open it first."""
    session = catalog.open(database_id=identity)
    try:
        session.get_handle("root")
    finally:
        session.close()
    return catalog


def _live_version(catalog, identity):
    session = catalog.open(database_id=identity, read_only=True)
    try:
        return session.get_handle("root").get_version()
    finally:
        session.close()


def test_a_commit_in_another_process_wakes_a_handle_before_the_periodic_check(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = _ready(shared.Catalog(root), identity)
    with catalog.open_changes(identity, handle="root", interval=SLOW) as changes:
        assert changes.poll() is None
        _commit_elsewhere(root, identity, "a")
        change = changes.read_sync(timeout=10)
        assert change is not None
        assert change.version == _live_version(catalog, identity)

        async def read():
            return await changes.read(timeout=10)

        _commit_elsewhere(root, identity, "b")
        assert asyncio.run(read()).version == _live_version(catalog, identity)


def test_without_notify_a_handle_waits_for_the_periodic_check(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = _ready(shared.Catalog(root), identity)
    with catalog.open_changes(identity, handle="root", interval=SLOW, notify=False) as changes:
        assert not changes_module._WAKERS
        _commit_elsewhere(root, identity, "a")
        assert changes.read_sync(timeout=2) is None


def test_a_commit_to_another_database_in_the_directory_delivers_nothing(native_catalog):
    root, identity, _, seed = native_catalog
    other, _ = seed("beta")
    catalog = _ready(_ready(shared.Catalog(root), identity), other)
    with catalog.open_changes(identity, handle="root", interval=SLOW) as changes, \
            catalog.open_changes(other, handle="root", interval=SLOW) as neighbour:
        assert changes._monitor is not neighbour._monitor
        assert len(changes_module._WAKERS) == 1
        _commit_elsewhere(root, other, "x")
        assert neighbour.read_sync(timeout=10) is not None
        assert changes.read_sync(timeout=2) is None


def test_the_last_close_joins_the_waker_and_a_reopen_arms_a_new_one(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = _ready(shared.Catalog(root), identity)
    with catalog.open_changes(identity, handle="root", interval=SLOW):
        (waker,) = changes_module._WAKERS.values()
        assert waker.armed
    assert not changes_module._WAKERS
    assert not waker._thread.is_alive()
    assert not waker.armed
    with catalog.open_changes(identity, handle="root", interval=SLOW) as changes:
        assert changes_module._WAKERS[waker.folder] is not waker
        _commit_elsewhere(root, identity, "c")
        assert changes.read_sync(timeout=10) is not None


def _seed_probe(catalog, identity):
    with catalog.open(database_id=identity) as database:
        writer = database.get_handle("root")
        writer.start_transaction()
        concept = writer.get_instance(writer.get_concept("concept").get_concept_builder("Probe").build())
        concept.define_property("title", T.STRING, False)
        record_id = concept.create_instance()
        writer.get_instance(record_id).set_property("title", V("initial", T.STRING))
        writer.commit()
        return record_id


_OPEN_WRITER = """
import sys
from gyldan_shared import Catalog
from gyldan_core import PropertyType as T, PropertyValue as V

root, identity, record_id = sys.argv[1:]
with Catalog(root).open(database_id=identity) as database:
    writer = database.get_handle("root")
    for command in sys.stdin:
        title = command.strip()
        writer.start_transaction()
        writer.get_instance(record_id).set_property("title", V(title, T.STRING))
        if title == "rollback":
            writer.rollback()
        else:
            writer.commit()
        print(title, flush=True)
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin publication notifications")
def test_live_selection_wakes_across_processes_with_journal_open(native_catalog, monkeypatch):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)
    record_id = _seed_probe(catalog, identity)
    selection = graph.Selection((graph.Rule("probe", graph.Scan("Probe")),))
    # Even unrelated directory activity and its delayed rechecks must not
    # make this test pass. Only the post-publication channel can wake us.
    monkeypatch.setattr(changes_module._DirectoryWaker, "_arm", lambda self: None)

    async def scenario():
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-c", _OPEN_WRITER, str(root), identity, record_id,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )

        async def send(title):
            message = (title + "\n").encode()
            child.stdin.write(message)
            await child.stdin.drain()
            assert await asyncio.wait_for(child.stdout.readline(), 10) == message

        def subscribe():
            return catalog.open_changes(identity, handle="root", interval=SLOW)

        try:
            with catalog.open(database_id=identity, read_only=True) as database:
                reader = database.get_handle("root")
                async with subscribe() as changes, subscribe() as second, aclosing(
                    graph.watch_selection(changes, reader, selection)
                ) as deliveries:
                    await asyncio.wait_for(anext(deliveries), 5)
                    await send("rollback")
                    assert await second.read(timeout=0.2) is None
                    for title in ("first", "second"):
                        await send(title)
                        event = await asyncio.wait_for(anext(deliveries), 5)
                        assert event.updated[record_id].values["title"].value == title
                        assert (await second.read(timeout=1)).version == event.to_version
                        assert child.returncode is None
                    monitor = changes._monitor
                assert monitor._wakeup is None
        finally:
            child.stdin.close()
            try:
                assert await asyncio.wait_for(child.wait(), 10) == 0
            except TimeoutError:
                child.kill()
                await child.wait()
                raise

    asyncio.run(scenario())


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin publication notifications")
def test_commit_subscription_failure_leaves_periodic_check(native_catalog, monkeypatch):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)

    def unavailable(_uuid):
        raise OSError("registration unavailable")

    monkeypatch.setattr(changes_module, "_CommitEvent", unavailable)
    monkeypatch.setattr(changes_module._DirectoryWaker, "_wake_all", lambda self: None)
    with catalog.open(database_id=identity) as database:
        writer = database.get_handle("root")
        with catalog.open_changes(identity, handle="root", interval=INTERVAL) as changes:
            _commit(writer, "fallback")
            assert changes.read_sync(timeout=5).version == writer.get_version()


@pytest.mark.parametrize("notify", [True, False], ids=["notifications", "timer"])
def test_selection_watch_delivers_query_changes_and_resumes(native_catalog, monkeypatch, notify):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)
    record_id = _seed_probe(catalog, identity)

    def reject_reference(*args, **kwargs):
        pytest.fail("Shared selection watch used the reference evaluator")

    monkeypatch.setattr(graph, "_evaluate", reject_reference)
    selection = graph.Selection((graph.Rule("probe", graph.Scan("Probe")),))
    interval = SLOW if notify else INTERVAL

    async def scenario():
        with catalog.open(database_id=identity, read_only=True) as database:
            reader = database.get_handle("root")
            async with catalog.open_changes(
                identity, handle="root", interval=interval, notify=notify
            ) as changes, aclosing(graph.watch_selection(changes, reader, selection)) as deliveries:
                initial = await asyncio.wait_for(anext(deliveries), 10)
                assert set(initial.added) == {record_id}
                await asyncio.to_thread(_commit_elsewhere, root, identity, "unrelated")
                pending = asyncio.create_task(anext(deliveries))
                try:
                    # Keep the read pending when an unrelated commit is published.
                    done, _ = await asyncio.wait({pending}, timeout=0.5)
                    assert not done
                    await asyncio.to_thread(_commit_elsewhere, root, identity, "changed", record_id)
                    changed = await asyncio.wait_for(pending, 10)
                finally:
                    if not pending.done():
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
                assert not changed.added and not changed.removed
                assert changed.updated[record_id].values["title"].value == "changed"
                assert changed.to_version == _live_version(catalog, identity)

        await asyncio.to_thread(_commit_elsewhere, root, identity, "after restart", record_id)
        with catalog.open(database_id=identity, read_only=True) as database:
            reader = database.get_handle("root")
            async with catalog.open_changes(
                identity, handle="root", interval=interval, notify=notify
            ) as changes, aclosing(
                graph.watch_selection(changes, reader, selection, since=changed.to_version)
            ) as deliveries:
                resumed = await asyncio.wait_for(anext(deliveries), 10)
                assert resumed.from_version == changed.to_version
                assert resumed.to_version == _live_version(catalog, identity)
                assert not resumed.added and not resumed.removed
                assert resumed.updated[record_id].values["title"].value == "after restart"

    asyncio.run(scenario())


# The waker against a scripted watch: rescan, loss, replacement and an
# unavailable backend.


class _Monitor:
    def __init__(self):
        self.wakes = threading.Semaphore(0)

    def wake(self):
        self.wakes.release()

    def woken(self, timeout=10):
        return self.wakes.acquire(timeout=timeout)


class _ScriptedWatch:
    """Returns scripted wait results, then blocks until stopped."""

    def __init__(self, results, identity="same"):
        self._results = list(results)
        self._identity = identity
        self._stop = threading.Event()
        self.closed = False

    def wait(self, timeout):
        if self._results:
            return self._results.pop(0)
        return "stopped" if self._stop.wait(timeout) else "timeout"

    def check(self):
        return self._identity

    def stop(self):
        self._stop.set()

    def close(self):
        self._stop.set()
        self.closed = True


class _Backend:
    def __init__(self, *watches):
        self._watches = list(watches)
        self.opened = []

    def __call__(self, folder):
        watch = self._watches.pop(0)
        if isinstance(watch, BaseException):
            raise watch
        self.opened.append(watch)
        return watch


class _ObservationSession:
    def __init__(self, *versions):
        self.versions = iter(versions)
        self.closes = 0

    def get_handle(self, _handle):
        return self

    def get_id(self):
        return "root-id"

    def get_version(self):
        version = next(self.versions)
        if isinstance(version, Exception):
            raise version
        return version

    def close(self):
        assert not changes_module._LOCK.locked()
        self.closes += 1


@pytest.mark.parametrize("include_initial", [False, True])
def test_failed_first_change_open_releases_observation_resources(tmp_path, monkeypatch,
                                                                 include_initial):
    sessions = [_ObservationSession(1, OSError("observation unavailable")),
                _ObservationSession(2, 2)]
    next_session = iter(sessions)
    monkeypatch.setattr(provider, "open_database", lambda *args, **kwargs: next(next_session))
    watches = [_ScriptedWatch([]), _ScriptedWatch([])]
    backend = _Backend(*watches)
    new_waker = changes_module._DirectoryWaker
    wakers = []

    def track_waker(folder):
        waker = new_waker(folder, open_watch=backend)
        wakers.append(waker)
        return waker

    monkeypatch.setattr(changes_module, "_DirectoryWaker", track_waker)

    with pytest.raises(OSError, match="observation unavailable"):
        changes_module.open_changes(tmp_path, "db", interval=SLOW,
                                    include_initial=include_initial)
    assert not changes_module._MONITORS
    assert not changes_module._WAKERS
    assert sessions[0].closes == 1
    assert watches[0].closed
    assert not wakers[0]._thread.is_alive()

    with changes_module.open_changes(tmp_path, "db", interval=SLOW) as changes:
        assert changes.poll() is None
    assert sessions[1].closes == 1
    assert watches[1].closed


def test_failed_attachment_keeps_an_existing_session_open(tmp_path, monkeypatch):
    session = _ObservationSession(1, 1, OSError("observation unavailable"), 1, 2)
    monkeypatch.setattr(provider, "open_database", lambda *args, **kwargs: session)

    with changes_module.open_changes(tmp_path, "db", interval=SLOW, notify=False) as first:
        with pytest.raises(OSError, match="observation unavailable"):
            changes_module.open_changes(tmp_path, "db", interval=SLOW, notify=False)
        assert session.closes == 0
        assert first._monitor._handles == {first}
        first._monitor.check()
        assert first.poll() is None
        first._monitor.check()
        assert first.poll().version == 2
    assert session.closes == 1


def test_after_fork_uses_a_fresh_change_registry(tmp_path, monkeypatch):
    old_lock = threading.Lock()
    monkeypatch.setattr(changes_module, "_LOCK", old_lock)
    monkeypatch.setattr(changes_module, "_MONITORS", {"parent": object()})
    monkeypatch.setattr(changes_module, "_WAKERS", {"parent": object()})
    session = _ObservationSession(1, 1)
    monkeypatch.setattr(provider, "open_database", lambda *args, **kwargs: session)

    with old_lock:
        changes_module._forget_after_fork()
        assert not changes_module._LOCK.locked()
        assert not changes_module._MONITORS
        assert not changes_module._WAKERS
        with changes_module.open_changes(tmp_path, "db", interval=SLOW, notify=False) as changes:
            assert changes.poll() is None

    assert session.closes == 1


def _until(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


def test_activity_and_rescan_wake_every_monitor():
    first, second = _Monitor(), _Monitor()
    gate = threading.Event()

    class Gated(_ScriptedWatch):
        def wait(self, timeout):
            gate.wait(10)
            return super().wait(timeout)

    watch = Gated(["activity", "rescan"])
    waker = changes_module._DirectoryWaker("unused", _Backend(watch), identity_period=0.05)
    try:
        waker.add(first)
        waker.add(second)
        gate.set()
        assert first.woken() and first.woken()
        assert second.woken() and second.woken()
    finally:
        waker.stop()
    assert watch.closed


def test_activity_wakes_again_on_the_follow_up_backoff():
    # The event comes before the publication it announces, so one activity
    # wakes the monitors now and again on the follow-up backoff, then stays
    # quiet. Follow-ups that are overdue together are delivered as one wake,
    # so a delayed waker thread gives fewer wakes than there are follow-ups.
    monitor = _Monitor()
    gate = threading.Event()

    class Gated(_ScriptedWatch):
        def wait(self, timeout):
            gate.wait(10)
            return super().wait(timeout)

    waker = changes_module._DirectoryWaker(
        "unused", _Backend(Gated(["activity"])), identity_period=30)
    waker.add(monitor)
    try:
        last_follow_up = changes_module.FOLLOW_UP[-1]
        started = time.monotonic()
        gate.set()
        assert monitor.woken()
        wakes, last_wake = 1, time.monotonic()
        # Each later wake is a follow-up. The loop ends on the first quiet
        # stretch longer than the gap before the last follow-up.
        while monitor.woken(timeout=last_follow_up + 0.5):
            wakes, last_wake = wakes + 1, time.monotonic()
        assert 2 <= wakes <= 1 + len(changes_module.FOLLOW_UP)
        assert last_wake - started >= last_follow_up
    finally:
        waker.stop()


def test_a_lost_or_replaced_watch_wakes_monitors_and_is_rearmed():
    monitor = _Monitor()
    gate = threading.Event()

    class Lost(_ScriptedWatch):
        def wait(self, timeout):
            gate.wait(10)
            return super().wait(timeout)

    lost = Lost(["watch_lost"])
    replaced = _ScriptedWatch([], identity="replaced")
    steady = _ScriptedWatch([])
    backend = _Backend(lost, replaced, steady)
    waker = changes_module._DirectoryWaker("unused", backend, identity_period=0.05)
    waker.add(monitor)
    try:
        gate.set()
        assert _until(lambda: waker.rearms == 2)
        assert lost.closed and replaced.closed and not steady.closed
        assert monitor.woken()
    finally:
        waker.stop()
    assert steady.closed


def test_an_unavailable_backend_falls_back_to_the_timer_and_logs_once(caplog):
    changes_module._REPORTED.discard("OSError")
    later = _ScriptedWatch([])
    backend = _Backend(OSError("unsupported"), OSError("still unsupported"), later)
    monitor = _Monitor()
    with caplog.at_level("WARNING", logger="gyldan_shared.changes"):
        waker = changes_module._DirectoryWaker("folder", backend, identity_period=0.05)
        assert not waker.armed
        waker.add(monitor)
        try:
            assert monitor.woken()
            assert waker.armed
        finally:
            waker.stop()
    assert later.closed
    assert len([r for r in caplog.records if "directory notifications unavailable" in r.getMessage()]) == 1


# The native watch itself.


_FORK_WATCH = """
import os
import signal
import sys
import threading
import traceback

from gyldan_shared.changes import _DirectoryWaker, _NativeWatch

folder = sys.argv[1]
watch = _NativeWatch(folder)
ready = threading.Event()
results = []

def wait():
    ready.set()
    results.append(watch.wait(10))

waiter = threading.Thread(target=wait)
waiter.start()
try:
    assert ready.wait(2)
    pid = os.fork()
    if pid == 0:
        signal.alarm(5)
        try:
            for read in (lambda: watch.wait(0), watch.check):
                try:
                    read()
                except RuntimeError as error:
                    assert str(error) == 'inherited_watch'
                else:
                    raise AssertionError('inherited watch was usable')
            del read
            watch.stop()
            watch.close()
            del watch
            if sys.platform == 'darwin':
                waker = _DirectoryWaker(folder)
                try:
                    assert not waker.armed
                finally:
                    waker.stop()
            else:
                fresh = _NativeWatch(folder)
                try:
                    assert fresh.check() == 'same'
                finally:
                    fresh.close()
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0, status
    assert waiter.is_alive()
finally:
    watch.stop()
    waiter.join(5)
    watch.close()
assert results == ['stopped'], results
"""


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX fork")
def test_native_watch_discards_inherited_watch_and_keeps_parent_working(tmp_path):
    result = subprocess.run([sys.executable, "-c", _FORK_WATCH, str(tmp_path)],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_the_native_watch_reports_activity_stops_and_checks_identity(tmp_path):
    folder = tmp_path / "watched"
    folder.mkdir()
    watch = changes_module._NativeWatch(str(folder))
    try:
        assert watch.wait(0) == "timeout"
        (folder / "entry").write_bytes(b"x")
        assert watch.wait(10) == "activity"
        # One write may be reported more than once; drain what is pending.
        while watch.wait(0.2) != "timeout":
            pass
        assert watch.check() == "same"

        result = []
        waiter = threading.Thread(target=lambda: result.append(watch.wait(30)))
        waiter.start()
        time.sleep(0.2)
        watch.stop()
        waiter.join(10)
        assert result == ["stopped"]
    finally:
        watch.close()
    watch.close()
    assert watch.wait(0) == "stopped"

    watch = changes_module._NativeWatch(str(folder))
    try:
        folder.rename(tmp_path / "moved")
        folder.mkdir()
        assert watch.check() == "replaced"
        folder.rmdir()
        assert watch.check() == "missing"
    finally:
        watch.close()
    with pytest.raises(FileNotFoundError):
        changes_module._NativeWatch(str(tmp_path / "absent"))
