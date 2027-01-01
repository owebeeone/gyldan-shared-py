"""Handle deletion through Python, the command line and the upgrade tool."""
import json
import shutil
import subprocess
import sys

import pytest
from gyldan_core import AllKeysEnum, DatabaseRefused, HandleEnum, NotAllowed, NotThere

import gyldan_shared as shared
from gyldan_shared import HandleState


def _files(root, identity):
    """Data files whose names carry this handle ID. Lock files stay behind."""
    compact = identity.replace("-", "")
    return [path for path in (root / ".gyldan").iterdir()
            if compact in path.name.replace("-", "") and path.suffix != ".lock"]


def _merged_child(main, text):
    child = main.create_handle(HandleEnum.OVERLAY)
    with child.transaction():
        child.create_record("Note", {"text": text})
    child.merge_to_parent(AllKeysEnum.ALL)
    identity = child.get_id()
    child.close()
    return identity


def _texts(handle):
    return sorted(row["properties"]["text"] for row in handle.records("Note"))


@pytest.fixture
def notes(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)
    with catalog.open(database_id=identity) as database:
        main = database.get_handle()
        with main.transaction():
            main.define_concept("Note", {"text": "string"})
    return root, identity, catalog


def test_delete_merged_child_keeps_its_values(notes):
    root, identity, catalog = notes
    with catalog.open(database_id=identity) as database:
        child = _merged_child(database.get_handle(), "kept")
        assert database.handle_state(child) is HandleState.ACTIVE
    with catalog.open(database_id=identity) as database:
        main = database.get_handle()
        assert database.unused_handles() == (child,)
        assert _files(root, child)
        result = database.delete_handle(child, wait=30)
        assert result.state is HandleState.DELETED
        assert database.delete_handle(child) == result
        assert not _files(root, child)
        assert database.pending_deletions() == {}
        assert database.handle_relationships() == ((main.get_id(), ()),)
        assert _texts(main) == ["kept"]
        with pytest.raises(DatabaseRefused, match="handle_deleted"):
            main.child_by_id(child)
        with pytest.raises(NotThere):
            database.delete_handle("00000000-0000-4000-8000-000000000009")
    with catalog.open(database_id=identity, read_only=True) as database:
        assert database.handle_state(child) is HandleState.DELETED
        assert database.handle_state("00000000-0000-4000-8000-000000000009") is HandleState.UNKNOWN
        assert _texts(database.get_handle()) == ["kept"]
        with pytest.raises(NotAllowed):
            database.delete_handle(child)


def test_refusals_name_the_reason(notes):
    _, identity, catalog = notes
    with catalog.open(database_id=identity) as database:
        main = database.get_handle()
        parent = main.create_handle(HandleEnum.OVERLAY)
        leaf = parent.create_handle(HandleEnum.COW)
        with pytest.raises(DatabaseRefused, match="main_handle"):
            database.delete_handle(main.get_id())
        with pytest.raises(DatabaseRefused, match="Delete the child handles first") as refused:
            database.delete_handle(parent.get_id())
        assert refused.value.reason == "handle_has_children"
        assert leaf.get_id() in str(refused.value)
        assert database.handle_state(parent.get_id()) is HandleState.ACTIVE
        for wait in (-1, float("nan"), True, "1"):
            with pytest.raises(ValueError):
                database.delete_handle(leaf.get_id(), wait=wait)


@pytest.mark.parametrize("replace", [False, True])
def test_held_read_checks_main_name_and_identity(notes, replace):
    root, identity, catalog = notes
    with catalog.open(database_id=identity) as database:
        child = _merged_child(database.get_handle(), "held")
        held = database.get_handle().child_by_id(child).snapshot(committed=True)
        note = held.get_instance(held.records("Note")[0]["id"])
        assert note.get_property_or("text").value == "held"
        journal = root / ".gyldan" / "alpha.jrnl"
        original = journal.rename(journal.with_suffix(".saved"))
        try:
            if replace:
                shutil.copyfile(original, journal)
            reason = "files_replaced" if replace else "journal_missing"
            with pytest.raises(DatabaseRefused, match=reason):
                note.get_property_or("text")
        finally:
            original.replace(journal)


def test_open_reader_delays_removal(notes):
    root, identity, catalog = notes
    with catalog.open(database_id=identity) as database:
        child = _merged_child(database.get_handle(), "held")
    with catalog.open(database_id=identity) as database:
        with catalog.open(database_id=identity, read_only=True) as other:
            held = other.get_handle().child_by_id(child).snapshot(committed=True)
            assert _texts(held) == ["held"]
            note = held.get_instance(held.records("Note")[0]["id"])
            assert note.get_property_or("text").value == "held"
            result = database.delete_handle(child, wait=0.2)
            assert result.state is HandleState.WAITING
            with pytest.raises(DatabaseRefused, match="handle_deleted"):
                note.get_property_or("text")
            del note
            assert database.pending_deletions() == {child: result.operation_id}
            assert _files(root, child)
            with pytest.raises(DatabaseRefused, match="handle_deleted"):
                other.get_handle().child_by_id(child)
            del held
        assert database.delete_handle(child, wait=30).state is HandleState.DELETED
        assert not _files(root, child)


def _command(root, *arguments, code=0):
    result = subprocess.run(
        [sys.executable, "-m", "gyldan_shared", "--catalog", str(root), *arguments],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == code, result.stderr
    return json.loads(result.stdout) if code == 0 else result.stderr


def test_command_line(notes):
    root, identity, catalog = notes
    with catalog.open(database_id=identity) as database:
        main = database.get_handle().get_id()
        child = _merged_child(database.get_handle(), "cli")
    assert _command(root, "handles") == [{"id": main, "parents": []},
                                         {"id": child, "parents": [main]}]
    assert _command(root, "handles-unused") == [child]
    assert _command(root, "handle-status", child)["state"] == "active"
    assert "main_handle" in _command(root, "handle-delete", main, code=1)
    deleted = _command(root, "handle-delete", child, "--wait", "30")
    assert deleted["state"] == "deleted" and deleted["operation_id"]
    assert _command(root, "handle-status", child)["state"] == "deleted"
    assert _command(root, "handles") == [{"id": main, "parents": []}]


@pytest.mark.parametrize("leftover", [False, True])
def test_upgrade_copies_a_catalog_with_deletions(notes, tmp_path, leftover):
    from gyldan_shared.journal_upgrade import main as upgrade

    root, identity, catalog = notes
    saved = tmp_path / "saved"
    with catalog.open(database_id=identity) as database:
        child = _merged_child(database.get_handle(), "survives")
    shutil.copytree(root / ".gyldan", saved)
    with catalog.open(database_id=identity) as database:
        assert database.delete_handle(child, wait=30).state is HandleState.DELETED
    if leftover:
        # An interrupted removal can leave the journal, which is not copied.
        compact = child.replace("-", "")
        journals = [path for path in saved.iterdir()
                    if compact in path.name.replace("-", "") and path.suffix != ".lock"]
        assert journals
        for path in journals:
            shutil.copy2(path, root / ".gyldan" / path.name)
    destination = tmp_path / "upgraded"
    assert upgrade([str(root), str(destination)]) == 0
    with shared.Catalog(destination).open(database_id=identity) as database:
        assert _texts(database.get_handle()) == ["survives"]
        assert database.handle_state(child) is HandleState.DELETED
        assert len(database.handle_relationships()) == 1
