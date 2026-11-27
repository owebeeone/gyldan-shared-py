"""Exercise live migration lifecycle through the installed Shared binding."""

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from stat import S_IWRITE
from threading import Event

import pytest
from gyldan import ObjectHandle, instance_id, query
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
    _publish_native_transition(native_catalog, subject, runner, "publish-split")
    return objects, fixed, runner, records, held


def _publish_native_transition(native_catalog, subject, runner, command):
    root, identity, _, _ = native_catalog
    result = subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], command, str(root).encode().hex(),
         identity, subject, runner.runtime_manifest().encode().hex()],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _root_journal(root, catalog, identity):
    journal = next(item.root_journal for item in catalog.databases() if item.database_id == identity)
    return root / ".gyldan" / journal


def test_ordered_query_materializes_all_keys_in_callers_transaction(native_catalog):
    root, identity, _, _ = native_catalog
    with Catalog(root).open(database_id=identity) as storage:
        backend = storage.get_handle()
        objects, fixed, runner, records, _ = _publish_split(
            native_catalog, backend, (125, 115, 185)
        )
        historical = query(fixed.get_class("NativeSplitRun"))
        current = query(objects.get_class("NativeSplitRun"))
        backend.start_transaction()
        attempt = backend.transaction_info().attempt
        first = current.order_by(current.remaining_seconds.desc()).first()
        assert instance_id(first) == records[1]
        assert set(runner.records) == set(records)
        assert backend.transaction_info().attempt == attempt
        backend.rollback()
        subject = backend.get_concept("NativeSplitRun")
        transition = backend.get_instance(subject.get_property("migration_head").value)
        target = transition.get_property("target_schema").value
        for record in records:
            with pytest.raises(NotThere):
                backend.get_keyed_property("migration_applied", f"{record}/{target}")
        assert [instance_id(record) for record in
                historical.order_by(historical.duration_seconds.asc())] == [
                    records[1], records[0], records[2],
                ]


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


