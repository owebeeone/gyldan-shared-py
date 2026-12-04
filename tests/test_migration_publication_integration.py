"""Guarded publication through the installed Shared provider and public Python API."""

import json
import subprocess
import sys
from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pytest
from gyldan import ObjectHandle, concept, concept_property, current, instance_id
from gyldan.migrations import (
    PythonMigrationRunner, check_migrations, configure_runner, install, prepare_schema_change,
    stage_schema_change,
)
from gyldan_core import (
    HandleEnum, NotAcceptable, NotAllowed, NotThere, PropertyType, PropertyValue, SchemaChanged,
    TransactionStatus,
)
from gyldan_core.migrations import MigrationMode, MigrationOutcome, canonical_json, migration_callback
from gyldan_shared import Catalog

from test_migration_live_binding import _displace_working_set, _root_journal
from test_migration_preflight_integration import OldRun, OldTask, SPLIT_SOURCE, SplitRun, TightenedTask


class DiscardPublication(Exception):
    pass


class AttestingRunner(PythonMigrationRunner):
    def __init__(self, backend):
        super().__init__()
        self.backend = backend
        self.attempts = []
        self.manifest_override = None

    def runtime_manifest(self):
        info = self.backend.transaction_info()
        if info is not None:
            self.attempts.append(info.attempt)
        return self.manifest_override or super().runtime_manifest()


@concept(name="MigrationRun")
class SplitRunWithMode:
    title: str
    whole_minutes: int = concept_property(required=True)
    remaining_seconds: int = concept_property(required=True)
    execution_mode: str


@concept(name="MigrationRun")
class RunWithNote:
    title: str
    duration_seconds: int
    note: str


@concept(name="ProbeTask")
class ProbeTask:
    caption: str


@concept(name="CleanupPeer")
class CleanupPeer:
    topic: str


@concept(name="CleanupPeer")
class CleanupPeerWithMemo:
    topic: str
    memo: str


def _run_records(storage, *durations):
    backend = storage.get_handle("root")
    handle = ObjectHandle(backend)
    runner = AttestingRunner(backend)
    configure_runner(handle, runner)
    with handle.transaction():
        install(handle)
        handle.define(OldRun)
    with handle.transaction():
        records = tuple(handle.create(
            "MigrationRun", title=f"{duration} seconds", duration_seconds=duration,
        ) for duration in durations)
    return backend, handle, runner, records


def _prepare_split(handle, source):
    return prepare_schema_change(handle, {
        "name": "split_duration",
        "definition": SplitRun,
        "migrator": {"source": source, "class_name": "SplitDuration"},
    })


def _split_proposal(handle, source=SPLIT_SOURCE):
    before = handle.get_version()
    prepared = _prepare_split(handle, source)
    report = check_migrations(prepared)
    assert report.complete and report.eligible and report.token is not None
    assert report.blocking_count == 0
    assert handle.get_version() == before
    return prepared, report.token


def _head(backend, name="MigrationRun"):
    return backend.get_concept(name).get_property("migration_head").value


def _receipt(backend, record, target):
    return backend.get_keyed_property("migration_applied", f"{record}/{target}").value


def _encoded_version(version):
    return version.to_text()


def _publish_identity(backend, handle, concept_name, declaration, record):
    prepared = prepare_schema_change(handle, {
        "name": f"extend_{concept_name.lower()}",
        "definition": declaration,
    })
    report = check_migrations(prepared)
    assert report.eligible and report.token is not None
    with handle.transaction() as transaction:
        stage_schema_change(transaction, prepared, report.token)
        backend.get_instance(record)
    head = _head(backend, concept_name)
    target = backend.get_instance(head).get_property("target_schema").value
    return head, target


def _set_parent(backend, child, parent):
    backend.get_instance(child).set_keyed_property(
        "extends", parent, PropertyValue(parent, PropertyType.CONCEPT_INSTANCE),
    )


