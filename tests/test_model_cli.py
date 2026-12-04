import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest
import gyldan_shared as shared
from gyldan_shared.cli import main as cli_main


def test_native_schema_records_folders_history_and_reopen(native_catalog):
    path, identity, _, _ = native_catalog
    with shared.Catalog(path).open() as database:
        handle = database.get_handle()
        with handle.transaction():
            handle.install_folders()
        with handle.transaction():
            handle.define_concept("Book", {"title": "string", "pages": "number", "large": "bigint"},
                                  extends=("FolderEntry",))
        with handle.transaction():
            book = handle.create_record("Book", {"title": "Dune", "pages": 412,
                                                 "large": {"$bigint": str(2**100)}})
            shelf = handle.create_record("Folder", {"name": "Reading"})
            handle.add_to_folder(shelf, book)
        old = handle.change
        assert handle.record(book)["properties"]["title"] == "Dune"
        assert handle.record(book)["properties"]["large"] == {"$bigint": str(2**100)}
        assert handle.record(shelf)["keyed"]["entries"] == [{"key": book, "value": {"$ref": book}}]
        with pytest.raises(ValueError, match="abort"):
            with handle.transaction():
                handle.set(book, "title", "Not committed")
                raise ValueError("abort")
        assert handle.change == old
        with handle.transaction():
            handle.set(book, "title", "Dune Messiah")
        assert handle.at(old).record(book)["properties"]["title"] == "Dune"
        assert handle.previous_change() == old
        with pytest.raises(RuntimeError):
            handle.at(old).start_transaction()
        assert len(handle.records("Book", limit=1)) == 1
        assert handle.records("Book", offset=1) == []
        assert handle.version.layers[0].change_number == old + 1
    with pytest.raises(RuntimeError, match="closed"):
        handle.record(book)
    with shared.Catalog(path).open(database_id=identity, read_only=True) as reopened:
        view = reopened.get_handle()
        assert view.record(book)["properties"]["title"] == "Dune Messiah"
        assert view.at(old).record(book)["properties"]["title"] == "Dune"


def test_cli_real_native_database_across_processes(native_catalog, tmp_path):
    path, _, _, _ = native_catalog
    # The cross-platform native fixture seeds an unready root journal, not a
    # completed database creation. Bootstrap through the public writable API.
    with shared.Catalog(path).open() as database:
        database.get_handle()
    def run(*args, ok=True):
        result = subprocess.run([sys.executable, "-m", "gyldan_shared", "--catalog", str(path),
                                 "--database", "alpha", *args], capture_output=True, text=True,
                                encoding="utf-8", timeout=60)
        assert (result.returncode == 0) == ok, result.stderr
        return json.loads(result.stdout) if ok else result
    assert len(run("databases")) == 1
    assert {r["properties"]["name"] for r in run("concepts")} >= {"concept", "property"}
    run("define", "Note", "--properties", '{"text":"string"}')
    source = tmp_path / "note.json"
    source.write_text('{"text":"hello"}', encoding="utf-8")
    created = run("add", "Note", "--file", str(source))
    identity, change = created["id"], created["change"]
    assert run("list", "Note")[0]["id"] == identity
    run("set", identity, "--values", '{"text":"updated"}')
    assert run("show", identity)["properties"]["text"] == "updated"
    assert run("show", identity, "--at", str(change))["properties"]["text"] == "hello"
    assert run("show", identity, "--at", "previous")["properties"]["text"] == "hello"
    assert run("versions")[0] == change + 1
    before = run("info")["version"]
    run("add", "Note", "--values", '{"unknown":1}', ok=False)
    assert run("info")["version"] == before
    run("add", "Note", "--values", '{"text":"a","text":"b"}', ok=False)
    assert run("info")["version"] == before
    run("folders-install")
    run("define", "Entry", "--extends", "FolderEntry")
    entry = run("add", "Entry", "--values", '{"name":"One"}')["id"]
    folder = run("folder-create", "Shelf")["id"]
    run("folder-add", folder, entry)
    assert run("show", folder)["keyed"]["entries"][0]["value"] == {"$ref": entry}
    run("folder-remove", folder, entry)
    assert "entries" not in run("show", folder)["keyed"]


