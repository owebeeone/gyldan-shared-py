"""Integrated fixed-view read scope qualification against the Shared provider."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from contextvars import copy_context
from dataclasses import replace
import os
import subprocess
import sys
from threading import Event
from uuid import uuid4

import pytest

from gyldan import ObjectHandle, current, instance_id, query
from gyldan_core import NotAllowed, NotThere, QueryKey
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V
from gyldan_core.migrations import migration_callback
from gyldan_shared import Catalog
from gyldan_testing import MemoryStorage


class ScopeSample:
    number: int
    text: str
    flag: bool
    fraction: float
    missing: str


def _seed(database):
    live = ObjectHandle(database.get_handle("main"))
    with live.transaction():
        concept = live.define(ScopeSample)
        concept.properties["fallback"] = live.create(
            "property", name="fallback", property_type="string", required=False, default="default",
        )
        concept.properties["scores"] = live.create(
            "property", name="scores", property_type="bigint", required=False,
            shape="list", element_type="bigint",
        )
    with live.transaction():
        first = live.create(concept, number=7, text="before", flag=True,
                            fraction=1.25, scores=[2, 4])
        second = live.create(concept, number=1 << 200, text="second")
    return live, instance_id(concept), instance_id(first), instance_id(second)


def _fixed(live, *, committed=True):
    return ObjectHandle(live._backend.snapshot(committed=committed))


def _trace(backend, monkeypatch):
    """Observe real bridge calls and results while preserving their behavior."""
    native = backend._core
    events = []

    def call(operation, *args):
        result = native(operation, *args)
        events.append((operation, args, result))
        return result

    monkeypatch.setattr(backend, "_core", call)
    return events


def _readings(events, property_name=None):
    return [
        (args, value) for name, args, value in events
        if name == "reading" and (property_name is None or args[1] == property_name)
    ]


def test_fixed_and_live_visibility_through_pending_rollback_and_schema_commit(
    storage_factory, monkeypatch,
):
    database = storage_factory()
    live, concept, identity, _ = _seed(database)
    fixed = _fixed(live)
    saved = fixed.get(identity)
    assert saved.number == 7
    stale_reading = saved._state.cache["number"]
    backend = live._backend
    with fixed._fixed_read_scope() as admitted:
        assert admitted
        backend.start_transaction()
        try:
            backend.get_instance(identity).set_property("number", V(8, T.BIGINT))
            pending = _fixed(live, committed=False)
            for reader in (live, pending):
                with reader._fixed_read_scope() as declined:
                    assert not declined
                    assert reader.get(identity).number == 8
            assert saved.number == 7
        finally:
            backend.rollback()
        assert live.get(identity).number == 7
        with pending._fixed_read_scope() as declined:
            assert not declined
            assert pending.get(identity).number == 8

        live_row = live.get(identity)
        with live._fixed_read_scope() as declined:
            assert not declined
            first_value = live_row.number
            with live.transaction():
                live_row.number = 9
                live_row.text = "after"
            assert (first_value, live_row.text) == (7, "after")
        assert (saved.number, saved.text) == (7, "before")
        assert fixed.get(identity) is saved
        assert list(query(fixed.get_class("ScopeSample")))[0] is saved

        with backend.transaction():
            backend.get_instance(concept).define_property("later", T.STRING, False, V("new", T.STRING))
        with pytest.raises(AttributeError):
            _ = saved.later

        newer = _fixed(live)
        latest = newer.get(identity)
        assert latest.number == 9
        current_reading = latest._state.cache["number"]
        assert current_reading._cache_token != stale_reading._cache_token
        latest._state.cache["number"] = stale_reading
        events = _trace(newer._backend, monkeypatch)
        with newer._fixed_read_scope() as admitted:
            assert admitted
            assert latest.number == 9
            assert len(_readings(events, "number")) == 1
            assert (latest.text, latest.later, latest.later) == ("after", "new", "new")
        assert (saved.number, saved.text) == (7, "before")


_EXTERNAL_WRITER = """
import sys
from gyldan import ObjectHandle
from gyldan_shared import Catalog

root, database_id, identity = sys.argv[1:]
with Catalog(root).open(database_id=database_id) as database:
    writer = ObjectHandle(database.get_handle("main"))
    with writer.transaction():
        row = writer.get(identity)
        row.number = 10
        row.text = "published"
