"""Per-session streamed transaction scratch thresholds."""

import pytest

import gyldan_shared as shared


def test_transaction_memory_bytes_is_a_native_session_setting(tmp_path):
    catalog = shared.Catalog(tmp_path)
    with catalog.create("scratch", directory_durability="allow_best_effort",
                        transaction_memory_bytes=0) as database:
        assert database.transaction_memory_bytes == 0
        identity = database.database_id()
        with pytest.raises(AttributeError):
            database.transaction_memory_bytes = 1
    with catalog.open(identity) as database:
        assert database.transaction_memory_bytes == 64 << 20
    with shared.open_database(tmp_path, read_only=True, transaction_memory_bytes=8193) as database:
        assert database.transaction_memory_bytes == 8193
    with catalog.open(transaction_memory_bytes=0) as database:
        assert database.transaction_memory_bytes == 0


def test_transaction_memory_bytes_direct_create_and_reopen(tmp_path):
    with shared.create_database(tmp_path, "scratch", directory_durability="allow_best_effort",
                                transaction_memory_bytes=2**32 + 1) as database:
        assert database.transaction_memory_bytes == 2**32 + 1
    with shared.open_database(tmp_path, transaction_memory_bytes=None) as database:
        assert database.transaction_memory_bytes == 64 << 20


@pytest.mark.parametrize("value, error", [
    (True, TypeError), (False, TypeError), ("1", TypeError), (1.0, TypeError),
    (-1, ValueError), (1 << 64, ValueError),
])
def test_transaction_memory_bytes_validation_precedes_io(tmp_path, value, error):
    target = tmp_path / "absent"
    catalog = shared.Catalog(target)
    with pytest.raises(error, match="transaction_memory_bytes"):
        catalog.create("scratch", transaction_memory_bytes=value)
    with pytest.raises(error, match="transaction_memory_bytes"):
        catalog.open(transaction_memory_bytes=value)
    assert not target.exists()


@pytest.mark.parametrize("threshold", [0, 8193, None])
def test_session_threshold_rebuilds_from_journal(tmp_path, threshold):
    from test_migration_live_binding import _displace_working_set, _root_journal

    catalog = shared.Catalog(tmp_path)
    with catalog.create("metrics", directory_durability="allow_best_effort") as db:
        identity = db.database_id()
        root = db.get_handle()
        unit = root.get_id()
        with root.transaction():
            root.define_concept("Sample", {"cpu": "number", "rss": "number"})
        with root.transaction():
            records = [root.create_record("Sample", {"cpu": i, "rss": i + 1})
                       for i in range(96)]
        before = root.change
        with root.transaction():
            for i, record in enumerate(records):
                root.set(record, "cpu", i + 1)
                root.set(record, "cpu", i + 2)
                root.set(record, "rss", i + 3)
        after = root.change
    journal = _root_journal(tmp_path, catalog, identity)
    _displace_working_set(tmp_path, journal, unit)
    with catalog.open(identity, transaction_memory_bytes=threshold) as db:
        root = db.get_handle()
        assert root.change == after
        prior = root.at(before)
        for i, record in enumerate(records):
            assert prior.record(record)["properties"] == {"cpu": i, "rss": i + 1}
            assert root.record(record)["properties"] == {"cpu": i + 2, "rss": i + 3}
    with catalog.open(identity, read_only=True, transaction_memory_bytes=0) as db:
        assert db.get_handle().change == after
