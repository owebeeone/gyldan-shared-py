"""Qualify migration-aware merge through the installed Shared provider."""

import json
from dataclasses import replace

import pytest
from gyldan import ObjectHandle, instance_id
from gyldan.migrations import (
    PythonMigrationRunner,
    check_migrations,
    configure_runner,
    prepare_schema_change,
    stage_schema_change,
)
from gyldan_core import HandleEnum, NotAcceptable, NotThere, PropertyKey
from gyldan_shared import Catalog

from test_migration_live_binding import _displace_working_set, _root_journal
from test_migration_preflight_integration import SplitRun
from test_migration_publication_integration import _head, _receipt, _run_records


SOURCE = """\
class MergeSplitDuration:
    def migrator(self, old, new):
        new.whole_minutes, new.remaining_seconds = divmod(old.duration_seconds, 60)
"""


def _approve_split(handle, backend, subject):
    draft = prepare_schema_change(handle, {
        "name": "merge_split",
        "definition": SplitRun,
        "migrator": {"source": SOURCE, "class_name": "MergeSplitDuration"},
    })
    old_graph = backend.schema(subject)[subject]
    prepared = prepare_schema_change(handle, replace(
        draft.proposal,
        input_definitions=tuple(prop.identity for prop in old_graph.properties if prop.name == "duration_seconds"),
        output_definitions=tuple(
            prop.identity for prop in draft.proposal.target_graph[0].properties
            if prop.name in {"whole_minutes", "remaining_seconds"}
        ),
    ))
    assert len(prepared.proposal.input_definitions) == 1
    assert len(prepared.proposal.output_definitions) == 2
    report = check_migrations(prepared)
    assert report.complete and report.eligible and report.token is not None
    with handle.transaction() as transaction:
        stage_schema_change(transaction, prepared, report.token)
    head = _head(backend)
    return head, backend.get_instance(head).get_property("target_schema").value


