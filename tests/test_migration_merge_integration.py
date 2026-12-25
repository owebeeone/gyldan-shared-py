"""Qualify migration-aware merge through the installed Shared provider."""

import json
from dataclasses import replace

import pytest
from gyldan import ObjectHandle, concept, concept_property, instance_id
from gyldan.migrations import (
    PythonMigrationRunner,
    check_migrations,
    configure_runner,
    prepare_schema_change,
    stage_schema_change,
)
from gyldan_core import (
    HandleEnum, NotAcceptable, NotThere, PropertyKey, PropertyType, PropertyValue, SchemaChanged,
)
from gyldan_shared import Catalog

from test_migration_live_binding import _displace_working_set, _root_journal
from test_migration_preflight_integration import SplitRun
from test_migration_publication_integration import _head, _receipt, _run_records


SOURCE = """\
class MergeSplitDuration:
    def migrator(self, old, new):
        new.whole_minutes, new.remaining_seconds = divmod(old.duration_seconds, 60)
"""


@concept(name="MigrationRun")
class OptionalTotal:
    title: str
    total: int = concept_property(required=False)


CONDITIONAL_SOURCE = """\
class OptionalConverter:
    def migrator(self, old, new):
        if old.duration_seconds > 0:
            new.total = old.duration_seconds
"""


@concept(name="MigrationRun")
class FlattenedMap:
    title: str
    duration_seconds: int
    total: int = concept_property(required=True)


FLATTEN_MAP_SOURCE = """\
class FlattenParts:
    def migrator(self, old, new):
        new.total = int(sum(old.parts.values()))
"""


def _approve_merge(handle, backend, subject, definition, class_name, source, outputs, *, input_name="duration_seconds"):
    draft = prepare_schema_change(handle, {
        "name": "merge_duration",
        "definition": definition,
        "migrator": {"source": source, "class_name": class_name},
    })
    old_graph = backend.schema(subject)[subject]
    prepared = prepare_schema_change(handle, replace(
        draft.proposal,
        input_definitions=tuple(prop.identity for prop in old_graph.properties if prop.name == input_name),
        output_definitions=tuple(
            prop.identity for prop in draft.proposal.target_graph[0].properties
            if prop.name in outputs
        ),
    ))
    assert len(prepared.proposal.input_definitions) == 1
    assert len(prepared.proposal.output_definitions) == len(outputs)
    report = check_migrations(prepared)
    assert report.complete and report.eligible and report.token is not None
    with handle.transaction() as transaction:
        stage_schema_change(transaction, prepared, report.token)
    head = _head(backend)
    return head, backend.get_instance(head).get_property("target_schema").value


def _approve_split(handle, backend, subject):
    return _approve_merge(
        handle, backend, subject, SplitRun, "MergeSplitDuration", SOURCE,
        {"whole_minutes", "remaining_seconds"},
    )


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


def test_merge_accepts_compatible_schema_tails_and_refuses_an_overlay_collision(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)

    def add_fields(handle, **defaults):
        with handle.transaction():
            definition = handle.get_concept("MigrationRun")
            for field, default in defaults.items():
                definition.define_property(field, PropertyType.STRING, False, PropertyValue(default, PropertyType.STRING))

    with catalog.open(database_id=identity) as storage:
        root, objects, _, (original,) = _run_records(storage, 125)
        record = instance_id(original)
        subject = root.get_concept("MigrationRun").get_instance_id()
        head, target = _approve_split(objects, root, subject)
        with objects.transaction():
            assert original.whole_minutes == 2
        receipt = _receipt(root, record, target)
        receipt_row = root.record(receipt)

        child = root.create_handle(HandleEnum.COW)
        add_fields(child, team="unassigned", draft_only="unselected")
        child_version = child.get_version()
        before = root.get_version()
        select_team = {PropertyKey(subject, "properties", "team")}
        assert child.merge_to_parent(select_team) == before.layers[0].change_number + 1
        assert child.get_version() == child_version
        assert original.team == "unassigned" and not hasattr(original, "draft_only")
        assert _head(root) == head and _receipt(root, record, target) == receipt

        child = root.create_handle(HandleEnum.COW)
        add_fields(child, region="global")
        child_version = child.get_version()
        before = root.get_version()
        assert child.merge() == before.layers[0].change_number + 1
        assert child.get_version() == child_version and original.region == "global"
        assert _head(root) == head and root.record(receipt) == receipt_row

        source = root.create_handle(HandleEnum.COW)
        add_fields(source, channel="default", companion="safe if merged alone")
        overlay = root.create_handle(HandleEnum.OVERLAY)
        with overlay.transaction():
            derived = overlay.define_concept("ChannelRun", {"channel": "number"}, extends=("MigrationRun",))
        before, overlay_version, source_version = root.get_version(), overlay.get_version(), source.get_version()
        existing = overlay.schema(derived)[derived]
        with pytest.raises((NotAcceptable, SchemaChanged)) as refusal:
            source.merge_to_parent({
                PropertyKey(subject, "properties", "channel"),
                PropertyKey(subject, "properties", "companion"),
            })
        assert refusal.value.reason in {"migration_conflict", "schema_changed"}
        assert root.get_version() == before and source.get_version() == source_version
        assert overlay.get_version() == overlay_version and overlay.schema(derived)[derived] == existing
        assert not {"channel", "companion"} & root.get_concept("MigrationRun").get_own_property_definitions().keys()
        assert root.record(receipt) == receipt_row and root.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as reopened:
        root = reopened.get_handle("root")
        recovered = ObjectHandle(root).get(record)
        assert (recovered.team, recovered.region, recovered.whole_minutes) == ("unassigned", "global", 2)
        assert _head(root) == head and root.record(receipt) == receipt_row
        assert root.get_version() == before
        assert not {"draft_only", "channel", "companion"} & root.get_concept("MigrationRun").get_own_property_definitions().keys()


