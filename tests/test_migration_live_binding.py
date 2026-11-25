"""Exercise live migration lifecycle through the installed Shared binding."""

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from stat import S_IWRITE
from threading import Event

import pytest
from gyldan import ObjectHandle, query
from gyldan.migrations import PythonMigrationRunner, configure_runner
from gyldan_core import (
    Condition, HandleEnum, MigrationFailed, NotAcceptable, NotAllowed, NotThere,
    PropertyType, PropertyValue, QueryKey,
)
from gyldan_core import Test as Predicate
from gyldan_core.graph import Detail, Follow, Ids, Rule, Scan, Selection, Step, evaluate
from gyldan_core.migrations import MigrationMode, TransactionOrigin, canonical_json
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
        self.captures = []
        self.before_invoke = None

    def invoke(self, invocation, old, new):
        # Reenter the same Shared connection while its native read is parked.
        attempt = self.backend.transaction_info()
        if invocation.mode is MigrationMode.LIVE:
            assert attempt.attempt == invocation.transaction
        self.records.append(invocation.record)
        self.captures.append((invocation, old.get("duration_seconds").value))
        if self.before_invoke is not None:
            self.before_invoke()
        return super().invoke(invocation, old, new)


def _publish_split(native_catalog, backend, durations, *, before_publish=None):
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
    if before_publish is not None:
        before_publish(backend, records)
    fixed = objects.at(backend.get_version())
    held = [objects.get(record) for record in records]
    result = subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], "publish-split", str(root).encode().hex(),
         identity, subject, runner.runtime_manifest().encode().hex()],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return objects, fixed, runner, records, held


def _root_journal(root, catalog, identity):
    journal = next(item.root_journal for item in catalog.databases() if item.database_id == identity)
    return root / ".gyldan" / journal


def _displace_working_set(root, journal, unit):
    files = journal.parent
    stem = f"{journal.stem}.u{unit.replace('-', '')}"
    derived = tuple(files.glob(f"{stem}.w*.gyldan"))
    assert any(path.name.endswith(".root.gyldan") for path in derived)
    detached_directory = root / f"prior-working-set-{unit}"
    detached_directory.mkdir()
    for path in derived:
        detached = detached_directory / path.name
        path.rename(detached)
        # Windows fixture teardown needs writable attributes on sealed segments
        # after the files move out of the catalog.
        detached.chmod(S_IWRITE)
    return files, f"{stem}.w*.root.gyldan"


def _predicate(property_name, value):
    return Condition.leaf(
        property_name, Predicate.equals(PropertyValue(value, PropertyType.NUMBER)),
    )


def _follow_related(backend, source):
    outward = Follow(Ids((source,)), (Step("related"),))
    return evaluate(backend, Selection((Rule("outward", outward),)))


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
        condition = _predicate("whole_minutes", 2)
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

        fail_conversion(objects.get)
        fail_conversion(lambda source: _follow_related(backend, source))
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

    files, working_root = _displace_working_set(root, _root_journal(root, catalog, identity), publisher)

    with catalog.open(database_id=identity) as reopened:
        backend = reopened.get_handle()
        assert tuple(files.glob(working_root))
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


