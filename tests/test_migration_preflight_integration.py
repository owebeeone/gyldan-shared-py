"""Installed Shared preflight through the authored Python migration API."""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pytest
from gyldan.migrations import (
    PythonMigrationRunner,
    check_migrations,
    configure_runner,
    prepare_schema_change,
)
from gyldan_core import (
    HandleEnum,
    NotAcceptable,
    NotAllowed,
    PropertyDescriptor,
    PropertyType,
    PropertyValue,
    QueryKey,
)
from gyldan_core.migrations import (
    MigrationOutcome,
    MigrationProposal,
    MigrationReportRow,
    PythonMigrationScript,
    ValidatorRetention,
    canonical_json,
)
from gyldan_core.validation import value
from gyldan_shared import Catalog
from gyldan_testing import MemoryStorage

from gyldan import ObjectHandle, concept, concept_property, instance_id


@concept(name="MigrationRun")
class OldRun:
    title: str
    duration_seconds: int


@concept(name="MigrationRun")
class SplitRun:
    title: str
    whole_minutes: int = concept_property(required=True)
    remaining_seconds: int = concept_property(required=True)


SPLIT_SOURCE = """\
class SplitDuration:
    def migrator(self, old, new):
        assert old.title == new.title
        assert not hasattr(old, "whole_minutes")
        assert not hasattr(new, "duration_seconds")
        new.whole_minutes, new.remaining_seconds = divmod(old.duration_seconds, 60)
"""


@concept(name="MigrationTask")
class OldTask:
    title: str
    estimate_hours: int


@concept(name="MigrationTask")
class TightenedTask:
    title: str
    estimate_hours: int = concept_property(validator=value >= 0)


def _create(handle, definition, concept_name, **fields):
    with handle.transaction():
        handle.define(definition)
    with handle.transaction():
        return handle.create(concept_name, **fields)