def test_public_field_split_is_atomic_across_aliases_rollback_and_replay(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        backend, handle, runner, (held, unconverted) = _run_records(storage, 125, 185)
        accepted = instance_id(held)
        abandoned = instance_id(unconverted)
        publisher = backend.get_id()
        concept_id = backend.get_concept("MigrationRun").get_instance_id()
        initial = handle.get_version()
        fixed = handle.at(initial)
        committed_view = current(held)
        preparing_alias = ObjectHandle(storage.get_handle("root"))
        configure_runner(preparing_alias, runner)
        prepared, token = _split_proposal(preparing_alias)
        manifest = json.loads(runner.runtime_manifest())
        manifest["environment_digest"] = (
            "0" * 64 if manifest["environment_digest"] != "0" * 64 else "1" * 64
        )

        with pytest.raises(DiscardPublication), handle.transaction() as rollback:
            stage_schema_change(rollback, prepared, token)
            assert runner.attempts and set(runner.attempts) == {rollback.attempt}
            rejected_migration = _head(backend)
            rejected_target = backend.get_instance(rejected_migration).get_property("target_schema").value
            assert backend.transaction_info().attempt == rollback.attempt
            assert held.whole_minutes == 2
            assert instance_id(held) == accepted and handle.get(accepted) is held
            rejected_receipt = _receipt(backend, accepted, rejected_target)
            assert committed_view.duration_seconds == fixed.get(accepted).duration_seconds == 125
            raise DiscardPublication

        assert backend.transaction_info() is None
        assert handle.get_version() == initial
        assert held.duration_seconds == 125 and not hasattr(held, "whole_minutes")
        with pytest.raises(NotThere):
            _head(backend)
        for record in (rejected_migration, rejected_receipt):
            with pytest.raises(NotThere):
                backend.get_instance(record)

        prepared, token = _split_proposal(handle)
        try:
            with pytest.raises(NotAllowed, match="migration_dependency_changed"):
                with preparing_alias.transaction() as refused:
                    stage_schema_change(refused, prepared, token)
                    runtime_rejected = _head(backend)
                    runner.manifest_override = canonical_json(manifest).decode()
        finally:
            runner.manifest_override = None
        assert backend.transaction_info() is None
        assert handle.get_version() == initial
        with pytest.raises(NotThere):
            backend.get_instance(runtime_rejected)

        prepared, token = _split_proposal(handle)
        with catalog.open(database_id=identity, read_only=True) as observer:
            independent = observer.get_handle("root")
            with preparing_alias.transaction() as commit:
                backend.set_store_property("publication_control", PropertyValue("retained", PropertyType.STRING))
                stage_schema_change(commit, prepared, token)
                accepted_attempt = commit.attempt
                migration = _head(backend)
                transition = backend.get_instance(migration)
                source_schema = transition.get_property("source_schema").value
                target_schema = transition.get_property("target_schema").value
                assert migration != rejected_migration
                assert transition.get_property("concept").value == concept_id
                assert transition.get_property("python_source").value == SPLIT_SOURCE
                assert transition.get_property("python_class").value == "SplitDuration"
                assert transition.get_property("source_digest").value == sha256(SPLIT_SOURCE.encode()).hexdigest()
                assert backend.get_concept("MigrationRun").get_instance_id() == concept_id
                assert held.whole_minutes == 2 and held.remaining_seconds == 5
                assert handle.get(accepted) is held
                receipt = _receipt(backend, accepted, target_schema)
                assert backend.transaction_info().attempt == accepted_attempt
                assert independent.get_version() == initial
                with pytest.raises(NotThere):
                    _head(independent)
                prior_record = independent.at(initial).get_instance(accepted)
                assert prior_record.get_property("duration_seconds").value == 125
                attestations_before_commit = len(runner.attempts)

        final_attestations = runner.attempts[attestations_before_commit:]
        assert final_attestations and set(final_attestations) == {accepted_attempt}
        published = handle.get_version()
        assert published.layers[0].change_number == initial.layers[0].change_number + 1
        assert storage.transaction_outcome(publisher, accepted_attempt).status is TransactionStatus.COMMITTED
        assert backend.get_store_property("publication_control").value == "retained"
        assert backend.transaction_info() is None
        for schema, version in ((source_schema, initial), (target_schema, published)):
            stored_view = backend.get_instance(schema).get_property("view").value
            assert stored_view == _encoded_version(version)
        metadata = {
            record: backend.record(record) for record in (migration, source_schema, target_schema, receipt)
        }
        accepted_values = backend.record(accepted)
        assert backend.get_instance(abandoned).get_property("whole_minutes").value == 3
        discarded_receipt = _receipt(backend, abandoned, target_schema)
        backend.rollback()
        assert handle.get_version() == published
        assert fixed.get(abandoned).duration_seconds == 185

    def check_reopened(backend):
        assert backend.get_version() == published
        assert _head(backend) == migration
        assert backend.record(accepted) == accepted_values
        assert {record: backend.record(record) for record in metadata} == metadata
        assert _receipt(backend, accepted, target_schema) == receipt
        with pytest.raises(NotThere):
            _receipt(backend, abandoned, target_schema)
        for absent in (discarded_receipt, rejected_migration, rejected_receipt, runtime_rejected):
            with pytest.raises(NotThere):
                backend.get_instance(absent)
        before = backend.at(initial)
        assert before.get_instance(accepted).get_property("duration_seconds").value == 125
        assert before.get_instance(abandoned).get_property("duration_seconds").value == 185
        assert backend.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as reopened:
        check_reopened(reopened.get_handle("root"))
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), publisher)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        backend = rebuilt.get_handle("root")
        check_reopened(backend)
        assert tuple(files.glob(working_root))
        with pytest.raises(NotAllowed, match="migration_runner_unavailable"):
            backend.record(abandoned)
        assert backend.transaction_info() is None


