"""Qualify local COW schema migrations through the installed Shared provider."""

import json

import pytest
from gyldan import ObjectHandle, concept, concept_property, instance_id
from gyldan.migrations import (
    PythonMigrationRunner,
    check_migrations,
    configure_runner,
    prepare_schema_change,
    stage_schema_change,
)
from gyldan_core import HandleEnum, MigrationFailed, NotThere
from gyldan_core.migrations import MigrationMode
from gyldan_shared import Catalog

from test_migration_live_binding import _displace_working_set, _root_journal
from test_migration_preflight_integration import SPLIT_SOURCE, SplitRun
from test_migration_publication_integration import (
    RunWithNote,
    _encoded_version,
    _head,
    _publish_identity,
    _receipt,
    _run_records,
)


@concept(name="MigrationRun")
class RunInCentiseconds:
    title: str
    centiseconds: int = concept_property(required=True)


@concept(name="MigrationRun")
class RunInSecondsAndCentiseconds:
    title: str
    whole_seconds: int = concept_property(required=True)
    remainder_centiseconds: int = concept_property(required=True)


COMBINE_SOURCE = """\
class CombineCentiseconds:
    def migrator(self, old, new):
        seconds = old.whole_minutes * 60 + old.remaining_seconds
        new.centiseconds = seconds * 100 + 7
"""