def test_native_late_nested_overlay_replays_exact_inherited_binding(native_catalog):
    root_path, identity, _, _ = native_catalog
    catalog = Catalog(root_path)
    with catalog.open(database_id=identity) as storage:
        root = storage.get_handle()
        parent = parent_source = record = derived = None

        def before_cutover(publisher, records):
            nonlocal parent, parent_source, record, derived
            parent = publisher.create_handle(HandleEnum.OVERLAY)
            with parent.transaction():
                derived = parent.define_concept("OverlayOnlyDerived", extends=("NativeSplitRun",))
                record = parent.create_record("OverlayOnlyDerived", {
                    "title": "child only", "duration_seconds": 245,
                })
                parent.set(records[0], "title", "parent before cutover")
            parent_source = parent.get_version()

        _, _, root_runner, (dependency,), _ = _publish_split(
            native_catalog, root, (125,), before_publish=before_cutover,
        )
        parent_id = parent.get_id()
        parent_runner = RecordingRunner(parent)
        configure_runner(ObjectHandle(parent), parent_runner)
        with parent.transaction():
            parent.set(dependency, "title", "parent after cutover")
        transition_id = root.get_concept("NativeSplitRun").get_property("migration_head").value
        transition = root.get_instance(transition_id)
        binding_id = transition.get_keyed_property("bindings", parent_id).value
        binding = root.get_instance(binding_id)
        target = binding.get_property("target_schema").value
        receipt_key = f"{record}/{target}"

        child = parent.create_handle(HandleEnum.OVERLAY)
        child_id = child.get_id()
        child_birth = child.get_version()
        parent_calls = tuple(parent_runner.records)
        parent_version = parent.get_version()
        root_version = root.get_version()
        runner = RecordingRunner(child)
        configure_runner(ObjectHandle(child), runner)
        invoke = runner.invoke
        titles = []

        def convert(invocation, old, new):
            invoke(invocation, old, new)
            title = old.reference(dependency).get("title").value
            titles.append(title)
            if title == "parent after cutover":
                new.set("whole_minutes", PropertyValue(99, PropertyType.NUMBER))

        runner.invoke = convert
        expected = child.record(record)
        assert expected["properties"]["whole_minutes"] == 4
        assert expected["properties"]["remaining_seconds"] == 5
        assert child.get_instance(record).get_concept_id() == derived
        assert titles == ["parent before cutover"]
        (invocation, duration), = runner.captures
        assert duration == 245
        assert invocation.handle == child_id
        assert invocation.source_capture.version.layers == child_birth.layers[:1] + parent_source.layers
        assert invocation.source_capture.transaction_uuid is None
        parent_fixed = parent.at(parent_source)
        assert parent_fixed.record(record)["properties"]["duration_seconds"] == 245
        assert parent_fixed.record(dependency)["properties"]["title"] == "parent before cutover"
        assert child.transaction_info().attempt == invocation.transaction
        receipt = child.get_keyed_property("migration_applied", receipt_key).value
        receipt_instance = child.get_instance(receipt)
        receipt_record = child.record(receipt)
        assert receipt_instance.get_property("owner_uuid").value == child_id
        assert receipt_instance.get_property("record_uuid").value == record
        assert receipt_instance.get_property("concept").value == derived
        assert receipt_instance.get_property("target_schema").value == target
        assert receipt_instance.get_property("source_schema") == binding.get_property("source_schema")
        assert json.loads(receipt_instance.get_property("path").value) == [transition_id]
        assert json.loads(receipt_instance.get_property("source_version").value) == [
            [layer.handle_uuid, str(layer.change_number)]
            for layer in invocation.source_capture.version.layers
        ]
        child.commit()
        configure_runner(ObjectHandle(child), None)
        assert not root_runner.records
        assert tuple(parent_runner.records) == parent_calls
        assert root.get_version() == root_version
        assert parent.get_version() == parent_version
        assert root.transaction_info() is parent.transaction_info() is None
        for ancestor in (root, parent):
            with pytest.raises(NotThere):
                ancestor.get_keyed_property("migration_applied", receipt_key)
        with parent.transaction():
            parent.set(dependency, "title", "later ordinary parent title")
        child_version = child.get_version()

        def assert_child(receiver):
            assert receiver.get_version() == child_version
            assert receiver.record(record) == expected
            assert receiver.get_instance(record).get_concept_id() == derived
            assert receiver.record(dependency)["properties"]["title"] == "later ordinary parent title"
            assert receiver.get_keyed_property("migration_applied", receipt_key).value == receipt
            assert receiver.record(receipt) == receipt_record
            assert receiver.transaction_info() is None

        assert_child(child)

    def reopened_child(storage):
        publisher = storage.get_handle()
        ancestor = next(item for item in publisher.iterator() if item.get_id() == parent_id)
        return next(item for item in ancestor.iterator() if item.get_id() == child_id)

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_child(reopened_child(reopened))
    files, working_root = _displace_working_set(
        root_path, _root_journal(root_path, catalog, identity), child_id,
    )
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_child(reopened_child(rebuilt))
        assert tuple(files.glob(working_root))


