"""Exercise live migration lifecycle through the installed Shared binding."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from stat import S_IWRITE
from threading import Event

import pytest
from gyldan import ObjectHandle, query
from gyldan.migrations import PythonMigrationRunner, configure_runner
from gyldan_core import (
    Condition, MigrationFailed, NotAllowed, NotThere, PropertyType, PropertyValue,
)
from gyldan_core import Test as Predicate
from gyldan_core.graph import Detail, Follow, Ids, Rule, Scan, Selection, Step, evaluate
from gyldan_core.migrations import MigrationMode, TransactionOrigin
from gyldan_shared import Catalog


_MIGRATION_VOCABULARY = {
    "Migration": "a9f61e0a-8b79-5df8-b068-10a06b9f4aac",
    "MigrationSchema": "c786eb11-0858-5841-a29c-1b886245620e",
    "MigrationBinding": "f0d502b8-cd5b-544f-bd3b-eca20a7b9c19",
    "MigrationApplied": "80512920-38b5-59ad-b7de-6a6c4a087a14",
}


def test_migration_vocabulary_uses_the_callers_transaction_and_reopens(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as storage:
        handle = storage.get_handle()
        with handle.transaction():
            handle.define_concept("NativeMigrationVocabularyControl", {"title": "string"})
            record = handle.create_record("NativeMigrationVocabularyControl", {"title": "kept"})
        committed = handle.get_version()

        assert handle.transaction_info() is None
        with pytest.raises(NotAllowed, match="no_transaction"):
            handle.install_migrations()
        with pytest.raises(NotAllowed, match="no_transaction"):
            handle.ensure_migrated(record)

        handle.start_transaction()
        caller = handle.transaction_info()
        assert caller.origin is TransactionOrigin.EXPLICIT_USER
        assert caller.base == committed
        assert not caller.rollback_only
        handle.install_migrations()
        installed = handle.transaction_info()
        assert installed.attempt == caller.attempt
        assert installed.base == caller.base
        handle.install_migrations()
        assert not handle.ensure_migrated(record)
        assert handle.transaction_info() == installed
        assert handle.get_concept("Migration").get_instance_id() == _MIGRATION_VOCABULARY["Migration"]
        handle.rollback()
        assert handle.transaction_info() is None
        assert handle.get_version() == committed
        with pytest.raises(NotThere):
            handle.get_concept("Migration")

        with handle.transaction():
            handle.install_migrations()

    with catalog.open(database_id=identity, read_only=True) as reopened:
        handle = reopened.get_handle()
        assert handle.transaction_info() is None
        assert {
            name: handle.get_concept(name).get_instance_id() for name in _MIGRATION_VOCABULARY
        } == _MIGRATION_VOCABULARY
        assert handle.record(record)["properties"]["title"] == "kept"


class RecordingRunner(PythonMigrationRunner):
    def __init__(self, backend):
        super().__init__()
        self.backend = backend
        self.records = []
        self.before_invoke = None

    def invoke(self, invocation, old, new):
        # Reenter the same Shared connection while its native read is parked.
        attempt = self.backend.transaction_info()
        if invocation.mode is MigrationMode.LIVE:
            assert attempt.attempt == invocation.transaction
        self.records.append(invocation.record)
        if self.before_invoke is not None:
            self.before_invoke()
        return super().invoke(invocation, old, new)


def _publish_split(native_catalog, backend, durations):
    root, identity, _, _ = native_catalog
    with backend.transaction():
        backend.install_migrations()
        subject = backend.define_concept("NativeSplitRun", {
            "title": "string", "duration_seconds": "number",
            "related": {
                "property_type": "concept_instance", "target_concept": "NativeSplitRun",
            },
        })
        records = [backend.create_record("NativeSplitRun") for _ in durations]
        for record, duration in zip(records, durations, strict=True):
            backend.set(record, "title", f"{duration} seconds")
            backend.set(record, "duration_seconds", duration)

    objects = ObjectHandle(backend)
    runner = RecordingRunner(backend)
    configure_runner(objects, runner)
    fixed = objects.at(backend.get_version())
    held = [objects.get(record) for record in records]
    result = subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], "publish-split", str(root).encode().hex(),
         identity, subject, runner.runtime_manifest().encode().hex()],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return objects, fixed, runner, records, held


def test_native_query_materializes_filtered_candidates_as_the_cursor_advances(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as storage:
        backend = storage.get_handle()
        objects, fixed, runner, records, held = _publish_split(
            native_catalog, backend, (20, 125, 185),
        )
        published = backend.get_version()
        candidates = query(objects.get_class("NativeSplitRun"))
        cursor = iter(candidates.where(candidates.whole_minutes == 2))
        matched = next(cursor)
        cursor.close()
        assert matched is held[1]
        assert matched.whole_minutes == 2
        assert matched.remaining_seconds == 5
        assert matched.title == "125 seconds"
        assert runner.records == records[:2]
        assert fixed.get(records[1]).duration_seconds == 125
        assert not hasattr(fixed.get(records[1]), "whole_minutes")

        implicit = backend.transaction_info()
        assert implicit.origin is TransactionOrigin.MIGRATION_READ
        assert implicit.base == published
        assert implicit.logical_revision == 0
        with objects.transaction():
            adopted = backend.transaction_info()
            assert adopted.origin is TransactionOrigin.EXPLICIT_USER
            assert adopted.attempt == implicit.attempt
            assert adopted.base == implicit.base
        assert backend.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as storage:
        backend = storage.get_handle()
        assert backend.record(records[0])["properties"]["whole_minutes"] == 0
        assert backend.record(records[1])["properties"]["whole_minutes"] == 2
        configure_runner(ObjectHandle(backend))
        with pytest.raises(NotAllowed, match="migration_requires_write"):
            backend.record(records[2])
        assert backend.transaction_info() is None


def test_native_lens_reads_migrated_membership_and_projection_then_rolls_back(native_catalog):
    root, identity, _, _ = native_catalog
    with Catalog(root).open(database_id=identity) as storage:
        backend = storage.get_handle()
        objects, _, runner, records, held = _publish_split(native_catalog, backend, (20, 125))
        condition = Condition.leaf(
            "whole_minutes", Predicate.equals(PropertyValue(2, PropertyType.NUMBER)),
        )
        selection = Selection((Rule("minutes", Scan("NativeSplitRun", condition), Detail.FULL),))
        result = evaluate(backend, selection)
        assert set(result.records) == {records[1]}
        assert result.records[records[1]].values["remaining_seconds"] == PropertyValue(
            5, PropertyType.NUMBER,
        )
        assert sorted(runner.records) == sorted(records)
        assert objects.get(records[1]) is held[1]
        assert held[1].remaining_seconds == 5
        objects.rollback()
        assert backend.transaction_info() is None
        assert held[1].remaining_seconds == 5
        assert runner.records.count(records[1]) == 2
        objects.rollback()


def test_failed_native_conversion_keeps_python_cause_and_caller_state(native_catalog):
    root, identity, _, _ = native_catalog
    with Catalog(root).open(database_id=identity) as storage:
        backend = storage.get_handle()
        objects, fixed, _, (record,), _ = _publish_split(native_catalog, backend, (-1,))
        published = backend.get_version()

        def fail_conversion(read):
            with pytest.raises(MigrationFailed) as refused:
                read(record)
            assert refused.value.record_uuid == record
            assert refused.value.phase == "execute"
            assert isinstance(refused.value.__cause__, ValueError)

        def follow(source):
            outward = Follow(Ids((source,)), (Step("related"),))
            return evaluate(backend, Selection((Rule("outward", outward),)))

        fail_conversion(objects.get)
        fail_conversion(follow)
        assert backend.transaction_info() is None
        assert backend.get_version() == published
        assert fixed.get(record).duration_seconds == -1

        with backend.transaction():
            backend.set_store_property("native_bridge_note", PropertyValue("kept", PropertyType.STRING))
            active = backend.transaction_info()
            fail_conversion(backend.record)
            assert backend.transaction_info() == active
        assert backend.get_store_property("native_bridge_note").value == "kept"


def test_native_close_withdraws_the_writer_while_the_live_runner_is_parked(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as storage:
        backend = storage.get_handle()
        _, _, runner, (record,), _ = _publish_split(native_catalog, backend, (125,))
        entered, resume = Event(), Event()

        def park():
            entered.set()
            assert resume.wait(15)

        runner.before_invoke = park
        with catalog.open(database_id=identity) as other:
            owner = other.get_handle()
            with ThreadPoolExecutor(max_workers=1) as worker:
                result = worker.submit(backend.record, record)
                try:
                    assert entered.wait(15)
                    storage.close()
                    assert not result.done()
                    with owner.transaction():
                        owner.set_store_property(
                            "native_bridge_close_witness", PropertyValue("kept", PropertyType.STRING),
                        )
                finally:
                    resume.set()
                with pytest.raises(NotAllowed, match="closed_handle"):
                    result.result(timeout=15)
            assert owner.get_store_property("native_bridge_close_witness").value == "kept"


def test_native_rebuild_replays_only_committed_migration_values_and_receipts(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as storage:
        backend = storage.get_handle()
        _, fixed, runner, (accepted, discarded), _ = _publish_split(
            native_catalog, backend, (125, 185),
        )
        source_version = fixed.get_version()
        subject = backend.get_concept("NativeSplitRun")
        transition = backend.get_instance(subject.get_property("migration_head").value)
        old_schema = transition.get_property("source_schema").value
        new_schema = transition.get_property("target_schema").value
        accepted_key = f"{accepted}/{new_schema}"
        discarded_key = f"{discarded}/{new_schema}"

        accepted_values = backend.record(accepted)
        assert accepted_values["properties"]["remaining_seconds"] == 5
        backend.commit()
        committed = backend.get_version()
        publisher = backend.get_id()
        receipt = backend.get_keyed_property("migration_applied", accepted_key).value
        metadata = {
            record: backend.record(record)
            for record in (transition.get_instance_id(), old_schema, new_schema, receipt)
        }
        assert metadata[receipt]["properties"]["kind"] == "converted"
        assert metadata[receipt]["properties"]["record_uuid"] == accepted
        assert backend.record(discarded)["properties"]["whole_minutes"] == 3
        abandoned = backend.get_keyed_property("migration_applied", discarded_key).value
        backend.rollback()
        assert runner.records == [accepted, discarded]
        assert backend.get_version() == committed
        with pytest.raises(NotThere):
            backend.get_keyed_property("migration_applied", discarded_key)

    journal = next(item.root_journal for item in catalog.databases() if item.database_id == identity)
    files = root / ".gyldan"
    stem = f"{journal.removesuffix('.jrnl')}.u{publisher.replace('-', '')}"
    derived = tuple(files.glob(f"{stem}.w*.gyldan"))
    assert any(path.name.endswith(".root.gyldan") for path in derived)
    prior_working = root / "prior-working-set"
    prior_working.mkdir()
    for path in derived:
        detached = prior_working / path.name
        path.rename(detached)
        # Sealed Windows segments carry a read-only attribute. Remove it only
        # from the detached test files so fixture teardown can discard them.
        detached.chmod(S_IWRITE)

    with catalog.open(database_id=identity) as reopened:
        backend = reopened.get_handle()
        assert tuple(files.glob(f"{stem}.w*.root.gyldan"))
        assert backend.get_version() == committed
        assert backend.record(accepted) == accepted_values
        assert backend.get_keyed_property("migration_applied", accepted_key).value == receipt
        assert {record: backend.record(record) for record in metadata} == metadata
        with pytest.raises(NotThere):
            backend.get_keyed_property("migration_applied", discarded_key)
        with pytest.raises(NotThere):
            backend.get_instance(abandoned)
        with pytest.raises(NotAllowed, match="migration_runner_unavailable"):
            backend.record(discarded)
        assert backend.transaction_info() is None
        before = backend.at(source_version)
        assert before.record(discarded)["properties"]["duration_seconds"] == 185
        assert before.record(accepted)["properties"]["duration_seconds"] == 125
