"""Exercise the Shared CPython runner and streamed report boundary."""

from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pytest
from gyldan_core import NotAllowed, PropertyDescriptor, PropertyType, PropertyValue, QueryKey
from gyldan_core.migrations import (
    MigrationMode, MigrationOutcome, MigrationProposal, PythonMigrationScript, canonical_json,
)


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
