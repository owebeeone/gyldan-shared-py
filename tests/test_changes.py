"""Change handles over native Shared: Catalog.open_changes (timer stage)."""

import asyncio

import gyldan_shared as shared
from gyldan_core import NotThere
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V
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
