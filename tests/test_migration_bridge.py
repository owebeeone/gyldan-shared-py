"""Exercise the Shared CPython runner and streamed report boundary."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from threading import Event
from textwrap import indent
from uuid import uuid4

import pytest
from gyldan import ObjectHandle, concept
from gyldan.migrations import (
    PythonMigrationRunner, check_migrations, configure_runner, prepare_schema_change,
)
from gyldan_core import (
    HandleEnum, NotAcceptable, NotAllowed, PropertyDescriptor, PropertyType, PropertyValue, QueryKey,
)
from gyldan_core.migrations import (
    MigrationMode, MigrationOutcome, MigrationProposal, PythonMigrationScript, canonical_json,
)
from gyldan_core.validation import value as validated_value
from gyldan_shared import Catalog
from gyldan_testing import MemoryCatalog


def _bridge_manifest(**overrides):
    return canonical_json({
        "runner": "gyldan.python_migration.v1",
        "implementation": "fixture",
        "python_version": "fixture",
        "cache_tag": "fixture",
        "environment_digest": "0" * 64,
        "modules": [],
        **overrides,
    }).decode()


def _script_proposal(handle, subject, source, runner, *, validators=False):
    descriptor = handle.schema(subject)[subject]
    if validators:
        rule = PropertyValue((validated_value >= 0).to_json(), PropertyType.STRING)
        descriptor = replace(
            descriptor,
            properties=tuple(
                replace(prop, metadata=(*prop.metadata, ("validator", rule)))
                for prop in descriptor.properties
            ),
        )
    script = PythonMigrationScript(
        source, "Trial", runner.runtime_manifest(), sha256(source.encode()).digest()
    )
    return MigrationProposal(subject, "bridge_trial", (descriptor,), script)


@pytest.mark.parametrize("runner_kind", ["raw", "stored"])
def test_assignment_selector_tracks_the_exact_escaping_exception(storage_factory, runner_kind):
    database = storage_factory()
    handle = database.get_handle("main")
    with handle.transaction():
        subject = handle.define_concept("AssignmentReport", {
            "amount": "number", "alternate": "number",
        })
        record = handle.create_record("AssignmentReport", {"amount": -5, "alternate": 4})
    committed = handle.get_version()
    definition = next(
        prop.identity for prop in handle.schema(subject)[subject].properties if prop.name == "amount"
    )
    def number(value):
        return PropertyValue(value, PropertyType.NUMBER)

    scenario = "escape"

    class RawRunner:
        def runtime_manifest(self):
            return _bridge_manifest()

        def invoke(self, invocation, old, new):
            if scenario == "escape":
                new.set("amount", number(-2))
                pytest.fail("invalid assignment was accepted")
            try:
                new.set("amount", number(-2))
            except NotAcceptable as original:
                assert type(original) is NotAcceptable and original.reason == "validator_failed"
                assert new.get("amount") == number(-5)
                if scenario == "reraised":
                    with pytest.raises(NotAcceptable, match="validator_failed"):
                        new.set("alternate", number(-3))
                    raise original
                if scenario == "same_reason":
                    raise NotAcceptable("validator_failed", "independent validation") from None
                if scenario == "different_reason":
                    raise NotAcceptable("invalid_migration_result") from None
            new.set("amount", number(2))

    def stored_source(body):
        return (
            "from gyldan_core import NotAcceptable\n\n"
            "class Trial:\n    def migrator(self, old, new):\n"
            + indent(body, " " * 8)
            + "\n"
        )

    original_block = (
        "try:\n"
        "    new.amount = -2\n"
        "except NotAcceptable as original:\n"
        "    assert type(original) is NotAcceptable and original.reason == 'validator_failed'\n"
        "    assert new.amount == -5\n"
    )
    bodies = {
        "escape": "new.amount = -2",
        "reraised": original_block
        + "    try:\n"
        "        new.alternate = -3\n"
        "    except NotAcceptable as later:\n"
        "        assert later.reason == 'validator_failed'\n"
        "    raise original",
        "same_reason": original_block
        + "    raise NotAcceptable('validator_failed', 'independent validation') from None",
        "different_reason": original_block + "    raise NotAcceptable('invalid_migration_result')",
        "correct": original_block + "new.amount = 2",
    }
    for scenario, body in bodies.items():
        if runner_kind == "raw":
            source = "class Trial:\n    pass\n"
            runner = RawRunner()
        else:
            source = stored_source(body)
            runner = PythonMigrationRunner()
        handle.set_migration_runner(runner)
        prepared = handle.prepare_schema_change(
            _script_proposal(handle, subject, source, runner, validators=True)
        )
        rows = []
        report = handle.check_migrations(prepared, lambda row: not rows.append(row))
        assert report.complete and len(rows) == 1
        (row,) = rows
        assert row.record == record
        if scenario == "correct":
            assert report.eligible and report.blocking_count == 0
            assert row.outcome is MigrationOutcome.PASSES_AFTER_CONVERSION
        else:
            assert not report.eligible and report.blocking_count == 1
            assert row.outcome is MigrationOutcome.CONVERSION_FAILED
            if scenario in {"escape", "reraised"}:
                assert (row.reason, row.property, row.definition, row.key) == (
                    "validator_failed", "amount", definition, QueryKey(None),
                )
            else:
                assert (row.property, row.definition, row.key) == ("", None, None)
                assert row.reason == (
                    "validator_failed" if scenario == "same_reason" else "invalid_migration_result"
                )
    assert handle.get_version() == committed and not handle.in_transaction()
    assert handle.record(record)["properties"]["amount"] == -5


def test_returned_manifest_refuses_precisely_before_invoking_shared_runner(storage_factory):
    database = storage_factory()
    handle = database.get_handle("main")
    with handle.transaction():
        subject = handle.define_concept("ManifestReport", {"amount": "number"})
        handle.create_record("ManifestReport", {"amount": 5})

    class Runner:
        manifest = _bridge_manifest()
        calls = 0

        def runtime_manifest(self):
            return self.manifest

        def invoke(self, invocation, old, new):
            self.calls += 1

    runner = Runner()
    handle.set_migration_runner(runner)
    prepared = handle.prepare_schema_change(
        _script_proposal(handle, subject, "class Trial:\n    pass\n", runner)
    )
    assert handle.check_migrations(prepared, None).eligible and runner.calls == 1

    class ManifestText(str):
        pass

    for returned, reason in (
        (_bridge_manifest(environment_digest="1" * 64), "migration_dependency_changed"),
        (_bridge_manifest(modules=[["dependency", "1" * 64]]), "migration_dependency_changed"),
        (_bridge_manifest(python_version="other"), "migration_runtime_mismatch"),
        (_bridge_manifest(implementation="other"), "migration_runtime_mismatch"),
        (_bridge_manifest(cache_tag="other"), "migration_runtime_mismatch"),
        (_bridge_manifest(runner="other"), "migration_runtime_mismatch"),
        (_bridge_manifest() + "\n", "migration_runtime_mismatch"),
        ("{", "migration_runtime_mismatch"),
        ("\ud800", "migration_runtime_mismatch"),
        (None, "migration_runtime_mismatch"),
        (ManifestText(_bridge_manifest()), "migration_runtime_mismatch"),
    ):
        runner.manifest = returned
        rows = []
        report = handle.check_migrations(prepared, lambda row: not rows.append(row))
        assert not report.complete and not report.eligible and runner.calls == 1
        assert report.blocking_count == 1 and report.runtime_digest is None
        (row,) = rows
        assert row.outcome is MigrationOutcome.UNREADABLE
        assert row.reason == reason and row.blocks_publication


def test_preflight_owns_the_runner_and_seals_detached_records(storage_factory):
    database = storage_factory()
    handle = database.get_handle("main")
    keys = (True, 1, 1.0)
    old_values = ("flag", "integer", "real")
    with handle.transaction():
        subject = handle.define_concept("BridgeRun", {
            "duration_seconds": "number",
            "slots": {"property_type": "string", "shape": "map"},
        })
        record = handle.create_record("BridgeRun", {"duration_seconds": 125})
        for key, value in zip(keys, old_values, strict=True):
            handle.set(record, "slots", value, key=key)
    committed = handle.get_version()
    other_database = storage_factory()
    other = other_database.get_handle("main")
    other.start_transaction()

    escaped = []

    class RecordingRunner:
        def runtime_manifest(self):
            with pytest.raises(NotAllowed, match="migration_transaction_control"):
                other.rollback()
            return manifest

        def invoke(self, invocation, old, new):
            assert invocation.mode is MigrationMode.ASSESSMENT
            assert invocation.transaction is None
            assert invocation.script.source == source
            assert old.uuid == new.uuid == record
            assert old.concept_uuid == new.concept_uuid == subject
            assert old.schema.digest != new.schema.digest
            assert set(old.keys("slots")) == {QueryKey(key) for key in keys}
            reference = old.reference(record)
            assert reference.get("duration_seconds") == PropertyValue(125, PropertyType.NUMBER)
            for key, value in zip(keys, old_values, strict=True):
                assert old.get("slots", key) == PropertyValue(value, PropertyType.STRING)
            new.set("minutes", PropertyValue(2, PropertyType.NUMBER))
            new.remove("slots", 1)
            assert new.get("minutes") == PropertyValue(2, PropertyType.NUMBER)
            assert new.get("slots", 1) is None
            escaped.extend((old, new, reference))

    source = "class Duration:\n    def migrator(self, old, new):\n        pass\n"
    manifest = canonical_json({
        "runner": "gyldan.python_migration.v1", "implementation": "fixture",
        "python_version": "fixture", "cache_tag": "fixture", "environment_digest": "0" * 64,
        "modules": [],
    }).decode()
    graph = handle.schema(subject)
    descriptor = graph[subject]
    target = replace(
        descriptor,
        properties=tuple(prop for prop in descriptor.properties if prop.name != "duration_seconds")
        + (PropertyDescriptor(str(uuid4()), "minutes", PropertyType.NUMBER, True, None),),
    )
    proposal = MigrationProposal(
        subject, "bridge_trial", (target,),
        PythonMigrationScript(source, "Duration", manifest, sha256(source.encode()).digest()),
    )
    handle.set_migration_runner(RecordingRunner())
    prepared = handle.prepare_schema_change(proposal)
    handle.set_migration_runner(None)
    with pytest.raises(NotAllowed, match="migration_token_stale"):
        other.check_migrations(prepared, None)

    rows = []

    def stop(row):
        assert handle.get_version() == committed
        assert not handle.in_transaction()
        with pytest.raises(NotAllowed, match="migration_transaction_control"):
            handle.start_transaction()
        with pytest.raises(NotAllowed, match="migration_transaction_control"):
            other_database.close()
        rows.append(row)
        return False

    assessment = handle.check_migrations(prepared, stop)
    assert len(rows) == 1
    assert rows[0].record == record
    assert rows[0].version == committed
    assert rows[0].outcome is MigrationOutcome.PASSES_AFTER_CONVERSION
    assert dict(assessment.counts)[MigrationOutcome.PASSES_AFTER_CONVERSION] == 1
    assert not assessment.complete
    assert not assessment.eligible
    assert assessment.blocking_count == 0
    assert assessment.runtime_digest == sha256(manifest.encode()).digest()
    assert handle.get_version() == committed
    assert handle.record(record)["properties"]["duration_seconds"] == 125
    assert other.in_transaction()
    other.rollback()

    assert len(escaped) == 3
    for view in escaped:
        with pytest.raises(NotAllowed, match="migration_context_ended"):
            view.get("duration_seconds")
    with pytest.raises(NotAllowed, match="migration_context_ended"):
        escaped[1].set("minutes", PropertyValue(9, PropertyType.NUMBER))

    failed_report = LookupError("caller report exception")

    def fail(_):
        raise failed_report

    with pytest.raises(LookupError) as error:
        handle.check_migrations(prepared, fail)
    assert error.value is failed_report
    assert not handle.in_transaction()

    cancellation = KeyboardInterrupt("converter cancelled")

    class InterruptedRunner(RecordingRunner):
        def invoke(self, invocation, old, new):
            raise cancellation

    handle.set_migration_runner(InterruptedRunner())
    interrupted = handle.prepare_schema_change(proposal)
    with pytest.raises(KeyboardInterrupt) as error:
        handle.check_migrations(interrupted, None)
    assert error.value is cancellation
    assert not handle.in_transaction()
    assert handle.get_version() == committed


def test_shared_mutations_refuse_reference_reports_and_authoring_callbacks(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)

    def text(value):
        return PropertyValue(value, PropertyType.STRING)

    with catalog.open(database_id=identity) as database:
        main = database.get_handle()
        with main.transaction():
            subject = main.define_concept("BridgeRecord", {
                "title": "string",
                "slots": {"property_type": "string", "shape": "map"},
            })
            record_id = main.create_record("BridgeRecord", {"title": "original"})
        writer = main.create_handle(HandleEnum.OVERLAY)
        writer.start_transaction()
        existing = writer.get_instance(record_id)
        existing.set_property("title", text("legitimate"))
        builder = writer.get_instance(subject).get_concept_builder("")
        builder.set_property("title", text("draft"))
        builder.set_keyed_property("slots", True, text("prior"))

        def assert_mutations_refused():
            for operation in (
                writer.start_transaction,
                lambda: existing.set_property("title", text("injected")),
                writer.commit,
                writer.rollback,
                lambda: builder.set_property("title", text("injected")),
                lambda: builder.set_keyed_property("slots", True, text("prior")),
                lambda: builder.set_keyed_property("slots", True, text("injected")),
                builder.build,
                lambda: catalog.open(database_id=identity),
                # Direct dispatch separately exercises the native scope seam.
                lambda: writer._core("set", record_id, "title", None, ("string", "native")),
            ):
                with pytest.raises(NotAllowed, match="migration_transaction_control"):
                    operation()
            assert existing.get_property("title") == text("legitimate")

        class Resolver:
            def environment_digest(self):
                assert_mutations_refused()
                return "0" * 64

        @concept(name="ReferenceBridgeRecord")
        class ReferenceSource:
            title: str

        @concept(name="ReferenceBridgeRecord")
        class ReferenceTarget:
            title: str
            added: str

        with closing(MemoryCatalog().create("reference-bridge")) as reference:
            objects = ObjectHandle(reference.get_handle("root"))
            with objects.transaction():
                objects.define(ReferenceSource)
            with objects.transaction():
                objects.create("ReferenceBridgeRecord", title="reference")
            configure_runner(objects, PythonMigrationRunner(resolver=Resolver()))
            prepared = prepare_schema_change(objects, {
                "definition": ReferenceTarget,
                "migrator": {
                    "source": "class Converter:\n    def migrator(self, old, new):\n        pass\n",
                    "class_name": "Converter",
                },
            })

            def report(_):
                assert_mutations_refused()
                return True

            assert check_migrations(prepared, report=report).eligible
            native_prepared = main.prepare_schema_change(MigrationProposal(
                subject, "native_builder_trial", (main.schema(subject)[subject],),
            ))
            assert main.check_migrations(native_prepared, report).eligible

        built = builder.build()
        writer.commit()
        assert writer.get_instance(record_id).get_property("title") == text("legitimate")
        completed = writer.get_instance(built)
        assert completed.get_property("title") == text("draft")
        assert completed.get_keyed_property("slots", True) == text("prior")


def test_close_abandons_a_writer_while_a_report_is_parked(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = Catalog(root)
    with (catalog.open(database_id=identity) as scanning,
          catalog.open(database_id=identity) as independent):
        main = scanning.get_handle()
        with main.transaction():
            subject = main.define_concept("CloseTrial", {"title": "string"})
            record = main.create_record("CloseTrial", {"title": "committed"})
        overlay = main.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        competitor = next(
            handle for handle in independent.get_handle().iterator() if handle.get_id() == overlay_id
        )
        overlay.start_transaction()
        overlay.set(record, "title", "abandoned")
        prepared = main.prepare_schema_change(MigrationProposal(
            subject, "parked_report", (main.schema(subject)[subject],),
        ))
        entered, resume = Event(), Event()

        def report(_):
            entered.set()
            assert resume.wait(15)
            return True

        with ThreadPoolExecutor(max_workers=1) as worker:
            result = worker.submit(main.check_migrations, prepared, report)
            try:
                assert entered.wait(15)
                scanning.close()
                assert scanning.is_closed()
                assert not result.done()
                competitor.start_transaction()
                try:
                    assert competitor.record(record)["properties"]["title"] == "committed"
                finally:
                    competitor.rollback()
            finally:
                resume.set()
            with pytest.raises(NotAllowed, match="closed_handle"):
                result.result(timeout=15)