def test_merge_with_no_authorized_output_preserves_receiving_receipt(native_catalog):
    path, identity, _, _ = native_catalog
    with Catalog(path).open(database_id=identity) as storage:
        root, objects, _, (original,) = _run_records(storage, 125)
        record = instance_id(original)
        subject = root.get_concept("MigrationRun").get_instance_id()
        child = root.create_handle(HandleEnum.COW)
        child_objects = ObjectHandle(child)
        with child_objects.transaction():
            child_objects.get(record).duration_seconds = 0
        child_version = child.get_version()
        _, target = _approve_merge(
            objects, root, subject, OptionalTotal, "OptionalConverter", CONDITIONAL_SOURCE, {"total"},
        )
        with objects.transaction():
            assert original.total == 125
        before = root.get_version()
        receipt = _receipt(root, record, target)
        payload = root.record(receipt)

        assert child.merge_to_parent({PropertyKey(record, "duration_seconds", None)}) == before.layers[0].change_number
        assert root.get_version() == before and child.get_version() == child_version
        assert original.total == 125 and child_objects.get(record).duration_seconds == 0
        assert _receipt(root, record, target) == receipt and root.record(receipt) == payload
        with pytest.raises(NotThere):
            _receipt(child, record, target)
        assert root.transaction_info() is child.transaction_info() is None


@pytest.mark.parametrize("approved", (False, True))
def test_nested_merge_into_a_child_shares_the_held_main_writer(native_catalog, approved):
    # A merge excludes every live ancestor. Its lifecycle record needs Main
    # too, and must use that exclusion when the receiver is another child.
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as storage:
        root, objects, _, (original,) = _run_records(storage, 125)
        record = instance_id(original)
        subject = root.get_concept("MigrationRun").get_instance_id()
        receiver = root.create_handle(HandleEnum.OVERLAY)
        source = receiver.create_handle(HandleEnum.OVERLAY)
        nested = ObjectHandle(source)
        with nested.transaction():
            nested.get(record).duration_seconds = 365
        if approved:
            _approve_split(objects, root, subject)
        fields = ("whole_minutes", "remaining_seconds") if approved else ("duration_seconds",)

        def output(handle):
            return tuple(handle.reading(record, field).value.value for field in fields)

        merged = (6, 5) if approved else (365,)
        source.merge()
        assert output(receiver) == merged
        assert output(root) == ((2, 5) if approved else (125,))
        with root.transaction():
            root.set_store_property("after", PropertyValue(True, PropertyType.BOOLEAN))
        receiver_id = receiver.get_id()
    with catalog.open(database_id=identity, read_only=True) as reopened:
        handles = {handle.get_id(): handle for handle in reopened.get_handle("root").iterator()}
        assert output(handles[receiver_id]) == merged