def test_read_only_storage_checks_a_real_field_split_without_a_writer(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as writer:
        handle = ObjectHandle(writer.get_handle("root"))
        record = _create(
            handle, OldRun, "MigrationRun", title="Two minutes", duration_seconds=125
        )
        record_id = instance_id(record)
        committed = handle.get_version()

    with catalog.open(database_id=identity, read_only=True) as reader:
        backend = reader.get_handle("root")
        handle = ObjectHandle(backend)
        configure_runner(handle)
        prepared = prepare_schema_change(
            handle,
            {
                "name": "split_duration",
                "definition": SplitRun,
                "migrator": {"source": SPLIT_SOURCE, "class_name": "SplitDuration"},
            },
        )
        rows = []

        def collect(row):
            assert not backend.in_transaction()
            rows.append(row)
            return True

        report = check_migrations(prepared, report=collect)
        assert report.complete and report.eligible
        assert report.blocking_count == 0 and report.token is not None
        assert any(
            row.record == record_id
            and row.outcome is MigrationOutcome.PASSES_AFTER_CONVERSION
            for row in rows
        )
        stopped = check_migrations(prepared, report=lambda row: False)
        assert not stopped.complete and not stopped.eligible and stopped.token is None
        assert not backend.in_transaction()
        assert handle.get_version() == committed
        assert handle.get(record_id).duration_seconds == 125
        assert not hasattr(handle.get(record_id), "whole_minutes")


def test_default_validator_policy_blocks_the_same_reopened_overlay_record(
    native_catalog,
):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    authored = {"name": "tighten_estimate", "definition": TightenedTask}
    strict = {**authored, "validator_policy": "require_repair"}
    with catalog.open(database_id=identity) as session:
        backend = session.get_handle("root")
        handle = ObjectHandle(backend)
        record = _create(
            handle, OldTask, "MigrationTask", title="Estimate", estimate_hours=4
        )
        record_id = instance_id(record)
        target = prepare_schema_change(handle, strict).proposal
        typed = MigrationProposal(target.subject_concept, target.name, target.target_graph)
        owner = backend.create_handle(HandleEnum.COW)
        intermediate = owner.create_handle(links=[(owner, HandleEnum.OVERLAY), (backend, HandleEnum.OVERLAY)])
        assert intermediate.get_id() not in [child.get_id() for child in
                                              (backend._wrap(capsule) for capsule in backend._core("children"))]
        intermediate_id = intermediate.get_id()
        live = intermediate.create_handle(HandleEnum.OVERLAY)
        frozen = intermediate.create_handle(HandleEnum.COW)
        for child in (live, frozen):
            objects = ObjectHandle(child)
            with objects.transaction():
                objects.get(record_id).estimate_hours = -2
        parent_version = handle.get_version()
        live_id = live.get_id()
        live_version = live.get_version()
        frozen_id = frozen.get_id()
        frozen_version = frozen.get_version()

    proposal_digests = set()
    for proposal in (authored, strict, typed):
        with catalog.open(database_id=identity, read_only=True) as session:
            backend = session.get_handle("root")
            rows = []

            def collect(row):
                assert not backend.in_transaction()
                rows.append(row)
                return True

            if proposal is typed:
                prepared = backend.prepare_schema_change(proposal)
                report = backend.check_migrations(prepared, collect)
            else:
                prepared = prepare_schema_change(ObjectHandle(backend), proposal)
                report = check_migrations(prepared, report=collect)
                assert report.token is None
            proposal_digests.add(prepared.proposal_digest)
            assert report.complete and not report.eligible and report.blocking_count == 1
            (blocked,) = (row for row in rows if row.blocks_publication)
            assert (blocked.handle, blocked.version, blocked.record, blocked.property) == (
                live_id,
                live_version,
                record_id,
                "estimate_hours",
            )
            assert blocked.outcome is MigrationOutcome.REPAIR_REQUIRED
            assert blocked.reason == "validator_failed"

    assert len(proposal_digests) == 1
    with catalog.open(database_id=identity, read_only=True) as session:
        backend = session.get_handle("root")
        handle = ObjectHandle(backend)
        intermediate = next(
            child for child in backend.iterator() if child.get_id() == intermediate_id
        )
        children = {child.get_id(): child for child in intermediate.iterator()}
        live, frozen = children[live_id], children[frozen_id]
        assert not any(child.in_transaction() for child in (backend, intermediate, live, frozen))
        assert handle.get_version() == parent_version
        assert live.get_version() == live_version
        assert frozen.get_version() == frozen_version
        assert handle.get(record_id).estimate_hours == 4
        assert ObjectHandle(live).get(record_id).estimate_hours == -2
        assert ObjectHandle(frozen).get(record_id).estimate_hours == -2


def test_assessing_a_default_does_not_materialize_it(native_catalog):
    root, identity, _, _ = native_catalog
    with Catalog(root).open(database_id=identity) as session:
        backend = session.get_handle("root")
        handle = ObjectHandle(backend)
        record = _create(
            handle, OldRun, "MigrationRun", title="Defaulted mode", duration_seconds=125
        )
        record_id = instance_id(record)
        concept_id = backend.get_concept("MigrationRun").get_instance_id()
        source = backend.schema(concept_id)[concept_id]
        mode = PropertyDescriptor(
            str(uuid4()),
            "execution_mode",
            PropertyType.STRING,
            True,
            PropertyValue("batch", PropertyType.STRING),
        )
        proposal = MigrationProposal(
            concept_id,
            "default_execution_mode",
            (replace(source, properties=(*source.properties, mode)),),
            None,
            (),
            (),
            (),
            ValidatorRetention.RETAIN_EXISTING,
        )
        before = handle.get_version()
        prepared = prepare_schema_change(handle, proposal)
        report = check_migrations(prepared)
        assert report.complete and report.eligible and report.blocking_count == 0
        assert not backend.in_transaction()
        assert handle.get_version() == before
        assert not hasattr(handle.get(record_id), "execution_mode")


@pytest.mark.parametrize("policy", tuple(ValidatorRetention))
def test_raw_assignment_selectors_match_reference_and_installed_shared(
    native_catalog, policy
):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    manifest = canonical_json(
        {
            "runner": "gyldan.python_migration.v1",
            "implementation": "test",
            "python_version": "3",
            "cache_tag": "test",
            "environment_digest": "0" * 64,
            "modules": [],
        }
    ).decode("utf-8")
    script = "class Converter:\n    pass\n"
    source = PythonMigrationScript(
        script, "Converter", manifest, sha256(script.encode()).digest()
    )
    accepted = PropertyValue(7, PropertyType.NUMBER)
    assigned = PropertyValue(2, PropertyType.NUMBER)
    entry = PropertyValue("existing", PropertyType.STRING)
    refused = MigrationOutcome.CONVERSION_FAILED

    def fresh(new):
        with pytest.raises(NotAcceptable, match="invalid_migration_result"):
            new.remove("parts", QueryKey(False))
        assert new.get("parts", QueryKey(False)) == entry
        raise NotAcceptable(
            "invalid_migration_result", "independent converter failure"
        ) from None

    def exercise(storage):
        handle = storage.get_handle("root")
        handle.start_transaction()
        subject = (
            handle.get_concept("concept").get_concept_builder("AssignmentTrial").build()
        )
        schema = handle.get_instance(subject)
        schema.define_property("amount", PropertyType.NUMBER, False)
        schema.define_property("alternate", PropertyType.NUMBER, False)
        parts = schema.define_property("parts", PropertyType.STRING, False)
        handle.get_instance(parts).set_property(
            "shape", PropertyValue("map", PropertyType.STRING)
        )
        record = schema.create_instance()
        item = handle.get_instance(record)
        item.set_property("amount", accepted)
        item.set_keyed_property("parts", False, entry)
        handle.commit()
        descriptor = handle.schema(subject)[subject]
        definitions = {prop.name: prop.identity for prop in descriptor.properties}
        version = handle.get_version()
        restricted = (definitions["alternate"],)

        def check(
            action, name, key, *, outputs=restricted, reason="invalid_migration_result"
        ):
            invocations = []

            class Runner:
                def runtime_manifest(self):
                    return manifest

                def invoke(self, invocation, old, new):
                    invocations.append(invocation)
                    action(new)

            handle.set_migration_runner(Runner())
            prepared = handle.prepare_schema_change(
                MigrationProposal(
                    subject,
                    "assignment_attribution",
                    (descriptor,),
                    source,
                    output_definitions=outputs,
                    validator_policy=policy,
                )
            )
            rows = []
            assessment = handle.check_migrations(
                prepared, lambda row: not rows.append(row)
            )
            (invocation,) = invocations
            assert (
                assessment.complete
                and not assessment.eligible
                and assessment.blocking_count == 1
            )
            assert assessment.counts == tuple(
                (value, int(value is refused)) for value in MigrationOutcome
            )
            assert rows == [
                MigrationReportRow(
                    database_uuid=storage.database_id(),
                    handle=version.layers[0].handle_uuid,
                    handle_label="root",
                    version=version,
                    record=record,
                    actual_concept=subject,
                    definition=definitions.get(name),
                    property=name,
                    key=key,
                    migration=invocation.migration,
                    step=invocation.migration,
                    outcome=refused,
                    reason=reason,
                    blocks_publication=True,
                )
            ]
            assert handle.get_version() == version and not handle.in_transaction()
            assert item.get_property("amount") == accepted
            assert item.get_keyed_property("parts", False) == entry

        check(lambda new: new.set("amount", assigned), "amount", QueryKey(None))
        check(
            lambda new: new.remove("parts", QueryKey(False)), "parts", QueryKey(False)
        )
        check(
            lambda new: new.set("missing", assigned, QueryKey(0)),
            "missing",
            QueryKey(0),
        )
        check(fresh, "", None)
        check(
            lambda new: new.remove("parts"),
            "parts",
            QueryKey(None),
            outputs=(),
            reason="wrong_key_kind",
        )
        check(
            lambda new: new.set("amount", entry),
            "amount",
            QueryKey(None),
            outputs=(),
            reason="property_type_mismatch",
        )

    with (
        closing(MemoryStorage()) as reference,
        catalog.open(database_id=identity) as shared,
    ):
        exercise(reference)
        exercise(shared)


@pytest.mark.parametrize("read_only", [True, False], ids=["read-only", "writable"])
@pytest.mark.parametrize("callback", ["converter", "report"])
def test_preflight_callbacks_read_healthy_unopened_shared_overlay(
    native_catalog, read_only, callback,
):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as seed:
        publisher = ObjectHandle(seed.get_handle("root"))
        record = _create(
            publisher, OldRun, "MigrationRun", title="Parent", duration_seconds=125
        )
        record_id = instance_id(record)
        child = publisher.create_handle(HandleEnum.OVERLAY)
        with child.transaction():
            child.get(record_id).title = "Committed overlay value"
        child_version = child.get_version()
        child_id = child_version.layers[0].handle_uuid

    journal = root / ".gyldan" / f"alpha.u{child_id.replace('-', '')}.jrnl"
    journal_before = journal.read_bytes()
    with (
        catalog.open(database_id=identity) as source,
        catalog.open(database_id=identity, read_only=read_only) as peer,
    ):
        publisher = ObjectHandle(source.get_handle("root"))
        peer_root = peer.get_handle("root")
        observed = []

        def inspect_cold_child():
            visible = next(handle for handle in peer_root.iterator() if handle.get_id() == child_id)
            assert visible.get_version() == child_version
            assert visible.record(record_id)["properties"]["title"] == "Committed overlay value"
            assert not visible.in_transaction()
            observed.append(visible)

        class InspectingRunner(PythonMigrationRunner):
            def invoke(self, invocation, old, new):
                if callback == "converter":
                    inspect_cold_child()
                return super().invoke(invocation, old, new)

        def inspect_report(row):
            inspect_cold_child()
            return True

        configure_runner(publisher, InspectingRunner())
        prepared = prepare_schema_change(
            publisher,
            {
                "name": "split_duration",
                "definition": SplitRun,
                "migrator": {"source": SPLIT_SOURCE, "class_name": "SplitDuration"},
            },
        )
        assert child_id in dict(prepared.versions)
        assessed = check_migrations(
            prepared, report=inspect_report if callback == "report" else None
        )
        assert assessed.complete and assessed.eligible and observed
        assert journal.read_bytes() == journal_before

        if not read_only:
            writable_child = observed[0]
            with writable_child.transaction():
                writable_child.set(record_id, "title", "Edited after callback")
            assert writable_child.record(record_id)["properties"]["title"] == "Edited after callback"


def test_preflight_does_not_recover_an_unopened_shared_overlay(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with catalog.open(database_id=identity) as session:
        publisher = ObjectHandle(session.get_handle("root"))
        record = _create(
            publisher, OldTask, "MigrationTask", title="Estimate", estimate_hours=4
        )
        record_id = instance_id(record)
        child = publisher.create_handle(HandleEnum.OVERLAY)
        with child.transaction():
            child.get(record_id).estimate_hours = -2
        child_id = child.get_version().layers[0].handle_uuid

    files = root / ".gyldan"
    stem = f"alpha.u{child_id.replace('-', '')}"
    journal = files / f"{stem}.jrnl"
    assert tuple(files.glob(f"{stem}.w*.root.gyldan"))
    journal_before = journal.read_bytes()
    working_before = {
        path.name: (path.stat().st_size, path.stat().st_mtime_ns)
        for path in files.glob(f"{stem}.w*.gyldan")
    }
    proposal = {
        "name": "tighten_estimate",
        "definition": TightenedTask,
        "validator_policy": "retain_existing",
    }

    with catalog.open(database_id=identity) as session:
        backend = session.get_handle("root")
        publisher = ObjectHandle(backend)
        prepared = prepare_schema_change(publisher, proposal)
        assert child_id in dict(prepared.versions)
        report = check_migrations(prepared)
        assert report.complete and report.eligible
        assert not backend.in_transaction()
        assert journal.read_bytes() == journal_before
        assert {
            path.name: (path.stat().st_size, path.stat().st_mtime_ns)
            for path in files.glob(f"{stem}.w*.gyldan")
        } == working_before

    # Take the derived working set out of the catalog. Discovery can find
    # renamed files by their headers, so keep the originals outside .gyldan.
    held = root / "held-working-set"
    held.mkdir()
    for filename in working_before:
        (files / filename).rename(held / filename)
    with catalog.open(database_id=identity) as session:
        backend = session.get_handle("root")
        publisher = ObjectHandle(backend)
        assert not tuple(files.glob(f"{stem}.w*.gyldan"))
        for policy in ("require_repair", "retain_existing"):
            with pytest.raises(NotAllowed) as refusal:
                prepare_schema_change(publisher, {**proposal, "validator_policy": policy})
            assert refusal.value.reason == "migration_scan_incomplete"
        assert not backend.in_transaction()
        assert not tuple(files.glob(f"{stem}.w*.gyldan"))
        assert journal.read_bytes() == journal_before

        reopened_child = next(
            handle
            for handle in backend.iterator()
            if handle.get_version().layers[0].handle_uuid == child_id
        )
        assert ObjectHandle(reopened_child).get(record_id).estimate_hours == -2
        assert tuple(files.glob(f"{stem}.w*.root.gyldan"))
