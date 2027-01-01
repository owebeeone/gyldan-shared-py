"""Dynamic committed history from an independent Shared session."""
from contextlib import closing
import threading

import pytest
from gyldan_core import HandleEnum, PropertyType, PropertyValue
from gyldan_shared import Catalog
from gyldan_shared.live import HistoryColumn, watch_children, watch_history


def test_history_advances_across_coalescing_and_removal(native_catalog, monkeypatch):
    root, database, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database) as writer, catalog.open(database, read_only=True) as reader:
        main = writer.get_handle()
        with main.transaction():
            main.define_concept("Meter", {"tick": "number", "value": "number"})
        child = main.create_handle(HandleEnum.OVERLAY)
        with child.transaction():
            key = child.create_record("Meter", {"tick": 1, "value": 11})
        column = HistoryColumn(child.get_id(), key, "tick", "value")

        def publish(name):
            with main.transaction():
                main.set_store_property("visible", PropertyValue(name, PropertyType.STRING))

        def select(head):
            return (column,) if head.get_store_property("visible").value else ()

        publish("meter")
        stop = threading.Event()
        timer = threading.Timer(15, stop.set)
        timer.start()
        try:
            with closing(watch_history(catalog, reader, select, stop, interval=0.05)) as results:
                assert next(results) == ((column, ((1, PropertyValue(11, PropertyType.NUMBER)),)),)
                visited = []
                at = type(child).at

                def trace(handle, version):
                    if isinstance(version, int):
                        visited.append(version)
                    return at(handle, version)

                monkeypatch.setattr(type(child), "at", trace)
                with child.transaction():
                    child.set_store_property("note", PropertyValue("other", PropertyType.STRING))
                for tick in (2, 3, 4):
                    with child.transaction():
                        child.set(key, "tick", tick)
                        child.set(key, "value", 10 + tick)
                while True:
                    ((_, rows),) = next(results)
                    if len(rows) == 4:
                        break
                assert [(n, v.value) for n, v in rows] == [(1, 11), (3, 12), (4, 13), (5, 14)]
                assert sorted(visited) == [2, 3, 4, 5]
                publish("")
                assert next(results) == ()
            assert not reader.is_closed()
        finally:
            timer.cancel()


def test_selector_failure_surfaces_and_releases_watch(native_catalog):
    root, database, _, _ = native_catalog
    catalog = Catalog(root)

    def broken(head):
        raise RuntimeError("selection failed")

    with catalog.open(database) as session:
        with pytest.raises(RuntimeError, match="selection failed"):
            with watch_children(catalog, session, broken):
                pytest.fail("failed selector must not publish")
        assert not session.is_closed()