def test_cow_merge_maps_an_older_source_only_into_its_receiving_parent(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)

    def split_values(backend, record):
        return tuple(backend.reading(record, field).value.value for field in (
            "whole_minutes", "remaining_seconds", "title",
        ))

    def check_receipt(backend, record):
        receipt_id = _receipt(backend, record, target)
        receipt = backend.get_instance(receipt_id)
        assert receipt.get_property("owner_uuid").value == receiver_id
        assert receipt.get_property("record_uuid").value == record
        assert receipt.get_property("concept").value == subject
        assert receipt.get_property("target_schema").value == target
        return receipt_id, backend.record(receipt_id)

    with catalog.open(database_id=identity) as storage:
        root, _, _, records = _run_records(storage, 125, 185)
        lazy, applied = map(instance_id, records)
        subject = root.get_concept("MigrationRun").get_instance_id()
        root_version = root.get_version()
        receiver = root.create_handle(HandleEnum.COW)
        receiver_id = receiver.get_id()
        receiver_objects = ObjectHandle(receiver)
        receiver_old = receiver.get_version()
        calls = []

        class MergeRunner(PythonMigrationRunner):
            def invoke(self, invocation, old, new):
                calls.append((invocation.migration, invocation.record, receiver.get_version()))
                return super().invoke(invocation, old, new)

        configure_runner(receiver_objects, MergeRunner())
        source = receiver.create_handle(HandleEnum.COW)
        source_id = source.get_id()
        source_objects = ObjectHandle(source)
        with source_objects.transaction():
            source_lazy = source_objects.get(lazy)
            source_lazy.duration_seconds = 245
            source_lazy.title = "source title"
            source_applied = source_objects.get(applied)
            source_applied.duration_seconds = 365
            source_applied.title = "source applied title"
            created = instance_id(source_objects.create(
                "MigrationRun", title="source creation", duration_seconds=485,
            ))
        source_version = source.get_version()
        source_values = {record: source.record(record) for record in (lazy, applied, created)}

        head, target = _approve_split(receiver_objects, receiver, subject)
        with receiver_objects.transaction():
            assert receiver_objects.get(applied).whole_minutes == 3
        assert split_values(receiver, applied) == (3, 5, "185 seconds")
        _, applied_before = check_receipt(receiver, applied)
        assert json.loads(applied_before["properties"]["path"]) == [head]
        for record in (lazy, created):
            with pytest.raises(NotThere):
                _receipt(receiver, record, target)
        with pytest.raises(NotThere):
            receiver.get_instance(created)

        before_selected = receiver.get_version()
        first_call = len(calls)
        selected = {PropertyKey(lazy, "duration_seconds", None)}
        selected_change = source.merge_to_parent(selected, parent=receiver)
        selected_version = receiver.get_version()
        assert selected_change == before_selected.layers[0].change_number + 1
        assert selected_version.layers[0].change_number == selected_change
        assert selected_version.layers[1:] == root_version.layers
        assert split_values(receiver, lazy) == (4, 5, "125 seconds")
        selected_receipt_id, selected_receipt = check_receipt(receiver, lazy)
        assert json.loads(selected_receipt["properties"]["path"]) == [head]
        assert any(migration == head and record == lazy for migration, record, _ in calls[first_call:])
        assert source.merge_to_parent(selected, parent=receiver) == selected_change
        assert receiver.get_version() == selected_version
        assert _receipt(receiver, lazy, target) == selected_receipt_id

        all_change = source.merge(parent=receiver)
        merged = receiver.get_version()
        assert all_change == selected_change + 1
        assert merged.layers[0].change_number == all_change and merged.layers[1:] == root_version.layers
        expected = {
            lazy: (4, 5, "source title"),
            applied: (6, 5, "source applied title"),
            created: (8, 5, "source creation"),
        }
        for record, values in expected.items():
            assert split_values(receiver, record) == values
            assert receiver.get_instance(record).get_concept_id() == subject
        receipts = {record: check_receipt(receiver, record) for record in expected}
        assert len({receipt for receipt, _ in receipts.values()}) == len(expected)
        assert source.merge(parent=receiver) == all_change
        assert receiver.get_version() == merged and source.get_version() == source_version

        with pytest.raises(NotAcceptable, match="migration_dependency_missing"):
            receiver.merge_to_parent({
                PropertyKey(lazy, "whole_minutes", None),
                PropertyKey(lazy, "title", None),
            }, parent=root)
        assert root.get_version() == root_version
        assert receiver.get_version() == merged and source.get_version() == source_version
        assert root.reading(lazy, "duration_seconds").value.value == 125
        assert root.reading(lazy, "title").value.value == "125 seconds"
        assert {record: check_receipt(receiver, record) for record in expected} == receipts
        assert root.transaction_info() is receiver.transaction_info() is source.transaction_info() is None

    def assert_recovered(storage):
        root = storage.get_handle("root")
        receiver = next(item for item in root.iterator() if item.get_id() == receiver_id)
        source = next(item for item in receiver.iterator() if item.get_id() == source_id)
        assert root.get_version() == root_version and receiver.get_version() == merged
        assert source.get_version() == source_version and _head(receiver) == head
        assert {record: source.record(record) for record in source_values} == source_values
        for record, values in expected.items():
            assert split_values(receiver, record) == values
            assert check_receipt(receiver, record) == receipts[record]
            for endpoint in (root, source):
                with pytest.raises(NotThere):
                    _receipt(endpoint, record, target)
        assert receiver.at(receiver_old).reading(lazy, "duration_seconds").value.value == 125
        assert root.reading(lazy, "title").value.value == "125 seconds"
        with pytest.raises(NotThere):
            root.get_instance(created)
        assert root.transaction_info() is receiver.transaction_info() is source.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_recovered(reopened)
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), receiver_id)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_recovered(rebuilt)
        assert tuple(files.glob(working_root))