def test_same_edge_merge_uses_lazy_overlay_outputs_and_owned_legacy_input(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)

    def output(handle, record):
        return tuple(handle.reading(record, field).value.value for field in ("whole_minutes", "remaining_seconds"))

    with catalog.open(database_id=identity) as storage:
        root, objects, _, (original,) = _run_records(storage, 125)
        original_id = instance_id(original)
        subject = root.get_concept("MigrationRun").get_instance_id()
        named = root.create_handle(HandleEnum.OVERLAY)
        whole = root.create_handle(HandleEnum.OVERLAY)
        named_objects, whole_objects = ObjectHandle(named), ObjectHandle(whole)
        with named_objects.transaction():
            newborn = instance_id(named_objects.create("MigrationRun", duration_seconds=421))
        with whole_objects.transaction():
            whole_objects.get(original_id).duration_seconds = 365
        named_id, whole_id = named.get_id(), whole.get_id()
        old_named, old_whole = named.get_version(), whole.get_version()
        head, target = _approve_split(objects, root, subject)
        transition = root.get_instance(head)
        overlay_targets = [
            root.get_instance(transition.get_keyed_property("bindings", source_id).value)
            .get_property("target_schema").value
            for source_id in (named_id, whole_id)
        ]

        def assert_sources_are_lazy(named, whole):
            for source, capture, record, epoch in (
                (named, old_named, newborn, overlay_targets[0]),
                (whole, old_whole, original_id, overlay_targets[1]),
            ):
                assert source.get_version().layers[0] == capture.layers[0]
                assert source.transaction_info() is None
                with pytest.raises(NotThere):
                    _receipt(source, record, epoch)

        assert output(named.snapshot(committed=True), newborn) == (7, 1)
        assert output(whole.snapshot(committed=True), original_id) == (6, 5)
        assert_sources_are_lazy(named, whole)
        with pytest.raises(NotThere):
            root.get_instance(newborn)

        before = root.get_version()
        assert named.merge_to_parent({PropertyKey(newborn, "title", None)}) == before.layers[0].change_number
        assert root.get_version() == before
        with pytest.raises(NotThere):
            root.get_instance(newborn)
        assert named.merge_to_parent({
            PropertyKey(newborn, "whole_minutes", None),
            PropertyKey(newborn, "remaining_seconds", None),
        }) == before.layers[0].change_number + 1
        assert output(root, newborn) == (7, 1)
        assert root.reading(newborn, "title").value is None

        before = root.get_version()
        assert whole.merge() == before.layers[0].change_number + 1
        assert output(root, original_id) == (6, 5)
        assert_sources_are_lazy(named, whole)
        committed = root.get_version()
        receipts = {}
        for record, kind in ((newborn, "created"), (original_id, "converted")):
            assert root.get_instance(record).get_concept_id() == subject
            receipt = _receipt(root, record, target)
            receipts[record] = root.record(receipt)
            props = receipts[record]["properties"]
            assert (props["owner_uuid"], props["record_uuid"], props["kind"]) == (root.get_id(), record, kind)

    def assert_recovered(storage):
        root = storage.get_handle("root")
        children = {child.get_id(): child for child in root.iterator()}
        assert root.get_version() == committed and _head(root) == head
        assert output(root, newborn) == (7, 1) and output(root, original_id) == (6, 5)
        assert root.reading(newborn, "title").value is None
        for record, receipt in receipts.items():
            assert root.record(_receipt(root, record, target)) == receipt
        assert_sources_are_lazy(children[named_id], children[whole_id])
        assert children[named_id].at(old_named).reading(newborn, "duration_seconds").value.value == 421
        assert children[whole_id].at(old_whole).reading(original_id, "duration_seconds").value.value == 365

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_recovered(reopened)
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), identity)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_recovered(rebuilt)
        assert tuple(files.glob(working_root))


def test_merge_all_carries_a_current_derived_class_and_record_in_one_hop(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    derived_name = "ChildDerivedRun"

    with catalog.open(database_id=identity) as storage:
        root, objects, _, _ = _run_records(storage, 125)
        subject = root.get_concept("MigrationRun").get_instance_id()
        head, target = _approve_split(objects, root, subject)
        child = root.create_handle(HandleEnum.COW)
        child_id = child.get_id()
        with child.transaction():
            derived = child.define_concept(derived_name, {"memo": "string"}, extends=("MigrationRun",))
        child_objects = ObjectHandle(child)
        with child_objects.transaction():
            record = instance_id(child_objects.create(
                derived_name, title="current in child", whole_minutes=7, remaining_seconds=2, memo="child definition",
            ))
        child_version = child.get_version()
        child_memo = child.get_concept(derived_name).get_property_definition("memo").get_instance_id()
        child_receipt = _receipt(child, record, target)
        child_payload = child.record(child_receipt)
        assert child_payload["properties"]["kind"] == "created"
        source_record = child.record(record)
        before = root.get_version()
        with pytest.raises(NotThere):
            root.get_concept(derived_name)
        with pytest.raises(NotThere):
            root.get_instance(record)

        assert child.merge() == before.layers[0].change_number + 1
        committed = root.get_version()
        assert committed.layers[0].change_number == before.layers[0].change_number + 1
        assert child.get_version() == child_version and child.transaction_info() is None
        assert child.record(child_receipt) == child_payload
        receipt = _receipt(root, record, target)
        payload = root.record(receipt)
        assert receipt != child_receipt and payload["properties"]["kind"] == "created"
        assert payload["properties"]["owner_uuid"] == root.get_id()
        assert payload["properties"]["record_uuid"] == record
        assert root.get_instance(receipt).get_property("concept").value == derived

    def check(root, child):
        assert root.get_version() == committed and child.get_version() == child_version
        assert _head(root) == head and _head(child) == head
        definition = root.get_concept(derived_name)
        assert definition.get_instance_id() == derived and root.concept_is_a(derived, subject)
        assert definition.get_property_definition("memo").get_instance_id() == child_memo
        assert root.get_instance(record).get_concept_id() == derived
        assert root.record(record) == child.record(record) == source_record
        assert root.reading(record, "whole_minutes").value.value == 7
        assert root.reading(record, "remaining_seconds").value.value == 2
        assert root.reading(record, "memo").value.value == "child definition"
        assert _receipt(root, record, target) == receipt and root.record(receipt) == payload
        assert _receipt(child, record, target) == child_receipt and child.record(child_receipt) == child_payload
        assert root.transaction_info() is child.transaction_info() is None

    def check_reopened(storage):
        root = storage.get_handle("root")
        child = next(item for item in root.iterator() if item.get_id() == child_id)
        check(root, child)

    with catalog.open(database_id=identity, read_only=True) as reopened:
        check_reopened(reopened)
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), identity)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as reconstructed:
        check_reopened(reconstructed)
        assert tuple(files.glob(working_root))