"""


def test_fixed_scope_does_not_change_external_publication_visibility(storage_factory, native_catalog):
    root, database_id, _, _ = native_catalog
    writer = storage_factory()
    _, _, identity, _ = _seed(writer)
    writer.close()
    with Catalog(root).open(database_id=database_id, read_only=True) as database:
        live = ObjectHandle(database.get_handle("main"))
        fixed = _fixed(live)
        old = fixed.get(identity)
        live_row = live.get(identity)
        assert (old.number, old.text, live_row.number) == (7, "before", 7)
        with fixed._fixed_read_scope() as admitted:
            assert admitted
            result = subprocess.run(
                [sys.executable, "-c", _EXTERNAL_WRITER, str(root), database_id, identity],
                capture_output=True, text=True, timeout=60,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            assert (old.number, old.text) == (7, "before")
            assert (live_row.number, live_row.text) == (10, "published")
            newest = _fixed(live)
            with newest._fixed_read_scope() as newest_admitted:
                assert newest_admitted
                new = newest.get(identity)
                assert (new.number, new.text) == (10, "published")
                assert new._state.cache["number"]._cache_token != old._state.cache["number"]._cache_token


def test_fixed_scope_requires_reading_provenance_and_exact_selector(
    storage_factory, native_catalog, monkeypatch,
):
    root, database_id, _, _ = native_catalog
    database = storage_factory()
    live, _, identity, second = _seed(database)
    fixed = _fixed(live)
    obj = fixed.get(identity)
    assert (obj.number, obj.text, fixed.get(second).number) == (7, "before", 1 << 200)
    originally_retained = obj._state.cache["number"]
    same_backend_owner = ObjectHandle(fixed._backend)
    other_owner_obj = same_backend_owner.get(identity)
    assert other_owner_obj.number == 7
    other_backend = _fixed(live)
    other_backend_obj = other_backend.get(identity)
    assert other_backend_obj.number == 7
    events = _trace(fixed._backend, monkeypatch)

    with Catalog(root).open(database_id=database_id, read_only=True) as independent:
        other_session = _fixed(ObjectHandle(independent.get_handle("main")))
        remote = other_session.get(identity)
        assert remote.number == 7
        foreign_session = remote._state.cache["number"]
        assert foreign_session is not originally_retained
        assert independent.database_id() == database.database_id()
        assert foreign_session.database_identity is not originally_retained.database_identity
        assert foreign_session._cache_token == originally_retained._cache_token

        counterfeit = replace(originally_retained)
        assert counterfeit is not originally_retained
        assert counterfeit == originally_retained
        assert counterfeit._cache_token == originally_retained._cache_token
        passed_as_cached = fixed._backend.reading(identity, "number", cached=counterfeit)
        assert passed_as_cached is counterfeit
        altered_revision = list(originally_retained._cache_token)
        altered_revision[2] += 1

        candidates = {
            "constructed reading echoed through public cached=": passed_as_cached,
            "genuine reading from another session": foreign_session,
            "genuine reading from another typed owner on the same backend":
                other_owner_obj._state.cache["number"],
            "genuine reading from a different fixed backend": other_backend_obj._state.cache["number"],
            "different property selector": obj._state.cache["text"],
            "different instance selector": fixed.get(second)._state.cache["number"],
            "different key selector": replace(originally_retained, key=QueryKey(1)),
            "collection selector": replace(originally_retained, entries=()),
            "different entry order": replace(originally_retained, entry_order="insertion"),
            "different token revision": replace(originally_retained, _cache_token=tuple(altered_revision)),
        }
        with fixed._fixed_read_scope() as admitted:
            assert admitted
            events.clear()
            assert obj.number == 7 and not _readings(events)
            for reason, candidate in candidates.items():
                obj._state.cache["number"] = candidate
                events.clear()
                assert obj.number == 7, reason
                assert len(_readings(events, "number")) == 1, reason

            # An active scope for fixed must never affect another handle, even
            # where the underlying backend and view are the same.
            events.clear()
            assert other_owner_obj.number == 7
            assert len(_readings(events, "number")) == 1
            assert any(name == "transaction_info" for name, _, _ in events)

    foreign_db = storage_factory()
    foreign_live, _, foreign_id, _ = _seed(foreign_db)
    foreign = _fixed(foreign_live)
    foreign_obj = foreign.get(foreign_id)
    assert foreign_obj.number == 7
    foreign_reading = foreign_obj._state.cache["number"]
    different_identity = foreign_reading.database_identity
    assert different_identity is not originally_retained.database_identity
    with fixed._fixed_read_scope() as admitted:
        assert admitted
        for candidate in (foreign_reading,
                          replace(originally_retained, database_identity=different_identity)):
            obj._state.cache["number"] = candidate
            events.clear()
            assert obj.number == 7
            assert len(_readings(events, "number")) == 1


def test_declined_scope_preserves_migrations_and_unsupported_provider_reads(storage_factory, monkeypatch):
    live, _, identity, _ = _seed(storage_factory())
    fixed = _fixed(live)
    row = fixed.get(identity)
    assert row.number == 7
    events = _trace(fixed._backend, monkeypatch)
    with migration_callback():
        assert row.number == 7
        events.clear()
        with fixed._fixed_read_scope() as declined:
            assert not declined
            assert row.number == 7
        assert len(_readings(events, "number")) == 1
    with fixed._fixed_read_scope() as admitted:
        assert admitted
        with migration_callback():
            events.clear()
            assert row.number == 7
            assert len(_readings(events, "number")) == 1

    with live._backend.transaction():
        live._backend.install_migrations()
    migrated = _fixed(live)
    migrated_events = _trace(migrated._backend, monkeypatch)
    with migrated._fixed_read_scope() as declined:
        assert not declined
        assert migrated.get(identity).number == 7
    assert len(_readings(migrated_events, "number")) == 1

    memory = MemoryStorage()
    try:
        memory_live, _, memory_id, _ = _seed(memory)
        memory_fixed = _fixed(memory_live)
        previously_read = memory_fixed.get(memory_id)
        with memory_fixed._fixed_read_scope() as declined:
            assert not declined
            assert memory_fixed.get(memory_id) is previously_read
            assert previously_read.number == 7
            assert list(query(memory_fixed.get_class("ScopeSample")))[0] is previously_read
            with pytest.raises(AttributeError):
                _ = previously_read.absent
    finally:
        memory.close()


def _lifecycle_errors(reader, row, identity, selection):
    errors = []
    for operation in (lambda: row.absent, lambda: row.number,
                      lambda: reader.get(identity), lambda: list(selection)):
        with pytest.raises((AttributeError, NotAllowed)) as raised:
            operation()
        errors.append((type(raised.value), getattr(raised.value, "reason", None)))
    return errors


@pytest.mark.parametrize("close_first", [True, False])
def test_scope_close_preserves_read_error_precedence(storage_factory, close_first):
    database = storage_factory()
    live, _, identity, _ = _seed(database)
    fixed = _fixed(live)
    row = fixed.get(identity)
    selection = query(fixed.get_class("ScopeSample"))
    assert row.number == 7

    if close_first:
        database.close()
    with fixed._fixed_read_scope() as admitted:
        assert admitted is not close_first
        if not close_first:
            database.close()
        scoped = _lifecycle_errors(fixed, row, identity, selection)
    assert scoped == _lifecycle_errors(fixed, row, identity, selection)
    assert scoped == [(AttributeError, None), *[(NotAllowed, "storage_closed")] * 3]


def test_scope_close_racing_admission_falls_back_to_ordinary_errors(storage_factory, monkeypatch):
    database = storage_factory()
    live, _, identity, _ = _seed(database)
    fixed = _fixed(live)
    row = fixed.get(identity)
    selection = query(fixed.get_class("ScopeSample"))
    assert row.number == 7

    completed_guard, completed_close = Event(), Event()
    check = database._check

    def pause_after_guard():
        check()
        completed_guard.set()
        assert completed_close.wait(15), "close did not complete during admission"

    def try_admission():
        with fixed._fixed_read_scope() as admitted:
            assert not admitted
            return _lifecycle_errors(fixed, row, identity, selection)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as worker:
        patch.setattr(database, "_check", pause_after_guard)
        attempt = worker.submit(try_admission)
        try:
            assert completed_guard.wait(15), "admission never completed the session guard"
            database.close()
        finally:
            completed_close.set()
        scoped = attempt.result(timeout=15)
    assert scoped == _lifecycle_errors(fixed, row, identity, selection)


def test_scope_rejects_inherited_session_before_native_admission(storage_factory, monkeypatch):
    database = storage_factory()
    live, _, identity, _ = _seed(database)
    fixed = _fixed(live)
    row = fixed.get(identity)
    selection = query(fixed.get_class("ScopeSample"))
    assert row.number == 7
    calls = []
    extension = database._extension
    core_call = extension.core_call

    def observe_call(*args):
        calls.append(args[2])
        return core_call(*args)

    with monkeypatch.context() as patch:
        patch.setattr(extension, "core_call", observe_call)
        patch.setattr(database, "_pid", -1)
        with fixed._fixed_read_scope() as declined:
            assert not declined
            scoped = _lifecycle_errors(fixed, row, identity, selection)
        assert scoped == _lifecycle_errors(fixed, row, identity, selection)
        assert scoped == [(NotAllowed, "forked")] * 4
        assert calls == []


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires a platform with os.fork")
def test_scope_declines_a_real_fork_before_native_admission(storage_factory):
    from signal import SIG_DFL, SIGALRM, alarm, signal

    live, _, identity, _ = _seed(storage_factory())
    fixed = _fixed(live)
    row = fixed.get(identity)
    selection = query(fixed.get_class("ScopeSample"))
    assert row.number == 7
    child = os.fork()
    if child == 0:
        signal(SIGALRM, SIG_DFL)
        alarm(15)
        try:
            with fixed._fixed_read_scope() as declined:
                assert not declined
                assert _lifecycle_errors(fixed, row, identity, selection) == [(NotAllowed, "forked")] * 4
        except BaseException:
            os._exit(1)
        os._exit(0)
    _, status = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(status) == 0


def test_unexpected_admission_failure_propagates(storage_factory, monkeypatch):
    live, _, identity, _ = _seed(storage_factory())
    fixed = _fixed(live)
    row = fixed.get(identity)
    assert row.number == 7
    original = fixed._backend._core
    fault = OSError("qualification admission failure")

    def fail_admission(operation, *args):
        if operation == "begin_fixed_read_scope":
            raise fault
        return original(operation, *args)

    monkeypatch.setattr(fixed._backend, "_core", fail_admission)
    with pytest.raises(OSError) as raised, fixed._fixed_read_scope():
        pytest.fail("unexpected admission error entered the scope body")
    assert raised.value is fault
    assert row.number == 7


def test_nested_scope_context_and_cursor_do_not_confuse_or_extend_their_entries(
    storage_factory, monkeypatch,
):
    live, _, identity, second = _seed(storage_factory())
    fixed = _fixed(live)
    row = fixed.get(identity)
    second_row = fixed.get(second)
    assert (row.number, second_row.number) == (7, 1 << 200)
    selection = query(fixed.get_class("ScopeSample"))
    events = _trace(fixed._backend, monkeypatch)
    body_error = ValueError("scope body")

    with fixed._fixed_read_scope() as outer:
        assert outer
        escaped_cursor = iter(selection)
        suspended_cursor = iter(selection)
        active_copy = copy_context()
        events.clear()
        assert row.number == 7
        assert not _readings(events)

        # copy_context keeps the variables, but reading from the copy must
        # still poll and send the ordinary cached token to native.
        assert active_copy.run(lambda: row.number) == 7
        assert len(_readings(events, "number")) == 1
        copied_cursor = iter(selection)
        events.clear()
        assert active_copy.run(next, copied_cursor) is row
        assert any(name == "transaction_info" for name, _, _ in events)

        with pytest.raises(ValueError) as raised, fixed._fixed_read_scope() as inner:
            assert inner
            events.clear()
            assert next(suspended_cursor) is row
            assert not any(name == "transaction_info" for name, _, _ in events)
            events.clear()
            assert row.number == 7
            assert not _readings(events)
            raise body_error
        assert raised.value is body_error
        events.clear()
        assert next(suspended_cursor) is second_row
        assert not any(name == "transaction_info" for name, _, _ in events)
        assert row.number == 7
        assert not _readings(events)

        with live._fixed_read_scope() as declined:
            assert not declined
            events.clear()
            assert row.number == 7
            assert len(_readings(events, "number")) == 1
        events.clear()
        assert row.number == 7
        assert not _readings(events)

    events.clear()
    assert active_copy.run(lambda: row.number) == 7
    assert len(_readings(events, "number")) == 1
    events.clear()
    assert list(escaped_cursor) == [row, second_row]
    assert any(name == "transaction_info" for name, _, _ in events)
    events.clear()
    assert row.number == 7
    assert len(_readings(events, "number")) == 1


def test_scoped_query_polls_once_before_the_native_query_and_preserves_rows(
    storage_factory, monkeypatch,
):
    live, _, identity, second = _seed(storage_factory())
    fixed = _fixed(live)
    selection = query(fixed.get_class("ScopeSample"))
    expected = [(identity, 7, "before"), (second, 1 << 200, "second")]

    def scan():
        return [(instance_id(row), row.number, row.text) for row in selection]

    assert scan() == expected
    events = _trace(fixed._backend, monkeypatch)
    with fixed._fixed_read_scope() as admitted:
        assert admitted
        events.clear()
        assert scan() == expected
        operations = [name for name, _, _ in events]
        assert operations[0:2] == ["transaction_info", "instances_of"]
        assert operations.count("transaction_info") == 1
        rows = [row for name, _, row in events if name == "cursor_next"]
        assert rows[0]["shared_capture"] is True
        assert rows[1] == (second, rows[0]["concept_id"], True, False)
        assert rows[2] is None
        assert not _readings(events)
        events.clear()
        assert not fixed.in_transaction()
        assert [name for name, _, _ in events] == ["transaction_info"]


def test_point_reuse_requires_a_successful_lookup_in_the_owning_scope(
    storage_factory, monkeypatch,
):
    database = storage_factory()
    live, _, identity, _ = _seed(database)
    fixed = _fixed(live)
    alias = ObjectHandle(fixed._backend)
    fetched_by_query = query(fixed.get_class("ScopeSample")).first()
    assert instance_id(fetched_by_query) == identity
    events = _trace(fixed._backend, monkeypatch)

    def descriptions():
        return [args[0] for name, args, _ in events if name == "describe_instance"]

    with fixed._fixed_read_scope() as admitted:
        assert admitted
        assert fixed.get(identity) is fetched_by_query
        assert fixed.get(identity) is fetched_by_query
        assert descriptions() == [identity]
        assert copy_context().run(fixed.get, identity) is fetched_by_query
        assert alias.get(identity) is not fetched_by_query
        assert descriptions() == [identity] * 3
        assert fixed.get(identity) is fetched_by_query
        assert descriptions() == [identity] * 3

    assert fixed.get(identity) is fetched_by_query
    assert descriptions() == [identity] * 4
    with fixed._fixed_read_scope() as admitted:
        assert admitted
        with live.transaction():
            live.get(identity).number = 9
        assert fixed.get(identity) is fetched_by_query
        assert fetched_by_query.number == 7
        assert _fixed(live).get(identity).number == 9
        assert descriptions() == [identity] * 4
        database.close()
        with pytest.raises(NotAllowed) as closed:
            fixed.get(identity)
        assert closed.value.reason == "storage_closed"


def test_shared_cursor_capture_preserves_inherited_rows_and_lazy_links(
    storage_factory, monkeypatch,
):
    database = storage_factory()
    writer = ObjectHandle(database.get_handle("main"))

    class CursorParent:
        number: int

    with writer.transaction():
        parent = writer.define(CursorParent)
        parent.properties["link"] = writer.create(
            "property", name="link", property_type="concept_instance", required=False,
            target_concept=parent,
        )
        child = writer.create("concept", name="CursorChild")
        child.extends[instance_id(parent)] = parent
    with writer.transaction():
        end = writer.create(parent, number=4)
        middle = writer.create(parent, number=3, link=end)
        one = writer.create(child, number=1, link=middle)
        two = writer.create(parent, number=2, link=middle)

    fixed = _fixed(writer)
    selection = query(fixed.get_class("CursorParent"))
    head = selection.where(selection.number < 3).order_by(selection.number.asc())
    events = _trace(fixed._backend, monkeypatch)
    with fixed._fixed_read_scope() as admitted:
        assert admitted
        cursor = iter(head)
        first = next(cursor)
        assert type(first).__name__ == "CursorChild"
        assert first.number == 1
        assert set(fixed._live_instances) == {instance_id(one)}

    second = next(cursor)
    assert (instance_id(first), instance_id(second)) == (instance_id(one), instance_id(two))
    assert second.number == 2
    assert set(fixed._live_instances) == {instance_id(one), instance_id(two)}
    with pytest.raises(StopIteration):
        next(cursor)
    wire = [row for name, _, row in events if name == "cursor_next"]
    assert wire[0]["shared_capture"] is True
    assert wire[0]["concept_id"] == instance_id(child)
    assert wire[1] == (instance_id(two), instance_id(parent), True, False)
    assert wire[2] is None
    with fixed._fixed_read_scope() as admitted:
        assert admitted
        assert [first, second] == list(head)
        assert first.link is second.link
        assert instance_id(first.link) == instance_id(middle)
        assert instance_id(end) not in fixed._live_instances
        assert instance_id(first.link.link) == instance_id(end)
        closing = iter(head)
        assert next(closing) is first
        database.close()
        with pytest.raises(NotAllowed) as closed:
            next(closing)
        assert closed.value.reason == "storage_closed"


def test_scalar_decoding_defaults_collections_and_committed_wrapper_parity(
    storage_factory, monkeypatch,
):
    live, _, identity, second = _seed(storage_factory())
    fixed = _fixed(live)
    first, huge = fixed.get(identity), fixed.get(second)
    committed = current(first)
    absent = str(uuid4())

    def read():
        values = (first.number, huge.number, first.text, first.flag, first.fraction,
                  first.missing, first.fallback, list(first.scores), committed.number)
        with pytest.raises(AttributeError):
            _ = first.unknown
        with pytest.raises(NotThere) as missing:
            fixed.get(absent)
        with pytest.raises(NotAllowed) as fixed_write:
            first.number = 99
        return values, type(first), missing.value.reason, fixed_write.value.reason

    expected = read()
    assert expected[0] == (7, 1 << 200, "before", True, 1.25, None, "default", [2, 4], 7)
    assert tuple(map(type, expected[0])) == (int, int, str, bool, float, type(None), str, list, int)
    assert expected[-1] == "fixed"
    events = _trace(fixed._backend, monkeypatch)
    with fixed._fixed_read_scope() as admitted:
        assert admitted
        assert read() == expected
        assert _readings(events, "scores")
        number_reads = _readings(events, "number")
        assert len(number_reads) == 1 and number_reads[0][0][5] is True


def test_scalars_do_not_wrap_reference_targets_and_repeated_links_read_natively(
    storage_factory, monkeypatch,
):
    writer = ObjectHandle(storage_factory().get_handle("main"))

    class CycleNode:
        number: int

    with writer.transaction():
        node = writer.define(CycleNode)
        for name in ("link", "nullable_link"):
            node.properties[name] = writer.create(
                "property", name=name, property_type="concept_instance", required=False,
                target_concept=node,
            )
    with writer.transaction():
        chain = [writer.create(node, number=n) for n in range(128)]
        for obj, following in zip(chain, (*chain[1:], chain[0]), strict=True):
            obj.link = following
        chain[0].nullable_link = None
    backend = writer._backend
    with backend.transaction():
        node_id = instance_id(node)
        definition = backend.get_instance(node_id).define_property(
            "default_link", T.CONCEPT_INSTANCE, False, V(instance_id(chain[1]), T.CONCEPT_INSTANCE),
        )
        backend.get_instance(definition).set_property("target_concept", V(node_id, T.CONCEPT_INSTANCE))
    ids = list(map(instance_id, chain))

    for enabled in (False, True):
        reader = _fixed(writer)
        first = reader.get(ids[0])
        assert first.number == 0
        events = _trace(reader._backend, monkeypatch)
        context = reader._fixed_read_scope() if enabled else nullcontext()
        with context as admitted:
            if enabled:
                assert admitted
            for _ in range(10):
                assert reader.get(ids[0]) is first
                assert first.number == 0
            assert set(reader._live_instances) == {ids[0]}
            assert len(_readings(events, "number")) == (0 if enabled else 10)
            assert all(args[0] == ids[0] for args, _ in _readings(events))
            events.clear()

            second = first.link
            assert first.link is second
            assert instance_id(second) == ids[1]
            assert set(reader._live_instances) == set(ids[:2])
            cold, warm = _readings(events, "link")
            assert cold[1]["reference"]["instance_id"] == ids[1]
            assert warm[1] is None  # Native reading returned its ordinary token hit.
            assert all(args[0] == ids[0] for args, _ in (cold, warm))

            third = second.link
            assert instance_id(third) == ids[2]
            assert set(reader._live_instances) == set(ids[:3])
            assert len(_readings(events, "link")) == 3

            for _ in range(2):
                assert first.default_link is second
                assert first.nullable_link is None
            for name in ("default_link", "nullable_link"):
                assert len(_readings(events, name)) == 2
            assert set(reader._live_instances) == set(ids[:3])