def test_cow_local_three_edge_chain_keeps_its_frozen_parent_and_replays(native_catalog, tmp_path):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    permit = tmp_path / "final-edge.txt"
    permit.write_text("allow", encoding="ascii")
    final_source = (
        "class SplitCentiseconds:\n"
        "    def migrator(self, old, new):\n"
        "        whole, rest = divmod(old.centiseconds, 100)\n"
        "        new.whole_seconds = whole\n"
        f"        with open({str(permit)!r}, encoding='ascii') as control:\n"
        "            if control.read() == 'fail':\n"
        "                raise ValueError('last edge refused')\n"
        "        new.remainder_centiseconds = rest\n"
    )
    transitions = (
        ("cow_split_duration", SplitRun, "SplitDuration", SPLIT_SOURCE),
        ("cow_combine_centiseconds", RunInCentiseconds, "CombineCentiseconds", COMBINE_SOURCE),
        ("cow_split_centiseconds", RunInSecondsAndCentiseconds, "SplitCentiseconds", final_source),
    )
    live_calls = []

    with catalog.open(database_id=identity) as storage:
        parent, parent_objects, _, (parent_record,) = _run_records(storage, 125)
        parent_id = parent.get_id()
        parent_birth = parent.get_version()
        record = instance_id(parent_record)
        concept_id = parent.get_concept("MigrationRun").get_instance_id()
        child = parent.create_handle(HandleEnum.COW)
        child_id = child.get_id()
        child_objects = ObjectHandle(child)
        birth = child.get_version()
        assert birth.layers[1:] == parent_birth.layers

        class LocalRunner(PythonMigrationRunner):
            def invoke(self, invocation, old, new):
                if invocation.mode is MigrationMode.LIVE:
                    assert child.transaction_info().attempt == invocation.transaction
                    live_calls.append(invocation)
                return super().invoke(invocation, old, new)

        configure_runner(child_objects, LocalRunner())
        held = child_objects.get(record)
        with child_objects.transaction():
            held.duration_seconds = 185
        local_source = child.get_version()
        fixed = child_objects.at(local_source)

        with parent_objects.transaction():
            parent_record.duration_seconds = 401
            parent_record.title = "later parent title"
        parent_head, parent_target = _publish_identity(
            parent, parent_objects, "MigrationRun", RunWithNote, record,
        )
        with parent_objects.transaction():
            parent_record.note = "only in the parent's later schema"
        parent_latest = parent.get_version()
        parent_receipt = _receipt(parent, record, parent_target)
        parent_values = parent.record(record)
        assert child.get_version() == local_source
        assert held.duration_seconds == 185 and held.title == "125 seconds"
        with pytest.raises(NotThere):
            _head(child)

        versions = [local_source]
        heads, sources, targets = [], [], []
        for name, definition, class_name, script in transitions:
            prepared = prepare_schema_change(child_objects, {
                "name": name,
                "definition": definition,
                "migrator": {"source": script, "class_name": class_name},
            })
            report = check_migrations(prepared)
            assert report.complete and report.eligible and report.token is not None
            assert child.get_version() == versions[-1] and child.transaction_info() is None
            with child_objects.transaction() as transaction:
                stage_schema_change(transaction, prepared, report.token)
            versions.append(child.get_version())
            assert versions[-1].layers[1:] == parent_birth.layers
            assert versions[-1].layers[0].change_number == versions[-2].layers[0].change_number + 1
            assert parent.get_version() == parent_latest and not live_calls
            head = _head(child)
            transition = child.get_instance(head)
            heads.append(head)
            sources.append(transition.get_property("source_schema").value)
            targets.append(transition.get_property("target_schema").value)
            assert transition.get_property("python_class").value == class_name
            assert transition.get_property("python_source").value == script
            assert transition.get_property("concept").value == concept_id
            local_binding = transition.get_keyed_property("bindings", child_id).value
            binding = child.get_instance(local_binding)
            assert binding.get_property("role").value == "publisher"
            assert json.loads(binding.get_property("source_version").value) == _encoded_version(versions[-2])
            with pytest.raises(NotThere):
                transition.get_keyed_property("bindings", parent_id)
            with pytest.raises(NotThere):
                _receipt(child, record, targets[-1])

        assert len(set(heads)) == 3 and parent_head not in heads
        for source, target, before, after in zip(sources, targets, versions[:-1], versions[1:], strict=True):
            assert json.loads(child.get_instance(source).get_property("view").value) == _encoded_version(before)
            assert json.loads(child.get_instance(target).get_property("view").value) == _encoded_version(after)
        for target, source in zip(targets[:-1], sources[1:], strict=True):
            previous = child.get_instance(target)
            following = child.get_instance(source)
            for property_name in ("view", "graph", "digest"):
                assert previous.get_property(property_name) == following.get_property(property_name)

        with child_objects.transaction():
            caller = child.transaction_info()
            permit.write_text("fail", encoding="ascii")
            with pytest.raises(MigrationFailed) as caught:
                _ = held.whole_seconds
            error = caught.value
            assert (error.migration_uuid, error.handle_uuid, error.record_uuid, error.phase) == (
                heads[-1], child_id, record, "execute",
            )
            assert isinstance(error.__cause__, ValueError) and str(error.__cause__) == "last edge refused"
            assert child.transaction_info() == caller and child.get_version() == versions[-1]
            assert [invocation.migration for invocation in live_calls] == heads
            for target in targets:
                with pytest.raises(NotThere):
                    _receipt(child, record, target)
            assert fixed.get(record).duration_seconds == 185

            permit.write_text("allow", encoding="ascii")
            assert held.whole_seconds == 185 and held.remainder_centiseconds == 7
            assert child_objects.get(record) is held and instance_id(held) == record
            assert child.transaction_info().attempt == caller.attempt
            assert [invocation.migration for invocation in live_calls] == heads * 2
            for index, invocation in enumerate(live_calls):
                edge = index % len(heads)
                assert invocation.source_schema.anchor == versions[edge]
                assert invocation.target_schema.anchor == versions[edge + 1]
                assert invocation.source_capture.version.layers[1:] == parent_birth.layers
                assert (invocation.handle, invocation.record, invocation.actual_concept, invocation.transaction) == (
                    child_id, record, concept_id, caller.attempt,
                )
            assert live_calls[0].source_capture.version == local_source
            accepted = _receipt(child, record, targets[-1])

        committed = child.get_version()
        assert committed.layers[1:] == parent_birth.layers
        assert committed.layers[0].change_number == versions[-1].layers[0].change_number + 1
        assert child.transaction_info() is None
        assert parent.get_version() == parent_latest and parent.record(record) == parent_values
        receipt = child.record(accepted)
        metadata = {uid: child.record(uid) for uid in (*heads, *sources, *targets)}
        properties = receipt["properties"]
        assert (properties["owner_uuid"], properties["record_uuid"], properties["kind"]) == (
            child_id, record, "converted",
        )
        accepted_instance = child.get_instance(accepted)
        assert accepted_instance.get_property("concept").value == concept_id
        assert accepted_instance.get_property("source_schema").value == sources[0]
        assert accepted_instance.get_property("target_schema").value == targets[-1]
        assert json.loads(properties["source_version"]) == _encoded_version(local_source)
        assert json.loads(properties["path"]) == heads
        accepted_values = child.record(record)
        assert set(accepted_values["properties"]) == {
            "title", "whole_seconds", "remainder_centiseconds",
        }
        assert held.title == "125 seconds"

    permit.write_text("fail", encoding="ascii")

    def assert_recovered(storage):
        parent = storage.get_handle("root")
        child = next(item for item in parent.iterator() if item.get_id() == child_id)
        assert parent.get_version() == parent_latest and child.get_version() == committed
        assert _head(parent) == parent_head and _head(child) == heads[-1]
        assert parent.record(record) == parent_values and child.record(record) == accepted_values
        assert parent.reading(record, "duration_seconds").value.value == 401
        assert child.get_instance(record).get_concept_id() == concept_id
        assert _receipt(parent, record, parent_target) == parent_receipt
        assert _receipt(child, record, targets[-1]) == accepted and child.record(accepted) == receipt
        assert {uid: child.record(uid) for uid in metadata} == metadata
        for target in targets[:-1]:
            with pytest.raises(NotThere):
                _receipt(child, record, target)
        for head in heads:
            with pytest.raises(NotThere):
                parent.get_instance(head)
        with pytest.raises(NotThere):
            child.get_instance(parent_head)
        assert child.at(local_source).reading(record, "duration_seconds").value.value == 185
        assert child.at(birth).reading(record, "duration_seconds").value.value == 125
        assert parent.at(parent_birth).reading(record, "duration_seconds").value.value == 125
        assert parent.transaction_info() is child.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_recovered(reopened)
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), child_id)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_recovered(rebuilt)
        assert tuple(files.glob(working_root))
    assert len(live_calls) == 6
