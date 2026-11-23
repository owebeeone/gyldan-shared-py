"""Opt-in measurements; normal test runs collect these cases but skip them."""

import json
import platform
from time import perf_counter

import pytest
from gyldan import ObjectHandle, instance_id, query
from gyldan_shared import Catalog


class PerformanceRecord:
    number: int
    text: str


@pytest.mark.performance
@pytest.mark.parametrize(
    "records_per_transaction", [1000, 1],
    ids=["one-transaction", "separate-transactions"],
)
def test_create_1000_int_string_records(
    tmp_path, monkeypatch, filesystem_at, record_testsuite_property,
    records_per_transaction,
):
    """Measure typed creation and native commits, without a speed gate."""
    filesystem = filesystem_at(tmp_path)
    if filesystem not in (None, "NTFS"):
        pytest.skip("Fresh native database creation requires a supported filesystem")
    monkeypatch.delenv("GYLDAN_ENABLE_LOGS", raising=False)
    count = 1000
    first_number = 1000  # Avoid Python's small-integer cache.
    catalog = Catalog(tmp_path / "performance")
    with catalog.create("performance") as database:
        identity = database.database_id()
        objects = ObjectHandle(database.get_handle("main"))
        with objects.transaction():
            concept = objects.define(PerformanceRecord)
        Record = objects.get_class(concept)

        records = []
        create_seconds = commit_seconds = 0.0
        started = perf_counter()
        for offset in range(0, count, records_per_transaction):
            with objects.transaction():
                creating = perf_counter()
                records.extend(
                    objects.create(
                        concept, number=first_number + index,
                        text=f"record-{index:08d}",
                    )
                    for index in range(offset, offset + records_per_transaction)
                )
                created = perf_counter()
            committed = perf_counter()
            create_seconds += created - creating
            commit_seconds += committed - created
        elapsed = perf_counter() - started
        metrics = {
            "records": count,
            "fields": count * 2,
            "records_per_transaction": records_per_transaction,
            "transactions": count // records_per_transaction,
            "create_seconds": create_seconds,
            "commit_seconds": commit_seconds,
            "total_seconds": elapsed,
            "records_per_second": count / elapsed,
            "fields_per_second": count * 2 / elapsed,
            "database_options": "production defaults",
            "python": platform.python_version(),
            "platform": platform.platform(),
        }
        print("\ncreate_1000_int_string: " + json.dumps(metrics, sort_keys=True), flush=True)

        identities = {instance_id(record) for record in records}
        assert len(identities) == count
        assert all(type(record) is Record for record in records)

    # Verify persisted values through a new native session and object handle.
    # Setup, identity checks, close, reopen and readback are outside the timings.
    with catalog.open(database_id=identity, read_only=True) as database:
        objects = ObjectHandle(database.get_handle("main"))
        persisted = list(query(objects.get_class("PerformanceRecord")))
        assert {instance_id(record) for record in persisted} == identities
        assert {(record.number, record.text) for record in persisted} == {
            (first_number + index, f"record-{index:08d}")
            for index in range(count)
        }

    for name, value in metrics.items():
        record_testsuite_property(
            f"create_1000_int_string_batch_{records_per_transaction}_{name}", value,
        )


@pytest.mark.performance
@pytest.mark.parametrize("copies", [1, 4, 16, 64])
def test_lens_cost_as_the_fixture_scales(native_catalog, copies):
    """Measure role lenses, advance and full deltas on the scaled lens fixture.

    The harness checks every lens against the oracle and every advance against
    a full delta; the timings are reported, not gated.
    """
    from gyldan_core.conformance.lens_scale import measure_lens_scale

    root, identity, _, _ = native_catalog
    session = Catalog(root).open(database_id=identity)
    try:
        metrics = measure_lens_scale(session.get_handle("root"), copies)
    finally:
        session.close()
    metrics["python"] = platform.python_version()
    metrics["platform"] = platform.platform()
    print("\nlens_scale: " + json.dumps(metrics, sort_keys=True), flush=True)