def test_native_runtime_refusals_precede_implicit_writer_admission(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as storage:
        backend = storage.get_handle()
        _, _, runner, (record,), _ = _publish_split(native_catalog, backend, (125,))
        manifest = json.loads(runner.runtime_manifest())
        different_runtime = {**manifest, "python_version": manifest["python_version"] + ".1"}
        digest = manifest["environment_digest"]
        different_dependency = {
            **manifest, "environment_digest": ("1" if digest[0] == "0" else "0") + digest[1:],
        }
        cases = (
            ("{}", "migration_runtime_mismatch"),
            (canonical_json(different_runtime).decode(), "migration_runtime_mismatch"),
            (canonical_json(different_dependency).decode(), "migration_dependency_changed"),
        )
        journal = _root_journal(root, catalog, identity)
        committed = backend.get_version()
        observed = []

        def read_with_manifest(supplied, reason, attempt):
            def attest():
                observed.append(backend.transaction_info())
                with pytest.raises(NotAllowed, match="migration_transaction_control"):
                    backend.start_transaction()
                return supplied

            runner.runtime_manifest = attest
            previous_bytes = journal.read_bytes()
            observed.clear()
            with pytest.raises(NotAllowed, match=reason):
                backend.record(record)
            assert observed and all(info == attempt for info in observed)
            assert backend.transaction_info() == attempt
            assert journal.read_bytes() == previous_bytes

        for supplied, reason in cases:
            read_with_manifest(supplied, reason, None)
        assert backend.get_version() == committed

        with backend.transaction():
            backend.set_store_property("attestation_control", PropertyValue("kept", PropertyType.STRING))
            attempt = backend.transaction_info()
            for supplied, reason in cases:
                read_with_manifest(supplied, reason, attempt)
        assert backend.get_store_property("attestation_control").value == "kept"
        assert not runner.records


def test_native_validation_failures_preserve_context_and_original_cause(native_catalog):
    root, identity, _, _ = native_catalog
    with Catalog(root).open(database_id=identity) as storage:
        backend = storage.get_handle()
        _, _, _, (missing, invalid), _ = _publish_split(native_catalog, backend, (-2, -3))
        subject = backend.get_concept("NativeSplitRun")
        migration = subject.get_property("migration_head").value
        receiver = backend.get_id()
        committed = backend.get_version()

        def refusal(record, phase, property_name, reason):
            with pytest.raises(MigrationFailed) as result:
                backend.record(record)
            error = result.value
            assert (error.migration_uuid, error.handle_uuid, error.record_uuid) == (
                migration, receiver, record,
            )
            assert (error.phase, error.property, error.key, error.reason) == (
                phase, property_name, QueryKey(None), reason,
            )
            return error

        missing_error = refusal(missing, "validate", "remaining_seconds", "required_property_missing")
        assert missing_error.__cause__ is None
        assert backend.transaction_info() is None
        assert backend.get_version() == committed

        with backend.transaction():
            backend.set_store_property("validation_control", PropertyValue("kept", PropertyType.STRING))
            attempt = backend.transaction_info()
            invalid_error = refusal(invalid, "execute", "whole_minutes", "validator_failed")
            assert isinstance(invalid_error.__cause__, NotAcceptable)
            assert invalid_error.__cause__.reason == "validator_failed"
            assert backend.transaction_info() == attempt
        assert backend.get_store_property("validation_control").value == "kept"


def test_native_relationship_and_predicate_propagate_invalid_migration(native_catalog):
    root, identity, _, _ = native_catalog
    with Catalog(root).open(database_id=identity) as storage:
        backend = storage.get_handle()
        _, fixed, runner, (record,), _ = _publish_split(native_catalog, backend, (125,))
        assert not _follow_related(backend.at(fixed.get_version()), record).records
        subject = backend.get_concept("NativeSplitRun").get_instance_id()
        committed = backend.get_version()
        invoked = []

        def invalid(invocation, old, new):
            invoked.append(invocation.record)
            raise NotAcceptable("invalid_migration")

        runner.invoke = invalid
        for read in (
            lambda: backend.record(record),
            lambda: list(backend.find(subject, _predicate("whole_minutes", 2))),
            lambda: _follow_related(backend, record),
        ):
            with pytest.raises(NotAcceptable, match="invalid_migration") as refusal:
                read()
            assert refusal.value.reason == "invalid_migration"
            assert backend.transaction_info() is None
            assert backend.get_version() == committed
        assert invoked == [record, record, record]


def test_native_overlay_preserves_current_edits_and_uses_its_exact_old_source(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as storage:
        backend = storage.get_handle()
        old_overlay = old_source = None

        def override_before_cutover(parent, records):
            nonlocal old_overlay, old_source
            old_overlay = parent.create_handle(HandleEnum.OVERLAY)
            with old_overlay.transaction():
                old_overlay.set(records[2], "duration_seconds", 245)
            old_source = old_overlay.get_version()

        _, fixed, parent_runner, records, _ = _publish_split(
            native_catalog, backend, (125, 185, 90), before_publish=override_before_cutover,
        )
        assigned, removed, overridden = records
        source_version = fixed.get_version()
        for record, duration in zip(records, (125, 185, 90), strict=True):
            assert backend.record(record)["properties"]["whole_minutes"] == duration // 60
        for (invocation, old_duration), duration in zip(
            parent_runner.captures, (125, 185, 90), strict=True,
        ):
            assert invocation.handle == backend.get_id()
            assert invocation.source_capture.version == invocation.source_schema.anchor == source_version
            assert invocation.source_capture.transaction_uuid is None
            assert old_duration == duration
        backend.commit()

        old_runner = RecordingRunner(old_overlay)
        configure_runner(ObjectHandle(old_overlay), old_runner)
        assert old_overlay.get_version() != old_source
        assert old_overlay.record(overridden)["properties"]["whole_minutes"] == 4
        (old_invocation, old_duration), = old_runner.captures
        assert old_invocation.handle == old_overlay.get_id()
        assert old_invocation.source_capture.version == old_invocation.source_schema.anchor == old_source
        assert old_invocation.source_capture.transaction_uuid is None
        assert old_duration == 245
        old_overlay.rollback()

        overlay = backend.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        overlay_runner = RecordingRunner(overlay)
        configure_runner(ObjectHandle(overlay), overlay_runner)
        assert overlay.record(assigned)["properties"]["whole_minutes"] == 2
        assert overlay.record(removed)["properties"]["whole_minutes"] == 3
        assert overlay.transaction_info() is None
        with overlay.transaction():
            overlay.set(assigned, "whole_minutes", 99)
            overlay.get_instance(removed).remove_property("whole_minutes")
        with backend.transaction():
            backend.set(assigned, "title", "parent title changed")
        expected = overlay.get_version()
        subject = backend.get_concept("NativeSplitRun").get_instance_id()

        def assert_current_edits(receiver):
            assert receiver.get_version() == expected
            values = receiver.record(assigned)["properties"]
            assert values["whole_minutes"] == 99
            assert values["title"] == "parent title changed"
            assert values["remaining_seconds"] == 5
            tombstone = receiver.record(removed)["properties"]
            assert "whole_minutes" not in tombstone
            assert tombstone["remaining_seconds"] == 5
            assert [item.get_instance_id() for item in receiver.find(
                subject, _predicate("whole_minutes", 99),
            )] == [assigned]
            assert receiver.transaction_info() is None
            assert receiver.get_version() == expected

        assert_current_edits(overlay)
        assert not overlay_runner.records

    def reopened_overlay(storage):
        return next(item for item in storage.get_handle().iterator() if item.get_id() == overlay_id)

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_current_edits(reopened_overlay(reopened))

    files, working_root = _displace_working_set(root, _root_journal(root, catalog, identity), overlay_id)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        overlay = reopened_overlay(rebuilt)
        assert tuple(files.glob(working_root))
        assert_current_edits(overlay)