def test_public_default_only_tail_keeps_the_applied_epoch_and_record_history(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        backend, handle, _, (record,) = _run_records(storage, 125)
        record_id = instance_id(record)
        prepared, token = _split_proposal(handle)
        with handle.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
            assert record.whole_minutes == 2
        migration = _head(backend)
        target = backend.get_instance(migration).get_property("target_schema").value
        receipt = _receipt(backend, record_id, target)
        last_edit = backend.last_change_number(record_id)
        split_view = handle.at(handle.get_version())

        with handle.transaction():
            definition = handle.define(SplitRunWithMode)
            definition.properties["execution_mode"].default = "batch"

        assert not hasattr(split_view.get(record_id), "execution_mode")
        assert _head(backend) == migration
        before_read = handle.get_version()
        assert record.execution_mode == "batch"
        assert record.whole_minutes == 2
        assert backend.last_change_number(record_id) == last_edit
        assert _receipt(backend, record_id, target) == receipt
        assert backend.transaction_info() is None
        assert handle.get_version() == before_read

    with catalog.open(database_id=identity, read_only=True) as storage:
        backend = storage.get_handle("root")
        assert ObjectHandle(backend).get(record_id).execution_mode == "batch"
        assert backend.last_change_number(record_id) == last_edit
        assert _receipt(backend, record_id, target) == receipt
        assert backend.transaction_info() is None


def test_public_validator_tightening_refuses_strict_and_retains_existing_overlay(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        backend = storage.get_handle("root")
        handle = ObjectHandle(backend)
        with handle.transaction():
            install(handle)
            handle.define(OldTask)
        with handle.transaction():
            estimate = handle.create("MigrationTask", title="Estimate", estimate_hours=4)
        record = instance_id(estimate)
        overlay = backend.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        overlay_objects = ObjectHandle(overlay)
        with overlay_objects.transaction():
            overlay_objects.get(record).estimate_hours = -2
        fixed = overlay.at(overlay.get_version())
        proposal = {"name": "tighten_estimate", "definition": TightenedTask}

        strict = prepare_schema_change(handle, proposal)
        blocked = check_migrations(strict)
        assert blocked.complete and not blocked.eligible and blocked.token is None
        assert blocked.blocking_count > 0
        ineligible = backend.check_migrations(strict, None)
        before = backend.get_version()
        with pytest.raises(DiscardPublication), handle.transaction() as transaction:
            with pytest.raises(NotAllowed, match="migration_token_stale"):
                backend.stage_schema_change(transaction.attempt, strict, ineligible)
            assert backend.transaction_info().attempt == transaction.attempt
            with pytest.raises(NotThere):
                _head(backend, "MigrationTask")
            raise DiscardPublication
        assert backend.get_version() == before

        prepared = prepare_schema_change(
            handle, {**proposal, "validator_policy": "retain_existing"}
        )
        rows = []
        report = check_migrations(prepared, report=lambda row: not rows.append(row))
        assert report.complete and report.eligible and report.token is not None
        assert any(
            row.handle == overlay_id and row.record == record and row.property == "estimate_hours"
            and row.outcome is MigrationOutcome.REPAIR_REQUIRED and row.reason == "validator_failed"
            and not row.blocks_publication
            for row in rows
        )
        with handle.transaction() as transaction:
            stage_schema_change(transaction, prepared, report.token)
        assert _head(backend, "MigrationTask")
        assert estimate.estimate_hours == 4
        if backend.transaction_info() is not None:
            backend.rollback()
        assert fixed.get_instance(record).get_property("estimate_hours").value == -2
        with pytest.raises(DiscardPublication), overlay.transaction():
            item = overlay.get_instance(record)
            retained = item.get_property("estimate_hours")
            assert retained.value == -2
            with pytest.raises(NotAcceptable, match="validator_failed"):
                item.set_property("estimate_hours", PropertyValue(-3, retained.property_type))
            raise DiscardPublication
        assert overlay.transaction_info() is None


def test_publication_refuses_stale_tokens_attempts_and_causal_pending_edits(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        backend, handle, _, (record,) = _run_records(storage, 125)
        record_id = instance_id(record)
        overlay = backend.create_handle(HandleEnum.OVERLAY)
        prepared, token = _split_proposal(handle)
        other_prepared = prepare_schema_change(handle, prepared.proposal)
        assert other_prepared.proposal_digest == prepared.proposal_digest
        other_token = check_migrations(other_prepared).token
        assert other_token is not None
        incomplete = backend.check_migrations(prepared, lambda row: False)
        assert not incomplete.complete

        with pytest.raises(DiscardPublication), overlay.transaction():
            with pytest.raises(NotAllowed, match="migration_token_stale"):
                overlay.stage_schema_change(overlay.transaction_info().attempt, prepared, token)
            assert overlay.transaction_info() is not None
            raise DiscardPublication

        with catalog.open(database_id=identity) as second:
            foreign = second.get_handle("root")
            with pytest.raises(DiscardPublication), foreign.transaction():
                with pytest.raises(NotAllowed, match="migration_token_stale"):
                    foreign.stage_schema_change(foreign.transaction_info().attempt, prepared, token)
                assert foreign.transaction_info() is not None
                raise DiscardPublication

        with pytest.raises(DiscardPublication), handle.transaction() as transaction:
            attempt = transaction.attempt
            with migration_callback():
                with pytest.raises(NotAllowed, match="migration_transaction_control"):
                    backend.stage_schema_change(attempt, prepared, token)
                with pytest.raises(NotAllowed, match="migration_transaction_control"):
                    backend._core("stage_schema_change", attempt, prepared._capsule, token._capsule)
            for expected, changed, assessment in (
                (str(uuid4()), prepared, token),
                (attempt, prepared, other_token),
                (attempt, prepared, replace(token, _capsule=prepared._capsule)),
            ):
                with pytest.raises(NotAllowed, match="migration_token_stale"):
                    backend.stage_schema_change(expected, changed, assessment)
                assert backend.transaction_info().attempt == attempt
            with pytest.raises(NotAllowed, match="migration_scan_incomplete"):
                backend.stage_schema_change(attempt, prepared, incomplete)

            record.title = "pending captured input"
            with pytest.raises(NotAllowed, match="migration_token_stale"):
                stage_schema_change(transaction, prepared, token)
            assert backend.transaction_info().attempt == attempt
            assert backend.get_instance(record_id).get_property("title").value == "pending captured input"
            with pytest.raises(NotThere):
                _head(backend)
            raise DiscardPublication
        assert record.title == "125 seconds"


_REMOTE_ACTIVITY = """
import json
import sys
from gyldan_core import HandleEnum, NotThere, PropertyType, PropertyValue, WriterBusy
from gyldan_shared import Catalog

path, identity, child_id, closing_id, *operations = sys.argv[1:]
with Catalog(path).open(database_id=identity) as session:
    root = session.get_handle("root")
    try:
        head = root.get_concept("MigrationRun").get_property("migration_head").value
    except NotThere:
        head = None
    units = {unit.get_id(): unit for unit in root.iterator()}
    child, closing = units[child_id], units[closing_id]
    outcomes = {}
    for operation in operations:
        try:
            if operation in ("write", "ancestor_write"):
                writer = child if operation == "write" else root
                with writer.transaction():
                    writer.set_store_property(
                        "publication_remote_write", PropertyValue("second process", PropertyType.STRING),
                    )
                outcomes[operation] = "ok"
            elif operation == "create":
                outcomes[operation] = child.create_handle(HandleEnum.OVERLAY).get_id()
            elif operation == "secondary_birth":
                outsider = units[child.get_parent_ids()[0]]
                born = outsider.create_handle(links=[(outsider, HandleEnum.COW), (root, HandleEnum.OVERLAY)])
                outcomes[operation] = born.get_id()
            elif operation == "close":
                closing.close()
                outcomes[operation] = "ok"
        except WriterBusy as error:
            assert error.reason == "writer_busy"
            outcomes[operation] = "writer_busy"
    assert child.transaction_info() is None
    assert root.transaction_info() is None
print(json.dumps([head, outcomes]))
"""


def _remote_activity(path, identity, child, closing, *operations):
    result = subprocess.run(
        [sys.executable, "-c", _REMOTE_ACTIVITY, str(path), identity, child, closing, *operations],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_publication_rechecks_and_reserves_cross_process_descendant_activity(native_catalog):
    path, identity, _, _ = native_catalog
    with Catalog(path).open(database_id=identity) as storage:
        backend, handle, _, (record,) = _run_records(storage, 125)
        outsider = backend.create_handle(HandleEnum.COW)
        child = outsider.create_handle(links=[(outsider, HandleEnum.COW), (backend, HandleEnum.OVERLAY)])
        closing = child.create_handle(HandleEnum.OVERLAY)
        guarded = child.create_handle(HandleEnum.OVERLAY)
        child_id, closing_id, guarded_id = child.get_id(), closing.get_id(), guarded.get_id()
        initial = backend.get_version()

        for activity in ("create", "close", "write", "secondary_birth"):
            prepared, token = _split_proposal(handle)
            observed_head, outcome = _remote_activity(path, identity, child_id, closing_id, activity)
            assert observed_head is None
            assert outcome[activity] != "writer_busy"
            with pytest.raises(DiscardPublication), handle.transaction() as transaction:
                backend.set_store_property(
                    "publication_unrelated", PropertyValue(activity, PropertyType.STRING),
                )
                with pytest.raises(NotAllowed, match="migration_token_stale"):
                    stage_schema_change(transaction, prepared, token)
                assert backend.transaction_info().attempt == transaction.attempt
                assert backend.get_store_property("publication_unrelated").value == activity
                with pytest.raises(NotThere):
                    _head(backend)
                raise DiscardPublication
            assert backend.get_version() == initial
            assert record.duration_seconds == 125

        assert closing.is_closed()
        prepared, token = _split_proposal(handle)
        with pytest.raises(DiscardPublication), handle.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
            observed_head, outcome = _remote_activity(path, identity, child_id, guarded_id, "write")
            assert observed_head is None and outcome == {"write": "writer_busy"}
            raise DiscardPublication
        observed_head, outcome = _remote_activity(path, identity, child_id, guarded_id, "write")
        assert observed_head is None and outcome == {"write": "ok"}
        assert backend.get_version() == initial

        prepared, token = _split_proposal(handle)
        child_version = child.get_version()
        guarded_version = guarded.get_version()
        with handle.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
            migration = _head(backend)
            observed_head, outcome = _remote_activity(
                path, identity, child_id, guarded_id, "write", "create", "close", "secondary_birth",
            )
            assert observed_head is None
            assert set(outcome) == {"write", "create", "close", "secondary_birth"}
            assert set(outcome.values()) == {"writer_busy"}
            assert backend.transaction_info().attempt == transaction.attempt
        published = backend.get_version()
        assert published.layers[0].change_number == initial.layers[0].change_number + 1
        assert child.get_version().layers[0] == child_version.layers[0]
        assert guarded.get_version().layers[0] == guarded_version.layers[0]
        assert not guarded.is_closed()

        observed_head, outcome = _remote_activity(
            path, identity, child_id, guarded_id, "write", "create", "close", "secondary_birth",
        )
        assert observed_head == migration
        assert outcome["write"] == outcome["close"] == "ok"
        assert outcome["create"] in {unit.get_id() for unit in child.iterator()}
        assert guarded.is_closed()
        assert backend.get_version() == published


def test_publication_on_overlay_rechecks_and_reserves_the_live_ancestor(native_catalog):
    path, identity, _, _ = native_catalog
    with Catalog(path).open(database_id=identity) as storage:
        root, _, _, (record,) = _run_records(storage, 125)
        child = root.create_handle(HandleEnum.OVERLAY)
        child_id = child.get_id()
        publisher = ObjectHandle(child)
        configure_runner(publisher)
        prepared, token = _split_proposal(publisher)

        observed_head, outcome = _remote_activity(path, identity, child_id, child_id, "ancestor_write")
        assert observed_head is None and outcome == {"ancestor_write": "ok"}
        with pytest.raises(DiscardPublication), publisher.transaction() as transaction:
            with pytest.raises(NotAllowed, match="migration_token_stale"):
                stage_schema_change(transaction, prepared, token)
            assert child.transaction_info().attempt == transaction.attempt
            raise DiscardPublication

        ancestor_before = root.get_version()
        prepared, token = _split_proposal(publisher)
        with publisher.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
            migration = _head(child)
            observed_head, outcome = _remote_activity(path, identity, child_id, child_id, "ancestor_write")
            assert observed_head is None and outcome == {"ancestor_write": "writer_busy"}
            assert child.transaction_info().attempt == transaction.attempt
        assert root.get_version() == ancestor_before
        assert record.duration_seconds == 125
        assert _head(child) == migration
        observed_head, outcome = _remote_activity(path, identity, child_id, child_id, "ancestor_write")
        assert observed_head is None and outcome == {"ancestor_write": "ok"}


def test_publication_overlay_keeps_the_accepted_external_value_across_replay(native_catalog, tmp_path):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    host_input = tmp_path / "minutes.txt"
    host_input.write_text("7", encoding="ascii")
    source = (
        "class SplitDuration:\n"
        "    def migrator(self, old, new):\n"
        f"        with open({str(host_input)!r}, encoding='ascii') as source:\n"
        "            new.whole_minutes = int(source.read())\n"
        "        new.remaining_seconds = old.duration_seconds % 60\n"
    )
    calls = []

    class CountingRunner(PythonMigrationRunner):
        def invoke(self, invocation, old, new):
            if invocation.mode is MigrationMode.LIVE:
                calls.append((invocation.handle, invocation.record))
            return super().invoke(invocation, old, new)

    with catalog.open(database_id=identity) as storage:
        backend, handle, _, (parent_record,) = _run_records(storage, 125)
        record_id = instance_id(parent_record)
        fixed = handle.at(handle.get_version())
        overlay = backend.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        child_objects = ObjectHandle(overlay)
        configure_runner(child_objects, CountingRunner())
        held = child_objects.get(record_id)

        prepared, token = _split_proposal(handle, source)
        with handle.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
        published = backend.get_version()
        transition = backend.get_instance(_head(backend))
        binding = transition.get_keyed_property("bindings", overlay_id).value
        target = backend.get_instance(binding).get_property("target_schema").value
        parent_target = transition.get_property("target_schema").value

        for reader, committed in ((overlay.snapshot(), False), (overlay, True)):
            historical = reader.reading(record_id, "whole_minutes", committed=committed)
            assert historical.value.value == 7
            assert overlay.transaction_info() is None
            live = overlay.reading(record_id, "whole_minutes", cached=historical)
            assert live is not historical and live.view == historical.view
            assert overlay.transaction_info() is not None
            assert _receipt(overlay, record_id, target)
            overlay.rollback()

        assert held.whole_minutes == 7 and held.remaining_seconds == 5
        alias = ObjectHandle(overlay).get(record_id)
        assert alias.whole_minutes == 7
        discarded = _receipt(overlay, record_id, target)
        overlay.rollback()
        assert overlay.transaction_info() is None
        with pytest.raises(NotThere):
            _receipt(overlay, record_id, target)
        host_input.write_text("8", encoding="ascii")
        assert held.whole_minutes == alias.whole_minutes == 8
        overlay.commit()
        accepted = _receipt(overlay, record_id, target)
        accepted_receipt = overlay.record(accepted)
        assert accepted != discarded
        assert accepted_receipt["properties"]["owner_uuid"] == overlay_id
        assert backend.get_version() == published and backend.transaction_info() is None
        with pytest.raises(NotThere):
            _receipt(backend, record_id, parent_target)

        host_input.write_text("15", encoding="ascii")
        with handle.transaction():
            parent_record.whole_minutes = 99
            parent_record.title = "later parent title"
        assert parent_record.whole_minutes == 99
        assert held.whole_minutes == 8 and held.title == "later parent title"
        assert current(held).whole_minutes == 8
        cached = overlay.reading(record_id, "whole_minutes")
        assert overlay.reading(record_id, "whole_minutes", cached=cached) is cached
        assert fixed.get(record_id).duration_seconds == 125
        assert overlay.transaction_info() is None

    def check_overlay(storage):
        parent = storage.get_handle("root")
        child = next(item for item in parent.iterator() if item.get_id() == overlay_id)
        record = ObjectHandle(child).get(record_id)
        assert (record.whole_minutes, record.remaining_seconds, record.title) == (8, 5, "later parent title")
        assert _receipt(child, record_id, target) == accepted
        assert child.record(accepted) == accepted_receipt
        with pytest.raises(NotThere):
            child.get_instance(discarded)
        assert child.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as reopened:
        check_overlay(reopened)
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), overlay_id)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        check_overlay(rebuilt)
        assert tuple(files.glob(working_root))
    assert calls == [(overlay_id, record_id)] * 4


def test_read_only_live_migration_refusal_cannot_reuse_a_transient_reading(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        backend, handle, _, (applied, lazy) = _run_records(storage, 125, 185)
        applied_id, lazy_id = instance_id(applied), instance_id(lazy)
        prepared, token = _split_proposal(handle)
        with handle.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
            assert applied.whole_minutes == 2
        published = backend.get_version()
        target = backend.get_instance(_head(backend)).get_property("target_schema").value
        current_reading = backend.reading(applied_id, "whole_minutes")
        assert backend.reading(applied_id, "whole_minutes", cached=current_reading) is current_reading
        assert backend.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as storage:
        reader = storage.get_handle("root")
        configure_runner(ObjectHandle(reader))
        fixed = reader.at(published)
        committed = reader.reading(lazy_id, "whole_minutes", committed=True)
        captured = fixed.reading(lazy_id, "whole_minutes")
        assert committed.view == captured.view
        assert committed.view.version == published and committed.view.transaction_uuid is None
        assert committed.value.value == captured.value.value == 3
        assert reader.reading(lazy_id, "whole_minutes", cached=committed, committed=True) is committed
        assert fixed.reading(lazy_id, "whole_minutes", cached=captured) is captured
        for cached in (None, committed, captured):
            with pytest.raises(NotAllowed, match="migration_requires_write"):
                reader.reading(lazy_id, "whole_minutes", cached=cached)
            assert reader.transaction_info() is None
            with migration_callback():
                with pytest.raises(NotAllowed, match="migration_transaction_control"):
                    reader.reading(lazy_id, "whole_minutes", cached=cached)

        read_only_current = reader.reading(applied_id, "whole_minutes")
        assert read_only_current.value.value == 2
        assert reader.reading(applied_id, "whole_minutes", cached=read_only_current) is read_only_current
        assert reader.transaction_info() is None and reader.get_version() == published
        with pytest.raises(NotThere):
            _receipt(reader, lazy_id, target)


def test_parent_publication_reports_conflict_with_a_committed_local_overlay_head(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        parent, handle, _, (record,) = _run_records(storage, 125)
        record_id = instance_id(record)
        parent_version = parent.get_version()
        child = parent.create_handle(HandleEnum.OVERLAY)
        child_id = child.get_id()
        child_objects = ObjectHandle(child)
        child_start = child.get_version()
        before_parent = handle.at(parent_version)
        before_child = child_objects.at(child_start)

        local = prepare_schema_change(child_objects, {
            "name": "add_local_note",
            "definition": RunWithNote,
        })
        local_report = check_migrations(local)
        assert local_report.complete and local_report.eligible and local_report.token is not None
        with child_objects.transaction() as transaction:
            stage_schema_change(transaction, local, local_report.token)
            held = child_objects.get(record_id)
            assert held.duration_seconds == 125 and held.note is None
            held.note = "local note"
        child_version = child.get_version()
        local_head = _head(child)
        local_transition = child.get_instance(local_head)
        assert local_transition.get_property("kind").value == "identity"
        local_target = local_transition.get_property("target_schema").value
        receipt = _receipt(child, record_id, local_target)
        receipt_payload = child.record(receipt)
        assert receipt_payload["properties"]["owner_uuid"] == child_id
        assert receipt_payload["properties"]["record_uuid"] == record_id

        pending = _prepare_split(handle, SPLIT_SOURCE)
        rows = []
        conflict = check_migrations(pending, report=lambda row: not rows.append(row))
        assert not conflict.eligible and conflict.token is None and conflict.blocking_count > 0
        assert any(
            row.handle == child_id and row.reason == "migration_conflict" and row.blocks_publication
            for row in rows
        )
        assert parent.transaction_info() is child.transaction_info() is None
        assert parent.get_version() == parent_version and child.get_version() == child_version
        assert _head(child) == local_head and _receipt(child, record_id, local_target) == receipt
        assert child.record(receipt) == receipt_payload
        assert held.duration_seconds == 125 and held.note == "local note"
        assert not hasattr(held, "whole_minutes")
        for fixed in (before_parent, before_child):
            old = fixed.get(record_id)
            assert old.duration_seconds == 125
            assert not hasattr(old, "note") and not hasattr(old, "whole_minutes")
        with pytest.raises(NotThere):
            _head(parent)
        with pytest.raises(NotThere):
            _receipt(parent, record_id, local_target)

    with catalog.open(database_id=identity, read_only=True) as reopened:
        parent = reopened.get_handle("root")
        child = next(item for item in parent.iterator() if item.get_id() == child_id)
        assert parent.get_version() == parent_version and child.get_version() == child_version
        assert _head(child) == local_head and _receipt(child, record_id, local_target) == receipt
        assert child.record(receipt) == receipt_payload
        current_child = ObjectHandle(child).get(record_id)
        assert current_child.duration_seconds == 125 and current_child.note == "local note"
        assert not hasattr(current_child, "whole_minutes")
        old_child = ObjectHandle(child.at(child_start)).get(record_id)
        assert old_child.duration_seconds == 125 and not hasattr(old_child, "note")
        old_parent = ObjectHandle(parent.at(parent_version)).get(record_id)
        assert old_parent.duration_seconds == 125 and not hasattr(old_parent, "whole_minutes")
        with pytest.raises(NotThere):
            _head(parent)
        with pytest.raises(NotThere):
            _receipt(parent, record_id, local_target)
        assert parent.transaction_info() is child.transaction_info() is None


def test_ordinary_overlay_schema_commit_preserves_its_base_after_parent_writes(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        parent = storage.get_handle("root")
        objects = ObjectHandle(parent)
        with objects.transaction():
            objects.define(OldRun)
        with objects.transaction():
            local = objects.create("MigrationRun", title="child original", duration_seconds=125)
            peer = objects.create("MigrationRun", title="parent original", duration_seconds=185)
        local_id, peer_id = instance_id(local), instance_id(peer)
        with pytest.raises(NotThere):
            parent.get_concept("Migration")
        child = parent.create_handle(HandleEnum.OVERLAY)
        child_id = child.get_id()
        child.start_transaction()
        before = child.transaction_info()
        child.get_concept("MigrationRun").define_property("note", PropertyType.STRING, False)
        child.set(local_id, "title", "child edit")
        child.set(local_id, "note", "child addition")
        with parent.transaction():
            parent.set(peer_id, "title", "parent edit")
        parent_version = parent.get_version()
        assert parent_version.layers != before.base.layers[1:]
        assert child.transaction_info().attempt == before.attempt
        change = child.commit()

        def check_overlay(receiver):
            stored = receiver.at(change)
            assert stored.get_version().layers[1:] == before.base.layers[1:]
            assert stored.get_instance(peer_id).get_property("title").value == "parent original"
            assert receiver.get_instance(peer_id).get_property("title").value == "parent edit"
            item = receiver.get_instance(local_id)
            assert item.get_property("title").value == "child edit"
            assert item.get_property("note").value == "child addition"
            assert receiver.transaction_info() is None

        check_overlay(child)
        assert parent.get_version() == parent_version
        assert parent.get_instance(local_id).get_property("title").value == "child original"
        with pytest.raises(NotAcceptable, match="undefined_property"):
            parent.get_concept("MigrationRun").get_property_definition("note")
    with catalog.open(database_id=identity, read_only=True) as reopened:
        parent = reopened.get_handle("root")
        assert parent.get_version() == parent_version
        check_overlay(next(item for item in parent.iterator() if item.get_id() == child_id))


def test_ordinary_inheritance_refuses_an_unproved_migration_for_existing_records(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        backend, handle, _, _ = _run_records(storage, 125)
        publisher = backend.get_id()
        with handle.transaction():
            handle.define(ProbeTask)
            plain_parent = backend.define_concept("PlainParent", {"label": "string"})
            plain_child = backend.define_concept("PlainChild", {"summary": "string"})
            empty = backend.define_concept("EmptyProbe")
            pending_child = backend.define_concept("PendingProbe", {"caption": "string"})
            late_concept = backend.define_concept("LateOverlayProbe", {"caption": "string"})
        with handle.transaction():
            probe = handle.create("ProbeTask", caption="prior caption")
            probe_id = instance_id(probe)
            plain_record = backend.create_record("PlainChild", {"summary": "ordinary value"})
        run = backend.get_concept("MigrationRun").get_instance_id()
        task = backend.get_concept("ProbeTask").get_instance_id()
        proposal = prepare_schema_change(handle, {"name": "add_note", "definition": RunWithNote})
        report = check_migrations(proposal)
        assert report.eligible and report.token is not None
        with handle.transaction() as transaction:
            stage_schema_change(transaction, proposal, report.token)
        before = backend.get_version()
        fixed = backend.at(before)
        head = _head(backend)
        target = backend.get_instance(head).get_property("target_schema").value

        def assert_probe_visible(receiver):
            assert _head(receiver) == head
            assert not receiver.concept_is_a(task, run)
            with pytest.raises(NotThere):
                receiver.get_instance(task).get_keyed_property("extends", run)
            with pytest.raises(NotThere):
                _receipt(receiver, probe_id, target)
            assert receiver.reading(probe_id, "caption").value.value == "prior caption"
            assert receiver.transaction_info() is None

        assert_probe_visible(backend)
        with pytest.raises(SchemaChanged, match="schema_changed"), handle.transaction():
            backend.get_instance(task).set_keyed_property(
                "extends", run, PropertyValue(run, PropertyType.CONCEPT_INSTANCE),
            )
        assert backend.get_version() == before
        assert probe.caption == "prior caption"
        assert_probe_visible(backend)
        assert_probe_visible(fixed)

        with backend.transaction():
            backend.get_instance(plain_child).set_keyed_property(
                "extends", plain_parent, PropertyValue(plain_parent, PropertyType.CONCEPT_INSTANCE),
            )
        with backend.transaction():
            backend.get_instance(empty).set_keyed_property(
                "extends", run, PropertyValue(run, PropertyType.CONCEPT_INSTANCE),
            )
        with handle.transaction():
            fresh = handle.create("EmptyProbe", title="created under the inherited head", duration_seconds=10)
            fresh_id = instance_id(fresh)
        with backend.transaction():
            pending_record = backend.create_record("PendingProbe", {"caption": "created before the edge"})
            backend.get_instance(pending_child).set_keyed_property(
                "extends", run, PropertyValue(run, PropertyType.CONCEPT_INSTANCE),
            )
        published = backend.get_version()
        late = backend.create_handle(HandleEnum.OVERLAY)
        late_id = late.get_id()
        with late.transaction():
            late_record = late.create_record("LateOverlayProbe", {"caption": "created in the late overlay"})
            late.get_instance(late_concept).set_keyed_property(
                "extends", run, PropertyValue(run, PropertyType.CONCEPT_INSTANCE),
            )
        late_version = late.get_version()

        def assert_controls(receiver):
            assert receiver.concept_is_a(plain_child, plain_parent)
            assert receiver.reading(plain_record, "summary").value.value == "ordinary value"
            assert receiver.concept_is_a(empty, run)
            assert receiver.reading(fresh_id, "duration_seconds").value.value == 10
            assert receiver.concept_is_a(pending_child, run)
            assert receiver.reading(pending_record, "caption").value.value == "created before the edge"
            assert not receiver.concept_is_a(late_concept, run)
            assert receiver.transaction_info() is None

        def assert_late_overlay(receiver):
            assert receiver.get_version() == late_version
            assert _head(receiver) == head
            assert receiver.concept_is_a(late_concept, run)
            assert receiver.reading(late_record, "caption").value.value == "created in the late overlay"
            assert receiver.transaction_info() is None

        assert_probe_visible(backend)
        assert_controls(backend)
        assert_late_overlay(late)

    def assert_recovered(storage):
        backend = storage.get_handle("root")
        assert backend.get_version() == published
        assert_probe_visible(backend)
        assert_probe_visible(backend.at(before))
        assert_controls(backend)
        assert_late_overlay(next(item for item in backend.iterator() if item.get_id() == late_id))

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_recovered(reopened)
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), publisher)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_recovered(rebuilt)
        assert tuple(files.glob(working_root))


def test_ordinary_inheritance_refuses_competing_migrations_for_empty_and_new_concepts(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        backend, handle, _, (run_record,) = _run_records(storage, 125)
        publisher = backend.get_id()
        run_record_id = instance_id(run_record)
        with handle.transaction():
            handle.define(CleanupPeer)
            existing = {
                name: backend.define_concept(name, {"caption": "string"})
                for name in ("CompetingBefore", "CompetingAfter", "CompetingEmpty", "SingleBefore", "SingleAfter")
            }
        with handle.transaction():
            peer_record = instance_id(handle.create("CleanupPeer", topic="independent source"))
        run = backend.get_concept("MigrationRun").get_instance_id()
        peer = backend.get_concept("CleanupPeer").get_instance_id()
        parents = (run, peer)
        run_head, run_target = _publish_identity(
            backend, handle, "MigrationRun", RunWithNote, run_record_id,
        )
        peer_head, peer_target = _publish_identity(
            backend, handle, "CleanupPeer", CleanupPeerWithMemo, peer_record,
        )
        assert run_head != peer_head
        run_receipt = _receipt(backend, run_record_id, run_target)
        peer_receipt = _receipt(backend, peer_record, peer_target)
        before = backend.get_version()
        rejected_records = []
        rejected_existing = ("CompetingBefore", "CompetingAfter", "CompetingEmpty")
        rejected_classes = ("NewCompeting", "NewCompetingEmpty")

        for name in (*rejected_existing, *rejected_classes):
            with pytest.raises(NotAcceptable, match="migration_conflict"), backend.transaction():
                child = existing.get(name)
                if child is None:
                    child = backend.define_concept(name, {"caption": "string"})
                if name in ("CompetingBefore", "NewCompeting"):
                    rejected_records.append(backend.create_record(name, {"caption": "before"}))
                for parent in parents:
                    _set_parent(backend, child, parent)
                if name == "CompetingAfter":
                    rejected_records.append(backend.create_record(name, {"caption": "after"}))
            assert backend.get_version() == before
            assert backend.transaction_info() is None

        def assert_rejected(receiver):
            assert _head(receiver) == run_head
            assert _head(receiver, "CleanupPeer") == peer_head
            assert _receipt(receiver, run_record_id, run_target) == run_receipt
            assert _receipt(receiver, peer_record, peer_target) == peer_receipt
            for name in rejected_existing:
                child = existing[name]
                for parent in parents:
                    assert not receiver.concept_is_a(child, parent)
                    with pytest.raises(NotThere):
                        receiver.get_instance(child).get_keyed_property("extends", parent)
                assert not tuple(receiver.instances_of(child))
            for name in rejected_classes:
                with pytest.raises(NotThere):
                    receiver.get_concept(name)
            for record in rejected_records:
                with pytest.raises(NotThere):
                    receiver.get_instance(record)
                for target in (run_target, peer_target):
                    with pytest.raises(NotThere):
                        _receipt(receiver, record, target)

        assert_rejected(backend)
        with backend.transaction():
            single_before = backend.create_record("SingleBefore", {"caption": "one head before"})
            _set_parent(backend, existing["SingleBefore"], run)
        with backend.transaction():
            _set_parent(backend, existing["SingleAfter"], peer)
            single_after = backend.create_record("SingleAfter", {"caption": "one head after"})
        published = backend.get_version()
        assert backend.reading(single_before, "caption").value.value == "one head before"
        assert backend.reading(single_after, "caption").value.value == "one head after"
        assert backend.transaction_info() is None

    def assert_recovered(receiver):
        assert receiver.get_version() == published
        assert_rejected(receiver)
        assert_rejected(receiver.at(before))
        for child, parent, other, record, caption in (
            (existing["SingleBefore"], run, peer, single_before, "one head before"),
            (existing["SingleAfter"], peer, run, single_after, "one head after"),
        ):
            assert receiver.concept_is_a(child, parent) and not receiver.concept_is_a(child, other)
            assert receiver.reading(record, "caption").value.value == caption
        assert receiver.reading(run_record_id, "duration_seconds").value.value == 125
        assert receiver.reading(peer_record, "topic").value.value == "independent source"
        assert receiver.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_recovered(reopened.get_handle("root"))
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), publisher)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_recovered(rebuilt.get_handle("root"))
        assert tuple(files.glob(working_root))


def test_ordinary_detachment_preserves_empty_scope_and_refuses_to_invalidate_receipts(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        backend, handle, _, (run_record,) = _run_records(storage, 125)
        publisher = backend.get_id()
        with backend.transaction():
            classes = {
                name: backend.define_concept(name, {"caption": "string"})
                for name in ("DetachEmpty", "DetachPopulated", "DetachPending", "DetachNetZero")
            }
        run = backend.get_concept("MigrationRun").get_instance_id()
        head, target = _publish_identity(
            backend, handle, "MigrationRun", RunWithNote, instance_id(run_record),
        )
        with backend.transaction():
            for name in ("DetachEmpty", "DetachPopulated", "DetachPending"):
                _set_parent(backend, classes[name], run)
        attached = backend.get_version()
        with backend.transaction():
            backend.get_instance(classes["DetachEmpty"]).remove_keyed_property("extends", run)
        with backend.transaction():
            detached_record = backend.create_record("DetachEmpty", {"caption": "detached ordinary record"})
            populated_record = backend.create_record("DetachPopulated", {"caption": "committed under the head"})
        before_refusals = backend.get_version()
        receipt = _receipt(backend, populated_record, target)
        receipt_payload = backend.record(receipt)
        assert receipt_payload["properties"]["kind"] == "created"
        assert receipt_payload["properties"]["record_uuid"] == populated_record

        with pytest.raises(SchemaChanged, match="schema_changed"), backend.transaction():
            backend.get_instance(classes["DetachPopulated"]).remove_keyed_property("extends", run)
        assert backend.get_version() == before_refusals
        assert backend.concept_is_a(classes["DetachPopulated"], run)
        assert _receipt(backend, populated_record, target) == receipt
        assert backend.transaction_info() is None

        with pytest.raises(SchemaChanged, match="schema_changed"), backend.transaction():
            pending_record = backend.create_record("DetachPending", {"caption": "created then detached"})
            pending_receipt = _receipt(backend, pending_record, target)
            assert backend.record(pending_receipt)["properties"]["kind"] == "created"
            backend.get_instance(classes["DetachPending"]).remove_keyed_property("extends", run)
        assert backend.get_version() == before_refusals

        with pytest.raises(SchemaChanged, match="schema_changed"), backend.transaction():
            net_zero = classes["DetachNetZero"]
            _set_parent(backend, net_zero, run)
            net_zero_record = backend.create_record("DetachNetZero", {"caption": "transient ancestry"})
            net_zero_receipt = _receipt(backend, net_zero_record, target)
            assert backend.record(net_zero_receipt)["properties"]["kind"] == "created"
            backend.get_instance(net_zero).remove_keyed_property("extends", run)
        assert backend.get_version() == before_refusals

        def assert_stable(receiver):
            assert receiver.get_version() == before_refusals
            assert _head(receiver) == head
            assert receiver.at(attached).concept_is_a(classes["DetachEmpty"], run)
            assert not receiver.concept_is_a(classes["DetachEmpty"], run)
            assert receiver.reading(detached_record, "caption").value.value == "detached ordinary record"
            with pytest.raises(NotThere):
                _receipt(receiver, detached_record, target)
            for name in ("DetachPopulated", "DetachPending"):
                assert receiver.concept_is_a(classes[name], run)
                assert receiver.get_instance(classes[name]).get_keyed_property("extends", run).value == run
            assert receiver.reading(populated_record, "caption").value.value == "committed under the head"
            assert _receipt(receiver, populated_record, target) == receipt
            assert receiver.record(receipt) == receipt_payload
            assert not tuple(receiver.instances_of(classes["DetachPending"]))
            assert not receiver.concept_is_a(classes["DetachNetZero"], run)
            assert not tuple(receiver.instances_of(classes["DetachNetZero"]))
            for discarded in (pending_record, pending_receipt, net_zero_record, net_zero_receipt):
                with pytest.raises(NotThere):
                    receiver.get_instance(discarded)
            for discarded in (pending_record, net_zero_record):
                with pytest.raises(NotThere):
                    _receipt(receiver, discarded, target)
            assert receiver.transaction_info() is None

        assert_stable(backend)

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_stable(reopened.get_handle("root"))
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), publisher)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_stable(rebuilt.get_handle("root"))
        assert tuple(files.glob(working_root))