def test_native_target_reference_uses_captured_untouched_fields(native_catalog):
    root_path, identity, _, _ = native_catalog
    with Catalog(root_path).open(database_id=identity) as storage:
        root = storage.get_handle()
        overlay = fixed = None

        def before_cutover(publisher, records):
            nonlocal overlay, fixed
            with publisher.transaction():
                subject = publisher.get_concept("NativeSplitRun")
                labels = subject.define_property("labels", PropertyType.STRING, False)
                publisher.get_instance(labels).set_property("shape", PropertyValue("map", PropertyType.STRING))
                peer = publisher.get_instance(records[1])
                peer.set_keyed_property("labels", "removed", PropertyValue("old entry", PropertyType.STRING))
                peer.set_keyed_property("labels", "kept", PropertyValue("same entry", PropertyType.STRING))
            overlay = publisher.create_handle(HandleEnum.OVERLAY)
            with overlay.transaction():
                overlay.set(records[1], "duration_seconds", 246)
            fixed = overlay.at(overlay.get_version())

        _, _, _, (dependent, peer), _ = _publish_split(
            native_catalog, root, (125, 185), before_publish=before_cutover,
        )
        current_title = "current target title"
        with root.transaction():
            root.set(peer, "title", current_title)
            instance = root.get_instance(peer)
            instance.remove_keyed_property("labels", "removed")
            instance.set_keyed_property("labels", "added", PropertyValue("new entry", PropertyType.STRING))

        runner = RecordingRunner(overlay)
        configure_runner(ObjectHandle(overlay), runner)
        observations = []
        converted = []

        def convert(invocation, old, new):
            converted.append(invocation.record)
            if invocation.record == dependent:
                source = old.reference(peer)
                target = new.reference(peer)
                title = target.get("title").value
                observations.append((
                    source.get("title").value, title,
                    set(target.keys("labels")), target.get("labels", QueryKey("removed")),
                    target.get("labels", QueryKey("added")),
                ))
                minutes = len(title)
            else:
                minutes = old.get("duration_seconds").value // 60
            new.set("whole_minutes", PropertyValue(minutes, PropertyType.NUMBER))
            new.set("remaining_seconds", PropertyValue(0, PropertyType.NUMBER))

        runner.invoke = convert
        subject = root.get_concept("NativeSplitRun").get_instance_id()
        for accepted in (False, True):
            overlay.start_transaction()
            attempt = overlay.transaction_info()
            observations.clear()
            converted.clear()
            rows = iter(overlay.find(subject, _predicate("whole_minutes", len(current_title))))
            if accepted:
                peer_values = overlay.record(peer)["properties"]
                assert peer_values["whole_minutes"] == 4
                assert peer_values["title"] == current_title
            assert [item.get_instance_id() for item in rows] == [dependent]
            assert overlay.record(dependent)["properties"]["whole_minutes"] == len(current_title)
            assert observations == [
                (
                    "185 seconds", current_title, {QueryKey("added"), QueryKey("kept")},
                    None, PropertyValue("new entry", PropertyType.STRING),
                ),
            ]
            assert sorted(converted) == sorted((dependent, peer))
            assert overlay.transaction_info() == attempt
            fixed_peer = fixed.get_instance(peer)
            assert fixed_peer.get_property("title").value == "185 seconds"
            assert fixed_peer.get_property("duration_seconds").value == 246
            assert fixed_peer.get_keyed_property("labels", "removed").value == "old entry"
            with pytest.raises(NotThere):
                fixed_peer.get_keyed_property("labels", "added")
            overlay.rollback()
            assert overlay.transaction_info() is None


