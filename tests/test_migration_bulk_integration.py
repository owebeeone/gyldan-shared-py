"""Explicit bulk conversion through the installed Shared provider."""

import pytest
from gyldan import instance_id
from gyldan.migrations import (
    PythonMigrationRunner,
    configure_runner,
    run_migrations,
    stage_schema_change,
)
from gyldan_core import NotAllowed, NotThere, PropertyType, PropertyValue
from gyldan_core.errors import MigrationFailed
from gyldan_core.migrations import MigrationMode
from gyldan_shared import Catalog

from test_migration_live_binding import _displace_working_set, _root_journal
from test_migration_publication_integration import _head, _receipt, _run_records, _split_proposal


class DiscardBulk(Exception):
    pass


def test_bulk_failure_isolates_the_run_and_preserves_the_caller_attempt(native_catalog, tmp_path):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    permit = tmp_path / "conversion.txt"
    permit.write_text("allow", encoding="ascii")
    source = (
        "class SplitDuration:\n"
        "    def migrator(self, old, new):\n"
        f"        with open({str(permit)!r}, encoding='ascii') as control:\n"
        "            if control.read() == 'fail':\n"
        "                raise ValueError('local conversion refused')\n"
        "        new.whole_minutes, new.remaining_seconds = divmod(old.duration_seconds, 60)\n"
    )
    live_calls = []

    with catalog.open(database_id=identity) as storage:
        backend, handle, _, (earlier, second) = _run_records(storage, 125, 185)
        publisher = backend.get_id()
        base = backend.get_concept("MigrationRun").get_instance_id()

        class ControlledRunner(PythonMigrationRunner):
            fail_on_call = None

            def invoke(self, invocation, old, new):
                if invocation.mode is MigrationMode.LIVE:
                    transaction = backend.transaction_info()
                    assert transaction is not None
                    live_calls.append((invocation.record, transaction.attempt))
                    for run in (
                        lambda: run_migrations(handle, "MigrationRun"),
                        lambda: backend.run_migrations(base),
                        lambda: backend._core("run_migrations", base),
                    ):
                        with pytest.raises(NotAllowed, match="migration_transaction_control"):
                            run()
                    if len(live_calls) == self.fail_on_call:
                        permit.write_text("fail", encoding="ascii")
                return super().invoke(invocation, old, new)

        runner = ControlledRunner()
        configure_runner(handle, runner)
        with backend.transaction():
            derived = backend.define_concept("BulkDerivedRun", extends=("MigrationRun",))
            backend.define_concept("BulkNote", {"caption": "string"})
        with handle.transaction():
            child = handle.create("BulkDerivedRun", title="derived run", duration_seconds=245)
            note = handle.create("BulkNote", caption="original")
        earlier_id, second_id, child_id, note_id = map(instance_id, (earlier, second, child, note))
        candidates = (second_id, child_id)
        all_records = (earlier_id, *candidates)
        original = backend.get_version()
        fixed = handle.at(original)

        prepared, token = _split_proposal(handle, source)
        with handle.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
        published = backend.get_version()
        target = backend.get_instance(_head(backend)).get_property("target_schema").value

        for run in (lambda: run_migrations(handle, "MigrationRun"), lambda: backend.run_migrations(base)):
            with pytest.raises(NotAllowed, match="no_transaction"):
                run()
        assert backend.get_version() == published
        assert backend.transaction_info() is None and not live_calls

        with pytest.raises(DiscardBulk), handle.transaction():
            attempt = backend.transaction_info().attempt
            assert earlier.whole_minutes == 2
            earlier_receipt = _receipt(backend, earlier_id, target)
            note.caption = "pending"
            runner.fail_on_call = len(live_calls) + 2

            with pytest.raises(MigrationFailed, match="migration_failed") as caught:
                run_migrations(handle, "MigrationRun")
            assert live_calls[0] == (earlier_id, attempt)
            assert {record for record, _ in live_calls[1:]} == set(candidates)
            assert len(live_calls) == 3 and all(owner == attempt for _, owner in live_calls)
            assert caught.value.record_uuid == live_calls[-1][0]
            assert caught.value.phase == "execute"
            assert isinstance(caught.value.__cause__, ValueError)
            assert str(caught.value.__cause__) == "local conversion refused"
            assert backend.transaction_info().attempt == attempt
            assert backend.get_version() == published
            assert earlier.whole_minutes == 2 and _receipt(backend, earlier_id, target) == earlier_receipt
            assert backend.reading(note_id, "caption").value.value == "pending"
            for record in candidates:
                with pytest.raises(NotThere):
                    _receipt(backend, record, target)

            permit.write_text("allow", encoding="ascii")
            runner.fail_on_call = None
            assert run_migrations(handle, "MigrationRun") == 2
            assert backend.transaction_info().attempt == attempt
            assert _receipt(backend, earlier_id, target) == earlier_receipt
            discarded = tuple(_receipt(backend, record, target) for record in all_records)
            assert len(live_calls) == 5
            assert run_migrations(handle, "MigrationRun") == 0 and len(live_calls) == 5
            assert backend.get_version() == published
            raise DiscardBulk

        assert backend.get_version() == published and backend.transaction_info() is None
        assert backend.reading(note_id, "caption").value.value == "original"
        assert note.caption == "original"
        for record, receipt in zip(all_records, discarded, strict=True):
            with pytest.raises(NotThere):
                _receipt(backend, record, target)
            with pytest.raises(NotThere):
                backend.get_instance(receipt)

        with handle.transaction():
            committing = backend.transaction_info().attempt
            assert committing != attempt
            backend.get_instance(note_id).set_property("caption", PropertyValue("committed", PropertyType.STRING))
            assert backend.run_migrations(base) == 3
            assert backend.transaction_info().attempt == committing
            accepted = tuple(_receipt(backend, record, target) for record in all_records)
            assert set(accepted).isdisjoint(discarded)
            assert run_migrations(handle, "MigrationRun") == 0
        assert len(live_calls) == 8
        committed = backend.get_version()
        assert committed != published and backend.transaction_info() is None
        assert fixed.get(earlier_id).duration_seconds == 125
        assert fixed.get(child_id).duration_seconds == 245
        assert backend.get_instance(child_id).get_concept_id() == derived
        assert (earlier.whole_minutes, second.whole_minutes, child.whole_minutes) == (2, 3, 4)
        configure_runner(handle, None)
        with handle.transaction():
            assert run_migrations(handle, "MigrationRun") == 0
        assert backend.get_version() == committed and len(live_calls) == 8

    permit.write_text("fail", encoding="ascii")

    def assert_recovered(storage):
        backend = storage.get_handle("root")
        assert backend.get_version() == committed and backend.transaction_info() is None
        assert backend.reading(note_id, "caption").value.value == "committed"
        assert backend.get_instance(child_id).get_concept_id() == derived
        for record, receipt, minutes in zip(all_records, accepted, (2, 3, 4), strict=True):
            assert _receipt(backend, record, target) == receipt
            assert backend.reading(record, "whole_minutes").value.value == minutes
            assert backend.reading(record, "remaining_seconds").value.value == 5
        for receipt in discarded:
            with pytest.raises(NotThere):
                backend.get_instance(receipt)
        assert backend.at(original).reading(child_id, "duration_seconds").value.value == 245
        assert backend.transaction_info() is None

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert_recovered(reopened)
    files, working_root = _displace_working_set(path, _root_journal(path, catalog, identity), publisher)
    assert not tuple(files.glob(working_root))
    with catalog.open(database_id=identity) as rebuilt:
        assert_recovered(rebuilt)
        assert tuple(files.glob(working_root))
    assert len(live_calls) == 8
