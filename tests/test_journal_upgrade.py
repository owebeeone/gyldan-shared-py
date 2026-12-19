"""Explicit upgrade of earlier native journal formats."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from stat import S_IWRITE
import subprocess

import pytest

from gyldan import ObjectHandle, instance_id, query
from gyldan_core import (DatabaseRefused, HandleEnum, NotAllowed, NotAcceptable, PropertyKey,
                         SchemaChanged, TransactionStatus, Version)
from gyldan_shared import Catalog, TreeLayout, journal_upgrade
from gyldan_shared.cli import main as shared_main
from gyldan_shared.journal_upgrade import main
from test_core_provider import header_layout


@pytest.mark.parametrize("hex_path", ["f", "aZ", " 1", "+f", "-1", "0x"])
def test_native_upgrade_rejects_malformed_hex_path(tmp_path, hex_path):
    suffix = ".exe" if os.name == "nt" else ""
    native = Path(journal_upgrade.__file__).with_name(f"gyldan-journal-upgrade-native{suffix}")
    destination = tmp_path / "destination"
    layout = TreeLayout()
    result = subprocess.run(
        [str(native), hex_path, destination.as_posix().encode("utf-8").hex(), "-", "-",
         str(layout.bplus_node_size), str(layout.radix_node_size), "0", "-", "-", "-", "-"],
        check=False, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1
    assert "Invalid path passed to journal converter." in result.stderr
    assert not destination.exists()


def _closed_catalog(tmp_path, fixture_name):
    fixture = Path(__file__).parent / "fixtures" / fixture_name
    expected = json.loads((fixture / "expected.json").read_text(encoding="utf-8"))
    source = tmp_path / "source-λ"
    files = source / ".gyldan"
    files.mkdir(parents=True)
    for relative in expected["journal_files"]:
        shutil.copyfile(fixture / Path(relative).name, source / relative)
    identity = expected["database_id"].replace("-", "")
    (files / f".gyldan-{identity}-open.lock").touch()
    return source, expected


@pytest.fixture
def legacy_catalog(tmp_path):
    return _closed_catalog(tmp_path, "journal-v1")


def _catalog_bytes(source, *, include_coordination=True):
    return {path.name: sha256(path.read_bytes()).hexdigest()
            for path in (source / ".gyldan").iterdir()
            if path.is_file() and (include_coordination or path.suffix != ".lock")}


def _source_entries(source):
    # Opening and closing a POSIX lock file here can release the live catalog's lock.
    return {
        path.relative_to(source): (
            sha256(path.read_bytes()).hexdigest() if path.suffix != ".lock" and path.is_file() else None
        )
        for path in source.rglob("*")
    }


def _values(handle, record):
    obj = ObjectHandle(handle).get(record)
    return {"label": obj.label, "list": list(obj.samples),
            "map": sorted([key.value, value] for key, value in obj.scores.items())}


def _version(handle):
    return [[layer.handle_uuid, layer.change_number] for layer in handle.get_version().layers]


def _check_history(database, expected):
    assert database.database_id() == expected["database_id"]
    root = database.get_handle("main")
    handles = {handle.get_id(): handle for handle in (root, *root.iterator())}
    assert set(handles) == set(expected["views"])
    for handle_id, view in expected["views"].items():
        assert _version(handles[handle_id]) == view["version"]
        assert _values(handles[handle_id], expected["record_id"]) == view["values"]
    earlier = root.at(expected["older_version"][0][1])
    assert _version(earlier) == expected["older_version"]
    assert _values(earlier, expected["record_id"]) == expected["older_values"]
    return root


def _map_keys(handle, record):
    return [key.value for key in ObjectHandle(handle).get(record).scores.keys()]


@pytest.mark.parametrize("rebuild", [False, True])
def test_upgrade_preserves_recorded_map_placements_from_format_2(tmp_path, rebuild):
    source, expected = _closed_catalog(tmp_path, "journal-v2")
    hashes = _catalog_bytes(source)
    for path, digest in expected["journal_files"].items():
        assert hashes[Path(path).name] == digest
        assert _record_encoding((source / path).read_bytes()) == 2

    for read_only in (False, True):
        with pytest.raises(DatabaseRefused, match="Run gyldan-journal-upgrade") as refusal:
            Catalog(source).open(name="legacy", read_only=read_only)
        assert refusal.value.reason == "journal_upgrade_required"

    destination = tmp_path / "upgraded"
    arguments = [str(source), str(destination)]
    if rebuild:
        arguments.append("--rebuild-segments")
    files = destination / ".gyldan"
    try:
        assert main(arguments) == 0
        assert {_record_encoding(path.read_bytes()) for path in files.glob("*.jrnl")} == {5}
        assert _catalog_bytes(source) == hashes
        with Catalog(destination).open(name="legacy", read_only=rebuild) as database:
            root = _check_history(database, expected)
            record = expected["record_id"]
            for handle in (root, *root.iterator()):
                assert _map_keys(handle, record) == expected["views"][handle.get_id()]["map_keys"]
            earlier = root.at(expected["older_version"][0][1])
            assert _map_keys(earlier, record) == expected["older_map_keys"]
    finally:
        for path in files.glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)


def test_upgrade_and_recover_a_real_legacy_catalog(tmp_path, legacy_catalog):
    source, expected = legacy_catalog
    hashes = _catalog_bytes(source)
    for path, digest in expected["journal_files"].items():
        assert hashes[Path(path).name] == digest

    for read_only in (False, True):
        with pytest.raises(DatabaseRefused, match="Run gyldan-journal-upgrade") as refusal:
            Catalog(source).open(name="legacy", read_only=read_only)
        assert refusal.value.reason == "journal_upgrade_required"
    assert _catalog_bytes(source) == hashes

    destination = tmp_path / "upgraded-λ"
    assert main([str(source), str(destination), "--database", "legacy"]) == 0
    converted_bytes = _catalog_bytes(destination)
    assert {name for name in converted_bytes if name.endswith(".jrnl")} == {
        Path(path).name for path in expected["journal_files"]
    }
    assert {_record_encoding(path.read_bytes())
            for path in (destination / ".gyldan").glob("*.jrnl")} == {5}
    assert not list((destination / ".gyldan").glob("*.root.gyldan"))
    assert _catalog_bytes(source) == hashes

    # An occupied destination keeps the same journal set.
    assert main([str(source), str(destination)]) == 1
    assert _catalog_bytes(destination) == converted_bytes

    record = expected["record_id"]
    with Catalog(destination).open(name="legacy") as database:
        root = _check_history(database, expected)
        seeded = _map_keys(root, record)
        assert set(seeded) == {"a", "b", "z"}
        objects = ObjectHandle(root)
        with objects.transaction():
            scores = objects.get(record).scores
            scores["a"] = 19
            scores["!"] = 31
        assert _map_keys(root, record) == [*seeded, "!"]
        with objects.transaction():
            scores = objects.get(record).scores
            scores["a"] = scores.pop("a")
        order = [key for key in seeded if key != "a"] + ["!", "a"]
        assert _map_keys(root, record) == order

    # Displace every working set and let the same current journals rebuild it.
    derived = tuple((destination / ".gyldan").glob("*.w*.gyldan"))
    assert sum(path.name.endswith(".root.gyldan") for path in derived) == len(expected["views"])
    displaced = tmp_path / "displaced"
    displaced.mkdir()
    for path in derived:
        moved = path.rename(displaced / path.name)
        moved.chmod(S_IWRITE)
    with Catalog(destination).open(name="legacy") as database:
        root = database.get_handle("main")
        assert _map_keys(root, record) == order
        historical = root.at(expected["views"][root.get_id()]["version"][0][1])
        assert _values(historical, record) == expected["views"][root.get_id()]["values"]
        children = {child.get_id(): child for child in root.iterator()
                    if child.get_id() != root.get_id()}
        assert set(children) == set(expected["views"]) - {root.get_id()}
        for child in children.values():
            assert _version(child)[0][1] == expected["views"][child.get_id()]["version"][0][1]
    for path in (destination / ".gyldan").glob("*.w*.gyldan"):
        path.chmod(S_IWRITE)
    assert _catalog_bytes(source) == hashes


def test_upgrade_with_eager_recovery(tmp_path, legacy_catalog):
    source, expected = legacy_catalog
    original = _catalog_bytes(source)
    destination = tmp_path / "eager"
    assert main([str(source), str(destination), "--rebuild-segments"]) == 0
    try:
        with Catalog(destination).open(name="legacy", read_only=True) as database:
            _check_history(database, expected)
        assert _catalog_bytes(source) == original
    finally:
        for path in (destination / ".gyldan").glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)


def test_failed_eager_recovery_keeps_the_converted_journals(
    tmp_path, legacy_catalog, monkeypatch, capsys
):
    source, expected = legacy_catalog
    destination = tmp_path / "recovery-retry"

    def fail(self, *, max_pending_transactions, max_pending_record_bytes,
             max_decode_record_bytes, max_decode_string_bytes, **kwargs):
        assert max_pending_transactions == 1
        assert max_pending_record_bytes == 1 << 20
        assert max_decode_record_bytes == 16 << 20
        assert max_decode_string_bytes == 8 << 20
        raise OSError("scratch recovery error")

    with monkeypatch.context() as patch:
        patch.setattr(Catalog, "open", fail)
        assert main([str(source), str(destination), "--rebuild-segments",
                     "--max-pending-transactions", "1", "--max-pending-record-bytes", "1048576",
                     "--max-decode-record-bytes", str(16 << 20),
                     "--max-decode-string-bytes", str(8 << 20)]) == 1
    output = capsys.readouterr()
    assert "the destination journals are ready, but segment recovery failed" in output.err
    with Catalog(destination).open(name="legacy") as database:
        _check_history(database, expected)
    for path in (destination / ".gyldan").glob("*.w*.gyldan"):
        path.chmod(S_IWRITE)


@pytest.mark.parametrize(("budget", "tight", "normal", "diagnostic"), [
    ("items", 40, 5000, "40-item decode limit"),
    ("record-bytes", 8, 16 << 20, "8-byte logical document limit"),
    ("string-bytes", 8, 8 << 20, "8-byte string limit"),
])
def test_decode_budget_reports_retry_and_is_used_by_ordinary_recovery(
    tmp_path, legacy_catalog, capfd, budget, tight, normal, diagnostic
):
    source, expected = legacy_catalog
    original = _catalog_bytes(source)
    destination = tmp_path / "recovery-budget"
    args = [str(source), str(destination)]
    flag = f"--max-decode-{budget}"
    keyword = flag.removeprefix("--").replace("-", "_")
    assert main([*args, flag, str(tight)]) == 1
    message = capfd.readouterr().err
    assert f"exceeds the {diagnostic}" in message
    assert f"Retry with {flag} N" in message
    assert not destination.exists()
    assert _catalog_bytes(source) == original

    assert main([*args, flag, str(normal)]) == 0
    with pytest.raises(DatabaseRefused, match=diagnostic) as refusal:
        Catalog(destination).open(name="legacy", **{keyword: tight})
    assert refusal.value.reason == "journal_decode_limit"
    arguments = ["--catalog", str(destination), "--database", "legacy"]
    set_label = ["set", expected["record_id"], "--values", '{"label": "CLI recovery"}']
    assert shared_main([*arguments, flag, str(tight), *set_label]) == 1
    assert diagnostic in capfd.readouterr().err
    assert shared_main([*arguments, flag, str(normal), *set_label]) == 0
    try:
        with Catalog(destination).open(name="legacy", **{keyword: normal}) as database:
            assert _values(database.get_handle(), expected["record_id"])["label"] == "CLI recovery"
    finally:
        for path in (destination / ".gyldan").glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)


def test_pending_record_budget_reports_retry_and_is_used_by_ordinary_recovery(
    tmp_path, legacy_catalog, capfd
):
    source, expected = legacy_catalog
    original = _catalog_bytes(source)
    destination = tmp_path / "recovery-assembly-budget"
    args = [str(source), str(destination), "--max-pending-transactions", "1"]
    assert main([*args, "--max-pending-record-bytes", "1"]) == 1
    message = capfd.readouterr().err
    assert "pending record limit exceeded" in message
    assert "Retry with a higher --max-pending-record-bytes limit" in message
    assert not destination.exists()
    assert _catalog_bytes(source) == original

    assert main([*args, "--max-pending-record-bytes", "1048576"]) == 0
    with pytest.raises(RuntimeError, match="pending record limit exceeded"):
        Catalog(destination).open(name="legacy", max_pending_record_bytes=1)
    try:
        with Catalog(destination).open(
            name="legacy", max_pending_transactions=1, max_pending_record_bytes=1 << 20
        ) as database:
            _check_history(database, expected)
    finally:
        for path in (destination / ".gyldan").glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)


@pytest.mark.parametrize("rebuild", [False, True])
def test_upgrade_uses_requested_segment_and_node_sizes(tmp_path, legacy_catalog, rebuild, capfd):
    source, expected = legacy_catalog
    original = _catalog_bytes(source)
    destination = tmp_path / "layout"
    arguments = [str(source), str(destination)]
    assert main([*arguments, "--segment-size", "12345"]) == 1
    assert "--segment-size must be a supported multiple" in capfd.readouterr().err
    assert not destination.exists()

    capacity = 512 * 1024
    layout = TreeLayout(bplus_node_size=9, radix_node_size=48)
    arguments += ["--segment-size", str(capacity), "--bplus-node-size", "9", "--radix-node-size", "48"]
    if rebuild:
        arguments.append("--rebuild-segments")
    assert main(arguments) == 0
    files = destination / ".gyldan"
    options = {"read_only": True} if rebuild else {
        "segment_size": capacity, "default_tree_layout": layout,
    }
    if not rebuild:
        assert not list(files.glob("*.root.gyldan"))
    try:
        with Catalog(destination).open(name="legacy", **options) as database:
            _check_history(database, expected)
        roots = tuple(files.glob("*.root.gyldan"))
        assert len(roots) == len(expected["views"])
        for path in roots:
            assert header_layout(path) == (9, 48)
            with path.open("rb") as stream:
                stream.seek(24)
                common_size = int.from_bytes(stream.read(4), "big")
                stream.seek(common_size + 8)
                assert int.from_bytes(stream.read(8), "big") == capacity
        assert _catalog_bytes(source) == original
    finally:
        for path in files.glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)


def _record_encoding(data):
    kind_header = int.from_bytes(data[24:28], "big")
    return int.from_bytes(data[kind_header + 36:kind_header + 40], "big")


def _set_record_encoding(data, version):
    kind_header = int.from_bytes(data[24:28], "big")
    checksum = kind_header + 60
    data[kind_header + 36:kind_header + 40] = version.to_bytes(4, "big")
    crc32c = 0xFFFFFFFF
    for value in data[kind_header:checksum]:
        crc32c ^= value
        for _ in range(8):
            crc32c = (crc32c >> 1) ^ (0x82F63B78 if crc32c & 1 else 0)
    data[checksum:checksum + 4] = (crc32c ^ 0xFFFFFFFF).to_bytes(4, "big")


def test_upgrade_refuses_v3_bytes_in_v2_journal(tmp_path, capfd):
    source = tmp_path / "source"
    files = source / ".gyldan"
    destination = tmp_path / "destination"
    files.mkdir(parents=True)
    try:
        # Use a real records-3 writer. A records-4 Begin already has a
        # different wire layout before the bytes-valued SetStore.
        journal = files / "legacy.jrnl"
        fixture = Path(__file__).parent / "fixtures" / "journal-v3"
        shutil.copyfile(fixture / journal.name, journal)
        data = bytearray(journal.read_bytes())
        assert _record_encoding(data) == 3
        _set_record_encoding(data, 2)
        journal.write_bytes(data)
        assert main([str(source), str(destination), "--offline-copy"]) == 1
        assert "byte string value in older journal format" in capfd.readouterr().err
        assert not destination.exists()
    finally:
        for path in files.glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)


@pytest.mark.parametrize(("damage", "reason", "message"), [
    (False, "unsupported_format", "Unrecognized source journal format"),
    (True, "journal_damaged", "Damaged source journal"),
])
def test_upgrade_refuses_unknown_or_damaged_journal(
    tmp_path, legacy_catalog, capfd, damage, reason, message
):
    source, _ = legacy_catalog
    journal = source / ".gyldan" / "legacy.jrnl"
    data = bytearray(journal.read_bytes())
    if damage:
        kind_header = int.from_bytes(data[24:28], "big")
        data[kind_header + 60] ^= 0x01
    else:
        _set_record_encoding(data, 101)
    journal.write_bytes(data)
    hashes = _catalog_bytes(source)
    with pytest.raises(DatabaseRefused) as refusal:
        Catalog(source).open(name="legacy")
    assert refusal.value.reason == reason
    destination = tmp_path / "destination"
    assert main([str(source), str(destination), "--database", "legacy"]) == 1
    assert message in capfd.readouterr().err
    assert _catalog_bytes(source) == hashes
    assert not destination.exists()


@pytest.fixture
def mixed_catalog(legacy_catalog):
    source, expected = legacy_catalog
    with Catalog(source).create("modern") as database:
        identity = database.database_id()
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        with objects.transaction():
            objects.create("concept", name="UpgradeModernProbe")
        version = _version(root)
    return source, expected, identity, version


@pytest.mark.parametrize("rebuild", [False, True])
def test_upgrade_all_databases_and_keep_current_journals(tmp_path, mixed_catalog, rebuild):
    source, expected, identity, version = mixed_catalog
    originals = _catalog_bytes(source)
    destination = tmp_path / "all"
    arguments = [str(source), str(destination)]
    if rebuild:
        arguments.append("--rebuild-segments")
    assert main(arguments) == 0
    files = destination / ".gyldan"
    if not rebuild:
        assert not list(files.glob("*.root.gyldan"))
    try:
        target = Catalog(destination)
        assert {info.name for info in target.databases()} == {"legacy", "modern"}
        with target.open(name="legacy", read_only=rebuild) as database:
            _check_history(database, expected)
        with target.open(name="modern", read_only=rebuild) as database:
            assert database.database_id() == identity
            assert _version(database.get_handle("main")) == version
        assert _catalog_bytes(destination)["modern.jrnl"] == originals["modern.jrnl"]
        assert _catalog_bytes(source) == originals
    finally:
        for path in files.glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)
        for path in (source / ".gyldan").glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)


def test_upgrade_all_refuses_an_unknown_database_before_publishing(
    tmp_path, mixed_catalog, capfd
):
    source, _, _, _ = mixed_catalog
    journal = source / ".gyldan" / "modern.jrnl"
    data = bytearray(journal.read_bytes())
    _set_record_encoding(data, 101)
    journal.write_bytes(data)
    hashes = _catalog_bytes(source)
    destination = tmp_path / "all"
    assert main([str(source), str(destination)]) == 1
    assert "Unrecognized source journal format" in capfd.readouterr().err
    assert not destination.exists()
    assert _catalog_bytes(source) == hashes

    assert main([str(source), str(destination), "--database", "legacy"]) == 0
    assert {info.name for info in Catalog(destination).databases()} == {"legacy"}
    assert _catalog_bytes(source) == hashes
    for path in (source / ".gyldan").glob("*.w*.gyldan"):
        path.chmod(S_IWRITE)


@pytest.fixture
def legacy_lifecycle(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "journal-v1-lifecycle"
    expected = json.loads((fixture / "expected.json").read_text(encoding="utf-8"))
    source = tmp_path / "old"
    storage = source / ".gyldan"
    storage.mkdir(parents=True)
    for name, checksum in expected["journals"].items():
        path = storage / name
        shutil.copyfile(fixture / name, path)
        assert sha256(path.read_bytes()).hexdigest() == checksum
    return source, expected, fixture


def _check_lifecycle(path, expected, read_only):
    with Catalog(path).open(name="lifecycle", read_only=read_only) as database:
        assert database.database_id() == expected["root_id"]
        root = database.get_handle()
        handles = {handle.get_id(): handle for handle in root.iterator()}
        closed = {merge["id"] for merge in expected["closed"].values()}
        assert set(handles) == {root.get_id(), *expected["adopted"], *closed}
        assert {identity for identity, handle in handles.items() if handle.is_closed()} == closed
        assert all(_version(handles[child])[0][1] == 0 for child in expected["adopted"])
        for order, merge in expected["closed"].items():
            assert (merge["id"] < root.get_id()) == (order == "before")
            before_close = ObjectHandle(root.at(merge["root_change"]))
            assert before_close.get(expected["record"]).label == order
            outcome = database.transaction_outcome(merge["id"], merge["attempt"])
            assert outcome.status is TransactionStatus.COMMITTED
            assert outcome.change_number == 1
        assert ObjectHandle(root).get(expected["record"]).sequence == expected["sequence"]


@pytest.mark.parametrize("rebuild", [False, True])
def test_upgrade_preserves_lifecycle_and_empty_databases(tmp_path, legacy_lifecycle, rebuild):
    source, expected, _ = legacy_lifecycle
    with Catalog(source).create("empty-current") as database:
        current_id = database.database_id()
    originals = _source_entries(source)
    first = tmp_path / "converted"
    second = tmp_path / "copied"
    recovery = ["--rebuild-segments"] if rebuild else []

    try:
        assert main([str(source), str(first), "--offline-copy", *recovery]) == 0
        assert _source_entries(source) == originals
        assert not (first / ".gyldan" / expected["orphan_journal"]).exists()
        assert {info.name for info in Catalog(first).databases()} == {
            "lifecycle", "empty-v1", "empty-current",
        }

        # A journals-only output contains no database-open locks. It is also
        # a complete source for an offline copy of current-format journals.
        # A header-only journal has identical framing in both encodings.
        orphan = expected["orphan_journal"]
        prepared = bytearray((source / ".gyldan" / orphan).read_bytes())
        _set_record_encoding(prepared, 5)
        (first / ".gyldan" / orphan).write_bytes(prepared)
        ready = _catalog_bytes(first)
        assert main([str(first), str(second), "--offline-copy", *recovery]) == 0
        assert _catalog_bytes(first) == ready
        copied = _catalog_bytes(second)
        assert orphan not in copied
        for name, digest in ready.items():
            if name.endswith(".jrnl") and name != orphan:
                assert copied[name] == digest

        for output in (first, second):
            _check_lifecycle(output, expected, read_only=rebuild)
            for name, identity in (("empty-v1", expected["empty_id"]), ("empty-current", current_id)):
                journal = output / ".gyldan" / f"{name}.jrnl"
                empty_bytes = journal.read_bytes()
                assert len(empty_bytes) == (source / ".gyldan" / journal.name).stat().st_size
                with Catalog(output).open(name=name) as database:
                    assert database.database_id() == identity
                    assert journal.read_bytes() == empty_bytes
                    assert database.get_handle().get_id() == identity
                assert journal.stat().st_size > len(empty_bytes)
        assert _source_entries(source) == originals
    finally:
        for catalog in (source, first, second):
            for path in (catalog / ".gyldan").glob("*.w*.gyldan"):
                path.chmod(S_IWRITE)


@pytest.mark.parametrize("committed_orphan", [False, True])
def test_upgrade_refuses_incomplete_committed_adoption(
    tmp_path, legacy_lifecycle, committed_orphan, capfd
):
    source, expected, fixture = legacy_lifecycle
    storage = source / ".gyldan"
    if committed_orphan:
        shutil.copyfile(fixture / "orphan-with-commit.bin", storage / expected["orphan_journal"])
        message = "adoption for child journal history"
    else:
        child = expected["adopted"][0].replace("-", "")
        (storage / f"lifecycle.u{child}.jrnl").unlink()
        message = "missing a committed child journal"
    original = _source_entries(source)
    destination = tmp_path / "incomplete"
    assert main([str(source), str(destination), "--offline-copy"]) == 1
    assert message in capfd.readouterr().err
    assert not destination.exists()
    assert _source_entries(source) == original


def _alias_folder(alias, target):
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("Directory aliases are unavailable")
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(target)],
                                capture_output=True, check=False)
        if result.returncode:
            pytest.skip("Directory aliases are unavailable")


@pytest.mark.parametrize("via_alias", [False, True])
def test_upgrade_refuses_a_destination_inside_source(tmp_path, via_alias, capfd):
    source = tmp_path / "source"
    storage = source / ".gyldan"
    with Catalog(source).create("current") as database:
        root_id = database.get_handle().get_id()
    parent = storage
    if via_alias:
        parent = tmp_path / "alias"
        _alias_folder(parent, storage)
    original = _source_entries(source)
    destination = parent / "nested"
    assert main([str(source), str(destination)]) == 1
    assert "outside the source catalog" in capfd.readouterr().err
    assert not destination.exists()
    assert _source_entries(source) == original
    assert main([str(source), str(tmp_path / "sibling")]) == 0
    with Catalog(source).open(name="current", read_only=True) as database:
        assert database.get_handle().get_id() == root_id
    assert _source_entries(source) == original


def test_upgrade_requires_offline_opt_in_and_still_checks_existing_locks(
    tmp_path, legacy_lifecycle, capfd
):
    legacy, _, _ = legacy_lifecycle
    original = _source_entries(legacy)
    destination = tmp_path / "needs-offline"
    assert main([str(legacy), str(destination)]) == 1
    assert "Use --offline-copy" in capfd.readouterr().err
    assert not destination.exists()
    assert _source_entries(legacy) == original

    live = tmp_path / "live"
    with Catalog(live).create("current") as database:
        database.get_handle()
        original = _source_entries(live)
        for flags in ([], ["--offline-copy"]):
            assert main([str(live), str(destination), *flags]) == 1
            assert "Source catalog is in use" in capfd.readouterr().err
            assert not destination.exists()
        assert _source_entries(live) == original


def _legacy_coordinates(token):
    return [[layer.handle_uuid, str(layer.change_number)] for layer in Version.from_text(token).layers]


def _compare_evidence(actual, expected):
    unpacked = [{**row, "version": _legacy_coordinates(row["version"])} for row in actual]
    def ordered(rows):
        return sorted(json.dumps(row, sort_keys=True) for row in rows)
    assert ordered(unpacked) == ordered(expected)


def test_records_3_captures_merges_and_migrations(tmp_path, capfd):
    source, expected = _closed_catalog(tmp_path, "journal-v3")
    original = _source_entries(source)
    for path, digest in expected["journal_files"].items():
        data = (source / path).read_bytes()
        assert sha256(data).hexdigest() == digest and _record_encoding(data) == 3
    for read_only in (False, True):
        with pytest.raises(DatabaseRefused, match="Run gyldan-journal-upgrade") as refusal:
            Catalog(source).open(name="legacy", read_only=read_only)
        assert refusal.value.reason == "journal_upgrade_required"
    assert _source_entries(source) == original

    destination = tmp_path / "converted"
    assert main([str(source), str(destination), "--offline-copy"]) == 0
    assert "Converted merges supply no source ordering evidence" in capfd.readouterr().out
    assert _source_entries(source) == original
    storage = destination / ".gyldan"
    assert not list(storage.glob("*.gyldan"))
    assert {_record_encoding(path.read_bytes()) for path in storage.glob("*.jrnl")} == {5}
    catalog = Catalog(destination)
    try:
        with catalog.open(name="legacy") as database:
            root = database.get_handle("root")
            handles = {handle.get_id(): handle for handle in root.iterator()}
            branch, leaf = (handles[expected[key]] for key in ("branch", "leaf"))
            fixed = leaf.at(expected["layers"][0][1])
            assert _version(fixed) == expected["layers"]
            record = expected["record"]
            objects = ObjectHandle(fixed)
            assert objects.get(record).x == expected["x"]
            assert [[key.value, value] for key, value in objects.get(record).scores.items()] == expected["scores"]
            selection = query(objects.get_class("Sample"))
            assert [instance_id(obj) for obj in selection.where(selection.x == 1)] == expected["query"]
            assert [list(row) for row in fixed._core("changes_touching", [(record, "x", None)])] == expected["changes_touching_x"]
            assert root.get_store_property("bytes").value == bytes([0, 255])

            with branch.transaction():
                branch.set(record, "z", 2)
            branch.merge_to_parent({PropertyKey(record, "z", None)}, parent=root)
            with root.transaction():
                root.set(record, "x", 4)
            assert ObjectHandle(leaf).get(record).x == 4
            assert objects.get(record).x == expected["x"]

        migration = expected["migration"]
        with catalog.open(name="migrations") as database:
            root = database.get_handle("root")
            transition = root.get_instance(migration["head"])
            assert transition.get_property("assessment_digest").value == migration["assessment_digest"]
            schema = root.get_instance(migration["target"])
            assert schema.get_property("format").value == "gyldan.migration_schema.v2"
            assert _legacy_coordinates(schema.get_property("view").value) == migration["target_view"]
            for identity, digests in migration["bindings"].items():
                binding = root.get_instance(identity)
                assert binding.get_property("format").value == "gyldan.migration_binding.v2"
                assert _legacy_coordinates(binding.get_property("source_version").value) == digests["source_version"]
                for name in ("topology_digest", "scan_digest"):
                    assert binding.get_property(name).value == digests[name]
            receipt = root.get_instance(migration["receipt"])
            assert receipt.get_property("format").value == "gyldan.migration_applied.v2"
            assert _legacy_coordinates(receipt.get_property("source_version").value) == migration["receipt_source"]
            for name, old in migration["evidence"].items():
                _compare_evidence(json.loads(receipt.get_property(name).value), old)
            assert root.reading(migration["record"], "whole_minutes").value.value == 2

        retained = expected["retention"]
        with catalog.open(name="retention") as database:
            root = database.get_handle("root")
            child = next(handle for handle in root.iterator() if handle.get_id() == retained["owner"])
            receipt = child.get_instance(retained["receipt"])
            _compare_evidence(json.loads(receipt.get_property("retained").value), retained["rows"])
            assert child.reading(retained["record"], "estimate_hours").value.value == -2

        with catalog.open(name="conflict") as database:
            conflict = expected["conflict"]
            root = database.get_handle("root")
            overlay = next(handle for handle in root.iterator() if handle.get_id() == conflict["overlay"])
            report = root.audit_structure()
            assert report["complete"] and report["captures"]
            assert any(row["receiver"] == overlay.get_id() and row["property"] == "sample"
                       for row in report["conflicts"])
            # A refused birth may prepare an empty writer-lock file. Windows
            # also denies reads while that coordination file is locked.
            # Compare every durable file; source checks still include all entries.
            before = _catalog_bytes(destination, include_coordination=False)
            with pytest.raises((NotAcceptable, NotAllowed, SchemaChanged), match="migration_conflict"):
                overlay.create_handle(links=[(overlay, HandleEnum.OVERLAY)])
            after = _catalog_bytes(destination, include_coordination=False)
            assert {name: value for name, value in before.items() if name.endswith(".jrnl")} == {
                name: value for name, value in after.items() if name.endswith(".jrnl")}
            cow = overlay.create_handle(links=[(overlay, HandleEnum.COW)])
            assert cow.get_parent_ids() == (overlay.get_id(),)
        command = ["--catalog", str(destination), "--database", "conflict", "--handle", "root",
                   "audit-structure"]
        assert shared_main(command) == 0
        audited = json.loads(capfd.readouterr().out)
        assert audited["complete"] and audited["conflicts"]
        missing = "ca0ba147-3e3e-4050-b74b-560f22261d41"
        assert shared_main([*command, "--scope", missing]) == 0
        scoped = json.loads(capfd.readouterr().out)
        assert not scoped["complete"] and missing in scoped["missing"]
    finally:
        for path in storage.glob("*.w*.gyldan"):
            path.chmod(S_IWRITE)
    assert _source_entries(source) == original


def test_converted_merge_requires_its_source_revision(tmp_path):
    source, expected = _closed_catalog(tmp_path, "journal-v3")
    destination = tmp_path / "missing-revision"
    assert main([str(source), str(destination), "--database", "legacy"]) == 0
    storage = destination / ".gyldan"
    # The owner still adopted B. Keep its valid header, remove all B
    # publications, and omit the leaf whose adoption lived in B's journal.
    branch = storage / f"legacy.u{expected['branch'].replace('-', '')}.jrnl"
    leaf = storage / f"legacy.u{expected['leaf'].replace('-', '')}.jrnl"
    fixture = Path(__file__).parent / "fixtures" / "journal-v3" / "branch-before-source-revision.bin"
    initial = bytearray(fixture.read_bytes())
    assert sha256(initial).hexdigest() == expected["empty_branch_digest"]
    _set_record_encoding(initial, 5)
    header_size = int.from_bytes(initial[24:28], "big") + 64
    assert initial[:header_size] == branch.read_bytes()[:header_size]
    branch.write_bytes(initial)
    leaf.unlink()
    with pytest.raises((DatabaseRefused, RuntimeError)):
        with Catalog(destination).open(name="legacy") as database:
            database.get_handle("root")


def test_eager_records_four_preserves_decode_limit_diagnostic(tmp_path, capfd):
    source, _ = _closed_catalog(tmp_path, "journal-v4")
    original = _catalog_bytes(source)
    destination = tmp_path / "converted"
    assert main([str(source), str(destination), "--rebuild-segments",
                 "--max-decode-record-bytes", "8"]) == 1
    assert "--max-decode-record-bytes" in capfd.readouterr().err
    assert set(tmp_path.iterdir()) == {source}
    assert _catalog_bytes(source) == original


def test_records_four_recovery_fails_before_publication(tmp_path, monkeypatch, capsys):
    source, _ = _closed_catalog(tmp_path, "journal-v4")
    original = _catalog_bytes(source)
    destination = tmp_path / "converted"

    def fail(self, **kwargs):
        assert not destination.exists()
        raise OSError("recovery interrupted")

    monkeypatch.setattr(Catalog, "open", fail)
    assert main([str(source), str(destination), "--rebuild-segments"]) == 1
    assert "No destination was published. recovery interrupted" in capsys.readouterr().err
    assert set(tmp_path.iterdir()) == {source}
    assert _catalog_bytes(source) == original


def test_eager_upgrade_respects_destination_created_during_recovery(tmp_path, monkeypatch):
    source, _ = _closed_catalog(tmp_path, "journal-v4")
    destination = tmp_path / "converted"
    original_open = Catalog.open

    def create_destination(self, **kwargs):
        destination.mkdir()
        (destination / "sentinel").write_bytes(b"unchanged")
        return original_open(self, **kwargs)

    monkeypatch.setattr(Catalog, "open", create_destination)
    assert main([str(source), str(destination), "--rebuild-segments"]) == 1
    assert (destination / "sentinel").read_bytes() == b"unchanged"
    assert not (destination / ".gyldan").exists()
    assert set(tmp_path.iterdir()) == {source, destination}


@pytest.mark.parametrize("rebuild", [False, True])
def test_records_four_nested_births_require_upgrade_and_rebuild(tmp_path, rebuild):
    source, expected = _closed_catalog(tmp_path, "journal-v4")
    original = _catalog_bytes(source)
    for name, digest in expected["journal_files"].items():
        assert original[Path(name).name] == digest
        assert _record_encoding((source / name).read_bytes()) == 4
    for read_only in (True, False):
        with pytest.raises(DatabaseRefused, match="Run gyldan-journal-upgrade") as refusal:
            Catalog(source).open(name="four", read_only=read_only)
        assert refusal.value.reason == "journal_upgrade_required"
    destination = tmp_path / "converted"
    options = ["--rebuild-segments"] if rebuild else []
    assert main([str(source), str(destination), *options]) == 0
    assert _catalog_bytes(source) == original
    assert {_record_encoding(p.read_bytes())
            for p in (destination / ".gyldan").glob("*.jrnl")} == {5}
    for read_only in (rebuild, True):
        with Catalog(destination).open(name="four", read_only=read_only) as database:
            assert database.database_id() == expected["database_id"]
            root = database.get_handle("main")
            assert {h.get_id() for h in root.iterator()} >= {expected["branch"], expected["leaf"]}

    # Current-format conversion validates dormant publishers and preserves
    # their control transactions without issuing new attempt IDs.
    copied = tmp_path / "copied"
    assert main([str(destination), str(copied)]) == 0
    for path in (destination / ".gyldan").glob("*.jrnl"):
        assert (copied / ".gyldan" / path.name).read_bytes() == path.read_bytes()
    with Catalog(copied).open(name="four") as database:
        handles = {h.get_id(): h for h in database.get_handle("main").iterator()}
        branch = handles[expected["branch"]]
        assert handles[expected["leaf"]].get_parent_ids() == (branch.get_id(),)
        branch.create_handle(links=[(branch, HandleEnum.OVERLAY)])