def test_merge_maps_last_key_tombstones_and_requires_the_remaining_map_entries(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    key = "only"
    with catalog.open(database_id=identity) as storage:
        root, objects, _, records = _run_records(storage, 125, 185, 245)
        named_record, all_record, partial_record = map(instance_id, records)
        subject = root.get_concept("MigrationRun")
        with root.transaction():
            parts = subject.define_property("parts", PropertyType.NUMBER, False)
            root.get_instance(parts).set_property("shape", PropertyValue("map", PropertyType.STRING))
            for record in (named_record, all_record, partial_record):
                root.get_instance(record).set_keyed_property("parts", key, PropertyValue(50, PropertyType.NUMBER))
            root.get_instance(partial_record).set_keyed_property("parts", "kept", PropertyValue(7, PropertyType.NUMBER))
        named = root.create_handle(HandleEnum.COW)
        whole = root.create_handle(HandleEnum.COW)
        with named.transaction():
            for record in (named_record, partial_record):
                named.get_instance(record).remove_keyed_property("parts", key)
        with whole.transaction():
            whole.get_instance(all_record).remove_keyed_property("parts", key)
        named_id, whole_id = named.get_id(), whole.get_id()
        named_version, whole_version = named.get_version(), whole.get_version()
        _, target = _approve_merge(
            objects, root, subject.get_instance_id(), FlattenedMap, "FlattenParts", FLATTEN_MAP_SOURCE,
            {"total"}, input_name="parts",
        )

        before = root.get_version()
        with pytest.raises(NotAcceptable, match="migration_dependency_missing"):
            named.merge_to_parent({PropertyKey(named_record, "parts", "never_selected")})
        assert root.get_version() == before
        with pytest.raises(NotThere):
            _receipt(root, named_record, target)
        with pytest.raises(NotAcceptable, match="migration_dependency_missing"):
            named.merge_to_parent({PropertyKey(partial_record, "parts", key)})
        assert root.get_version() == before
        with pytest.raises(NotThere):
            _receipt(root, partial_record, target)

        assert named.merge_to_parent({PropertyKey(named_record, "parts", key)}) == before.layers[0].change_number + 1
        assert whole.merge() == before.layers[0].change_number + 2
        assert named.merge_to_parent({
            PropertyKey(partial_record, "parts", key),
            PropertyKey(partial_record, "parts", "kept"),
        }) == before.layers[0].change_number + 3
        committed = root.get_version()
        expected = {named_record: 0, all_record: 0, partial_record: 7}
        receipts = {record: root.record(_receipt(root, record, target)) for record in expected}
        assert all(row["properties"]["kind"] == "converted" for row in receipts.values())
        assert named.get_version() == named_version and whole.get_version() == whole_version
        assert root.transaction_info() is named.transaction_info() is whole.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as reopened:
        root = reopened.get_handle("root")
        children = {child.get_id(): child for child in root.iterator()}
        assert root.get_version() == committed
        for record, total in expected.items():
            assert root.reading(record, "total").value.value == total
            assert root.record(_receipt(root, record, target)) == receipts[record]
        for child_id, version, records in (
            (named_id, named_version, (named_record, partial_record)),
            (whole_id, whole_version, (all_record,)),
        ):
            child = children[child_id]
            assert child.get_version() == version and child.transaction_info() is None
            for record in records:
                with pytest.raises(NotThere):
                    child.get_instance(record).get_keyed_property("parts", key)
                with pytest.raises(NotThere):
                    _receipt(child, record, target)