def test_native_nested_overlay_composes_a_two_edge_path_after_local_edit(native_catalog):
    root_path, identity, _, _ = native_catalog
    catalog = Catalog(root_path)
    with catalog.open(database_id=identity) as storage:
        root = storage.get_handle()
        parent = None

        def before_cutover(publisher, records):
            nonlocal parent
            parent = publisher.create_handle(HandleEnum.OVERLAY)
            with parent.transaction():
                parent.set(records[0], "duration_seconds", 245)

        _, _, root_runner, (prefix, old), _ = _publish_split(
            native_catalog, root, (125, 185), before_publish=before_cutover,
        )
        parent_id = parent.get_id()
        parent_runner = RecordingRunner(parent)
        configure_runner(ObjectHandle(parent), parent_runner)
        assert parent.record(prefix)["properties"]["whole_minutes"] == 4
        parent.commit()

        subject = root.get_concept("NativeSplitRun")
        a_to_b = subject.get_property("migration_head").value
        first_transition = root.get_instance(a_to_b)
        parent_binding = first_transition.get_keyed_property("bindings", parent_id).value
        parent_target = root.get_instance(parent_binding).get_property("target_schema").value
        first_key = f"{prefix}/{parent_target}"
        parent_receipt = parent.get_keyed_property("migration_applied", first_key).value

        child = parent.create_handle(HandleEnum.OVERLAY)
        child_id = child.get_id()
        with child.transaction():
            child.set(prefix, "whole_minutes", 8)
        with pytest.raises(NotThere):
            child.get_keyed_property("migration_applied", first_key)
        assert parent.get_keyed_property("migration_applied", first_key).value == parent_receipt
        intermediate = child.at(child.get_version())
        assert intermediate.record(prefix)["properties"]["whole_minutes"] == 8

        runner = PythonMigrationRunner()
        configure_runner(ObjectHandle(child), runner)
        b_to_c = _publish_native_transition(
            native_catalog, subject.get_instance_id(), runner, "publish-combine",
        )
        second_transition = root.get_instance(b_to_c)
        assert second_transition.get_keyed_property("depends_on", a_to_b).value == a_to_b
        child_binding = second_transition.get_keyed_property("bindings", child_id).value
        target = root.get_instance(child_binding).get_property("target_schema").value
        invoke = runner.invoke
        calls = []

        def convert(invocation, source, result):
            assert child.transaction_info().attempt == invocation.transaction
            calls.append((invocation.record, invocation.migration))
            return invoke(invocation, source, result)

        runner.invoke = convert
        expected_calls = [(prefix, b_to_c), (old, a_to_b), (old, b_to_c)]
        values = {prefix: 485, old: 185}
        routes = {prefix: [b_to_c], old: [a_to_b, b_to_c]}

        def expect_converted():
            receipts = {}
            for identity, total in values.items():
                assert child.record(identity)["properties"]["total_seconds"] == total
                key = f"{identity}/{target}"
                receipt = child.get_keyed_property("migration_applied", key).value
                properties = child.record(receipt)["properties"]
                assert properties["owner_uuid"] == child_id
                assert properties["record_uuid"] == identity
                assert json.loads(properties["path"]) == routes[identity]
                receipts[key] = receipt
            assert calls == expected_calls
            return receipts

        rolled_back = expect_converted()
        child.rollback()
        for key in rolled_back:
            with pytest.raises(NotThere):
                child.get_keyed_property("migration_applied", key)
        assert child.transaction_info() is None

        calls.clear()
        committed = expect_converted()
        assert committed.keys() == rolled_back.keys()
        assert set(committed.values()).isdisjoint(rolled_back.values())
        child.commit()
        assert parent.transaction_info() is root.transaction_info() is None
        assert parent_runner.records == [prefix]
        assert not root_runner.records
        assert intermediate.record(prefix)["properties"]["whole_minutes"] == 8

    files, working_root = _displace_working_set(
        root_path, _root_journal(root_path, catalog, identity), child_id,
    )
    with catalog.open(database_id=identity) as rebuilt:
        root = rebuilt.get_handle()
        parent = next(item for item in root.iterator() if item.get_id() == parent_id)
        child = next(item for item in parent.iterator() if item.get_id() == child_id)
        assert tuple(files.glob(working_root))
        assert {record: child.record(record)["properties"]["total_seconds"] for record in values} == values
        assert {key: child.get_keyed_property("migration_applied", key).value for key in committed} == committed
        assert child.transaction_info() is None


def test_native_earlier_target_reference_excludes_later_ordinary_state(native_catalog):
    path, identity, _, _ = native_catalog
    with Catalog(path).open(database_id=identity) as storage:
        root = storage.get_handle()
        config = None

        def before_cutover(publisher, records):
            nonlocal config
            with publisher.transaction():
                publisher.define_concept("MigrationTimingConfig", {"title": "string"})
                config = publisher.create_record("MigrationTimingConfig", {"title": "early"})
                publisher.set(records[1], "title", "peer early")

        _, _, runner, (dependent, peer), _ = _publish_split(
            native_catalog, root, (125, 185), before_publish=before_cutover,
        )
        subject = root.get_concept("NativeSplitRun")
        first = subject.get_property("migration_head").value
        earlier = root.at(root.get_version())
        second = _publish_native_transition(
            native_catalog, subject.get_instance_id(), runner, "publish-combine",
        )
        with root.transaction():
            root.set(config, "title", "much later")
            future = root.create_record("MigrationTimingConfig", {"title": "born after both edges"})

        observed = []

        def convert(invocation, old, new):
            if invocation.migration == first:
                minutes = old.get("duration_seconds").value // 60
                if invocation.record == dependent:
                    target_title = new.reference(config).get("title").value
                    try:
                        future_title = new.reference(future).get("title").value
                    except NotAcceptable as error:
                        assert error.reason == "migration_dependency_missing"
                        future_title = None
                    observed.append((
                        old.reference(config).get("title").value, target_title,
                        new.reference(peer).get("title").value, future_title,
                    ))
                    minutes = len(target_title)
                new.set("whole_minutes", PropertyValue(minutes, PropertyType.NUMBER))
                new.set("remaining_seconds", PropertyValue(0, PropertyType.NUMBER))
            else:
                assert invocation.migration == second
                if invocation.record == dependent:
                    observed.append((
                        new.reference(config).get("title").value,
                        new.reference(future).get("title").value,
                    ))
                total = old.get("whole_minutes").value * 60 + old.get("remaining_seconds").value
                new.set("total_seconds", PropertyValue(total, PropertyType.NUMBER))

        runner.invoke = convert
        root.start_transaction()
        attempt = root.transaction_info()
        members = [item.get_instance_id() for item in root.find(
            subject.get_instance_id(), _predicate("total_seconds", 300),
        )]
        total = root.record(dependent)["properties"]["total_seconds"]
        assert root.transaction_info() == attempt
        assert earlier.record(config)["properties"]["title"] == "early"
        with pytest.raises(NotThere):
            earlier.get_instance(future)
        assert root.record(config)["properties"]["title"] == "much later"
        assert (observed, members, total) == (
            [("early", "early", "peer early", None), ("much later", "born after both edges")],
            [dependent], 300,
        )
        root.rollback()
        assert root.transaction_info() is None