def test_cli_binary64_values_and_keys(native_catalog, tmp_path, capsys):
    path, _, _, _ = native_catalog

    def invalid_constant(token):
        pytest.fail(f"output contains nonstandard JSON constant {token}")

    def run(*args, error=None):
        status = cli_main(["--catalog", str(path), "--database", "alpha", *args])
        out, err = capsys.readouterr()
        if error is not None:
            assert status == 1 and not out
            assert error in err
            return
        assert status == 0, err
        return json.loads(out, parse_constant=invalid_constant)

    catalog = shared.Catalog(path)
    with catalog.open() as database:
        database.get_handle()
    negative_inf = {"$real": "fff0000000000000"}
    positive_inf = {"$real": "7ff0000000000000"}
    tagged_nan = {"$real": "fff8000000000123"}
    nan = struct.unpack(">d", bytes.fromhex(tagged_nan["$real"]))[0]
    concept = run("define", "Reading", "--properties", json.dumps({
        "value": "number",
        "label": "string",
        "floor": {"property_type": "number", "default": negative_inf},
        "samples": {"property_type": "number", "shape": "map"},
    }))["id"]
    fields = run("show", concept)["keyed"]["properties"]
    floor_id = next(field["value"]["$ref"] for field in fields if field["key"] == "floor")
    assert run("show", floor_id)["properties"]["default"] == negative_inf
    identity = run("add", "Reading", "--values", '{"value":-0.0,"label":"original"}')["id"]
    assert struct.pack(">d", run("show", identity)["properties"]["value"]).hex() == "8000000000000000"
    before = run("info")["version"]

    overflow = "outside the finite binary64 range"
    run("set", identity, "--values", '{"label":"changed","value":1e400}', error=overflow)
    source = tmp_path / "overflow.json"
    source.write_text('{"value":-1e400}', encoding="utf-8")
    run("add", "Reading", "--file", str(source), error=overflow)
    run("define", "Overflow", "--properties", '{"n":{"property_type":"number","default":1e400}}', error=overflow)
    run("remove-property", identity, "samples", "--key", "1e400", error=overflow)
    run("set", identity, "--values", '{"value":NaN}', error="nonstandard JSON number")
    run("set", identity, "--values", '{"value":{"$real":"0000000000000000"}}',
        error="$real must represent a nonfinite binary64 value")
    run("set", identity, "--values", '{"value":{"$real":"nan"}}',
        error="$real must contain exactly 16 hexadecimal digits")
    assert run("info")["version"] == before
    assert run("show", identity)["properties"]["label"] == "original"

    with catalog.open() as database:
        handle = database.get_handle()
        with handle.transaction():
            handle.set(identity, "value", nan)
            handle.set(identity, "floor", float("-inf"))
            handle.set(identity, "samples", float("-inf"), key=float("inf"))

    record = run("show", identity)
    assert record["properties"]["value"] == tagged_nan
    assert record["properties"]["floor"] == negative_inf
    assert record["keyed"]["samples"] == [{"key": positive_inf, "value": negative_inf}]
    assert run("list", "Reading") == [record]

    copied = run("add", "Reading", "--values", json.dumps(record["properties"]))["id"]
    run("set", copied, "--values", json.dumps({"floor": positive_inf}))
    run("remove-property", identity, "samples", "--key", json.dumps(positive_inf))
    assert "samples" not in run("show", identity)["keyed"]
    with catalog.open(read_only=True) as database:
        copied_values = database.get_handle().record(copied)["properties"]
        assert struct.pack(">d", copied_values["value"]).hex() == tagged_nan["$real"]
        assert copied_values["floor"] == float("inf")


def test_cli_help_and_argument_errors_do_not_load_native():
    code = "from gyldan_shared.cli import parser; import sys; parser().format_help(); assert 'gyldan_shared._native' not in sys.modules"
    subprocess.run([sys.executable, "-I", "-c", code], check=True, timeout=30)
    script = Path(sys.executable).parent / ("gyldan-shared.exe" if os.name == "nt" else "gyldan-shared")
    result = subprocess.run([str(script), "--help"], check=True, capture_output=True, text=True, timeout=30)
    assert "folders-install" in result.stdout and "versions" in result.stdout


def test_writable_session_honors_pending_record_budget(native_catalog):
    path, _, _, _ = native_catalog
    catalog = shared.Catalog(path)
    with catalog.open() as database:
        handle = database.get_handle()
        with handle.transaction():
            handle.define_concept("Note", {"text": "string"})
        before = handle.version

    content = "n" * (12 << 10)
    with catalog.open(max_pending_record_bytes=8 << 10) as database:
        handle = database.get_handle()
        with pytest.raises(RuntimeError, match="pending record limit exceeded"):
            with handle.transaction():
                handle.create_record("Note", {"text": content})
        assert handle.version == before

    with catalog.open(max_pending_transactions=1, max_pending_record_bytes=64 << 10) as database:
        handle = database.get_handle()
        with handle.transaction():
            note = handle.create_record("Note", {"text": content})
        assert handle.record(note)["properties"]["text"] == content


def test_cli_create_new_database(tmp_path, filesystem_at):
    root = tmp_path / "new-catalog"
    filesystem = filesystem_at(tmp_path)
    result = subprocess.run([sys.executable, "-m", "gyldan_shared", "--catalog", str(root),
                             "--max-pending-transactions", "1", "--max-pending-record-bytes", "1048576",
                             "create", "books"],
                            capture_output=True, text=True, timeout=300)
    if filesystem not in (None, "NTFS"):
        assert result.returncode == 1 and not result.stdout
        assert result.stderr.startswith("gyldan-shared: ")
        assert shared.Catalog(root).databases() == []
        with pytest.raises(OSError) as failure:
            shared.Catalog(tmp_path / "api-refusal").create("books")
        error = failure.value
        assert error.operation == "sync_folder" and error.unsupported_capability
        assert error.filename
        return
    result.check_returncode()
    identity = json.loads(result.stdout)["database_id"]
    with shared.Catalog(root).open(name="books", read_only=True) as database:
        assert database.database_id() == identity
        assert database.get_handle().records("concept")
    example = Path(__file__).resolve().parents[1] / "docs/examples/books.py"
    subprocess.run([sys.executable, str(example), str(tmp_path / "example")],
                   check=True, capture_output=True, text=True, timeout=300)
