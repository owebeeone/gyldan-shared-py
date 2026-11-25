"""Installed Shared preflight through the authored Python migration API."""

from dataclasses import replace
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
    NotAllowed,
    PropertyDescriptor,
    PropertyType,
    PropertyValue,
)
from gyldan_core.migrations import (
    MigrationOutcome,
    MigrationProposal,
    ValidatorRetention,
)
from gyldan_core.validation import value
from gyldan_shared import Catalog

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


def test_failing_validator_reports_effective_overlay_without_editing_history(
    native_catalog,
):
    root, identity, _, _ = native_catalog
    with Catalog(root).open(database_id=identity) as session:
        backend = session.get_handle("root")
        handle = ObjectHandle(backend)
        record = _create(
            handle, OldTask, "MigrationTask", title="Estimate", estimate_hours=4
        )
        record_id = instance_id(record)
        overlay_backend = backend.create_handle(HandleEnum.OVERLAY)
        overlay = ObjectHandle(overlay_backend)
        with overlay.transaction():
            overlay.get(record_id).estimate_hours = -2
        parent_version = handle.get_version()
        overlay_version = overlay.get_version()

        proposal = {"name": "tighten_estimate", "definition": TightenedTask}
        prepared = prepare_schema_change(handle, proposal)
        rows = []

        def collect(row):
            rows.append(row)
            return True

        report = check_migrations(prepared, report=collect)
        assert report.complete and report.eligible and report.blocking_count == 0
        assert any(
            row.handle == overlay_backend.get_id()
            and row.record == record_id
            and row.property == "estimate_hours"
            and row.outcome is MigrationOutcome.REPAIR_REQUIRED
            and not row.blocks_publication
            for row in rows
        )
        strict = prepare_schema_change(
            handle, {**proposal, "validator_policy": "require_repair"}
        )
        strict_report = check_migrations(strict)
        assert strict_report.complete and not strict_report.eligible
        assert strict_report.blocking_count > 0 and strict_report.token is None
        assert not backend.in_transaction() and not overlay_backend.in_transaction()
        assert handle.get_version() == parent_version
        assert overlay.get_version() == overlay_version
        assert handle.get(record_id).estimate_hours == 4
        assert overlay.get(record_id).estimate_hours == -2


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
    proposal = {"name": "tighten_estimate", "definition": TightenedTask}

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
        with pytest.raises(NotAllowed) as refusal:
            prepare_schema_change(publisher, proposal)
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