def test_native_delayed_cursor_reuses_accepted_intermediate_output(native_catalog):
    path, identity, _, _ = native_catalog
    with Catalog(path).open(database_id=identity) as storage:
        root = storage.get_handle()
        _, fixed, runner, (dependent, peer), _ = _publish_split(native_catalog, root, (125, 185))
        subject = root.get_concept("NativeSplitRun")
        first = subject.get_property("migration_head").value
        second = _publish_native_transition(
            native_catalog, subject.get_instance_id(), runner, "publish-combine",
        )
        target = root.get_instance(second).get_property("target_schema").value
        calls = []
        external = 7

        def convert(invocation, old, new):
            assert root.transaction_info().attempt == invocation.transaction == attempt.attempt
            calls.append((invocation.record, invocation.migration, invocation.source_capture))
            if invocation.migration == first:
                minutes = (
                    external if invocation.record == peer
                    else new.reference(peer).get("whole_minutes").value
                )
                new.set("whole_minutes", PropertyValue(minutes, PropertyType.NUMBER))
                remainder = int(invocation.record == dependent)
                new.set("remaining_seconds", PropertyValue(remainder, PropertyType.NUMBER))
            else:
                assert invocation.migration == second
                total = old.get("whole_minutes").value * 60 + old.get("remaining_seconds").value
                new.set("total_seconds", PropertyValue(total, PropertyType.NUMBER))

        runner.invoke = convert
        root.start_transaction()
        attempt = root.transaction_info()
        delayed = iter(root.find(subject.get_instance_id(), _predicate("total_seconds", 421)))
        assert root.record(peer)["properties"]["total_seconds"] == 420
        external = 8
        members = [row.get_instance_id() for row in delayed]
        total = root.record(dependent)["properties"]["total_seconds"]
        assert root.record(peer)["properties"]["total_seconds"] == 420
        assert root.transaction_info() == attempt
        receipts = {
            f"{record}/{target}": root.get_keyed_property("migration_applied", f"{record}/{target}").value
            for record in (dependent, peer)
        }
        root.rollback()
        assert root.transaction_info() is None
        for key, receipt in receipts.items():
            with pytest.raises(NotThere):
                root.get_keyed_property("migration_applied", key)
            with pytest.raises(NotThere):
                root.get_instance(receipt)
        assert (members, total, [(record, edge) for record, edge, _ in calls]) == (
            [dependent], 421, [(peer, first), (peer, second), (dependent, first), (dependent, second)],
        )
        peer_source, dependent_source = [source for _, edge, source in calls if edge == first]
        assert peer_source == dependent_source
        assert peer_source.version == fixed.get_version()
        assert peer_source.transaction_uuid is None
        assert fixed.get(peer).duration_seconds == 185


