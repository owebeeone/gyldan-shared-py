"""Live projections over a committed root and its changing direct children."""

from contextlib import contextmanager
from dataclasses import dataclass

from gyldan_core.changes import ChangeHandle, ChangeMonitor

from . import changes


@contextmanager
def watch_children(catalog, session, select=None, *, include_initial=True, interval=1.0):
    """Observe a borrowed session. select(fixed_root) returns (key, child_ids).

    The key must be immutable. A delivery contains the key and the committed
    versions of the selected children in order. With no selector watch Main.
    Keep the session open through exit. Exceptions reach the change reader.
    """
    root = session.get_handle()
    previous = None
    key = None
    children = {}

    def revision():
        nonlocal previous, key, children
        head = root.snapshot(committed=True)
        version = head.get_version()
        if select is None:
            return version
        if previous != version:
            selected, identities = select(head)
            chosen = {
                identity: children[identity] if identity in children else root.child_by_id(identity)
                for identity in identities
            }
            previous, key, children = version, selected, chosen
        return key, tuple(
            (identity, child.snapshot(committed=True).get_version())
            for identity, child in children.items()
        )

    monitor = ChangeMonitor(revision, interval)
    with changes._LOCK:
        waker = changes._waker(catalog.path)
        waker.add(monitor)
    try:
        with ChangeHandle(monitor, session.database_id(), root.get_id(),
                          include_initial=include_initial) as stream:
            yield stream
    finally:
        with changes._LOCK:
            unused = changes._release_waker(waker, monitor)
        if unused is not None:
            unused.stop()


@dataclass(frozen=True)
class HistoryColumn:
    """Project field each time a scalar marker changes on a direct child.

    The record and marker must exist from first onwards. Key is an optional
    immutable application label, returned unchanged with the projection.
    """
    child: str
    instance: str
    marker: str
    field: str
    key: object = None
    first: int = 1


def _extend(fixed, column, prior, cancelled):
    # Commit numbers are local to a child. Walk only actual commits, including
    # those between coalesced notifications. Never publish a partial projection.
    end, marker, rows = prior
    tip = fixed.change
    if tip < end:
        raise ValueError("history moved backwards")
    if tip == end:
        return prior
    tail = []
    for number in fixed.versions():
        if number <= end or number < column.first:
            break
        if cancelled():
            return None
        record = fixed.at(number).get_instance(column.instance)
        token = record.get_property_or(column.marker)
        value = record.get_property_or(column.field)
        if token is None or value is None:
            raise ValueError(f"missing history projection at change {number}")
        tail.append((number, token, value))
    added = []
    for number, token, value in reversed(tail):
        if marker != token:
            added.append((number, value))
            marker = token
    return tip, marker, rows + tuple(added)


def read_history(fixed, column, *, cancelled=lambda: False):
    """Return (local change, PropertyValue) rows in commit order, or None on cancellation."""
    if fixed.get_id() != column.child or not fixed.is_fixed():
        raise ValueError("expected the selected fixed child")
    result = _extend(fixed, column, (0, None, ()), cancelled)
    return None if result is None else result[2]


def watch_history(catalog, session, select, stop, *, interval=1.0):
    """Yield complete, immutable history results for dynamically selected columns.

    select(fixed_root) returns HistoryColumns. Removed columns disappear in
    the next result. Close the generator before releasing the borrowed session.
    """
    def sources(head):
        columns = tuple(select(head))
        return columns, tuple(dict.fromkeys(c.child for c in columns))

    root = session.get_handle()
    state = {}
    published = None
    with watch_children(catalog, session, sources, interval=interval) as events:
        while not stop.is_set():
            event = events.read_sync(timeout=0.25)
            if event is None:
                continue
            columns, versions = event.version
            targets = dict(versions)
            following = {}
            for column in columns:
                if stop.is_set():
                    return
                version = targets[column.child]
                old_version, prior = state.get(column, (None, (0, None, ())))
                if version != old_version:
                    fixed = root.child_by_id(column.child).at(version)
                    prior = _extend(fixed, column, prior, stop.is_set)
                    del fixed
                    if prior is None:
                        return
                following[column] = version, prior
            state = following
            # Parent advances and unrelated child commits can change the
            # capture without changing any of the projected rows.
            result = tuple((column, item[2]) for column, (_, item) in state.items())
            if result != published:
                published = result
                yield result