def test_native_ancestor_receipt_requires_unchanged_earlier_reference_input(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        root = storage.get_handle()
        child = control = None

        def before_cutover(publisher, records):
            nonlocal child, control
            child = publisher.create_handle(HandleEnum.OVERLAY)
            control = publisher.create_handle(HandleEnum.OVERLAY)
            with child.transaction():
                child.set(records[1], "title", "overlay old source")

        _, _, root_runner, (record, dependency), _ = _publish_split(
            native_catalog, root, (125, 185), before_publish=before_cutover,
        )
        child_id = child.get_id()
        root_id = root.get_id()
        transition_id = root.get_concept("NativeSplitRun").get_property("migration_head").value
        transition = root.get_instance(transition_id)

        def receipt_key(owner_id):
            binding = transition.get_keyed_property("bindings", owner_id).value
            target_schema = root.get_instance(binding).get_property("target_schema").value
            return f"{record}/{target_schema}"

        child_key = receipt_key(child_id)
        control_key = receipt_key(control.get_id())
        root_key = receipt_key(root_id)

        def monitor(runner):
            invoke = runner.invoke
            observed = []

            def convert(invocation, old, new):
                invoke(invocation, old, new)
                if invocation.record == record:
                    title = old.reference(dependency).get("title").value
                    observed.append(title)
                    if title == "overlay old source":
                        new.set("whole_minutes", PropertyValue(70, PropertyType.NUMBER))

            runner.invoke = convert
            return observed

        child_runner = RecordingRunner(child)
        configure_runner(ObjectHandle(child), child_runner)
        child_titles = monitor(child_runner)
        root_titles = monitor(root_runner)

        assert child.record(record)["properties"]["whole_minutes"] == 70
        assert child_titles == ["overlay old source"]
        discarded = child.get_keyed_property("migration_applied", child_key).value
        assert root.transaction_info() is None
        assert not root_titles
        child.rollback()
        assert child.transaction_info() is None
        with pytest.raises(NotThere):
            child.get_keyed_property("migration_applied", child_key)

        assert root.record(record)["properties"]["whole_minutes"] == 2
        assert root_titles == ["185 seconds"]
        root.commit()
        parent_receipt = root.get_keyed_property("migration_applied", root_key).value
        root_version = root.get_version()

        control_runner = RecordingRunner(control)
        configure_runner(ObjectHandle(control), control_runner)
        assert control.record(record)["properties"]["whole_minutes"] == 2
        assert control.transaction_info() is None
        assert not control_runner.records
        with control.transaction():
            control.set(dependency, "title", "target-only control")
        assert control.record(record)["properties"]["whole_minutes"] == 2
        assert control.transaction_info() is None
        assert record not in control_runner.records
        with pytest.raises(NotThere):
            control.get_keyed_property("migration_applied", control_key)

        expected = child.record(record)
        assert expected["properties"]["whole_minutes"] == 70
        assert child_titles == ["overlay old source", "overlay old source"]
        assert child.transaction_info() is not None
        accepted = child.get_keyed_property("migration_applied", child_key).value
        assert accepted != discarded
        receipt = child.record(accepted)
        assert receipt["properties"]["owner_uuid"] == child_id
        assert receipt["properties"]["record_uuid"] == record
        assert json.loads(receipt["properties"]["path"]) == [transition_id]

        def dependency_title_evidence(owner, applied):
            reads = json.loads(owner.get_instance(applied).get_property("read_set").value)
            row, = [
                evidence for evidence in reads
                if evidence["record"] == dependency and evidence["property"] == "title"
                and evidence["kind"] == "slot" and evidence["side"] == "source"
            ]
            assert row["handle"] == owner.get_id()
            assert row["step"] == transition_id
            return row["digest"]

        assert dependency_title_evidence(child, accepted) != dependency_title_evidence(root, parent_receipt)
        child.commit()
        assert root.get_version() == root_version
        assert root.get_keyed_property("migration_applied", root_key).value == parent_receipt
        configure_runner(ObjectHandle(child), None)

        def assert_child(receiver):
            assert receiver.record(record) == expected
            assert receiver.get_keyed_property("migration_applied", child_key).value == accepted
            assert receiver.record(accepted) == receipt
            with pytest.raises(NotThere):
                receiver.get_instance(discarded)
            assert receiver.transaction_info() is None

        assert_child(child)

    def reopen_child(storage):
        return next(item for item in storage.get_handle().iterator() if item.get_id() == child_id)

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_child(reopen_child(reopened))
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), child_id)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_child(reopen_child(rebuilt))
        assert tuple(files.glob(working_root))
