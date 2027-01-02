"""Qualification only. The released CLI continues to produce encoding 5."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pytest

from gyldan import ObjectHandle
from gyldan_core import HandleEnum
from gyldan_shared import Catalog, TreeLayout, journal_upgrade
from test_journal_upgrade import _catalog_bytes, _closed_catalog, _record_encoding, legacy_lifecycle


@contextmanager
def _catalog():
    with TemporaryDirectory(prefix="gyldan-shared-py-stream-") as directory:
        path = Path(directory)
        path.rmdir()  # the converter reserves a fresh destination
        try:
            yield path
        finally:
            path.mkdir(exist_ok=True)


def _hex(path):
    return path.as_posix().encode("utf-8").hex()


def _convert(source, target, items="-"):
    suffix = ".exe" if os.name == "nt" else ""
    native = Path(journal_upgrade.__file__).with_name(f"gyldan-journal-upgrade-native{suffix}")
    layout = TreeLayout()
    return subprocess.run([
        str(native), _hex(source), _hex(target), items, "-", str(layout.bplus_node_size),
        str(layout.radix_node_size), "1", "-", "-", "-", "-", "--candidate-v6",
    ], check=False, capture_output=True, text=True, timeout=120)


def _inspect(path, encoding):
    result = subprocess.run([
        os.environ["GYLDAN_SHARED_PY_FIXTURE"], f"inspect-v{encoding}", _hex(path),
    ], check=False, capture_output=True, timeout=120)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _compare(source, target):
    before = _catalog_bytes(source)
    result = _convert(source, target)
    assert result.returncode == 0, result.stderr
    assert _catalog_bytes(source) == before
    journals = list((target / ".gyldan").glob("*.jrnl"))
    assert {_record_encoding(p.read_bytes()) for p in journals} == {6}
    assert not list((target / ".gyldan").glob("*.root.gyldan"))
    expected = _inspect(source, 5)
    assert b"model " in expected
    assert _inspect(target, 6) == expected
    return expected


def test_convert_native_v5_and_resume():
    with _catalog() as source, _catalog() as target, _catalog() as refused:
        with Catalog(source).create("modern") as db:
            root = db.get_handle()
            objects = ObjectHandle(root)
            for n in range(12):
                with objects.transaction():
                    objects.create("concept", name=f"StreamProbe{n}")
            root.create_handle(HandleEnum.COW)
        before = _catalog_bytes(source)
        failed = _convert(source, refused, "1")
        assert failed.returncode == 1 and "--max-decode-items" in failed.stderr
        assert not (refused / ".gyldan").exists()
        assert _catalog_bytes(source) == before
        expected = _compare(source, target)
        assert expected.count(b"model ") >= 14
        assert b"control " in expected


@pytest.mark.parametrize("version", ["1", "2", "3", "4"])
def test_shipped_upgrade_then_candidate(tmp_path, version):
    legacy, _ = _closed_catalog(tmp_path, "journal-v" + version)
    _chain(legacy)


def test_lifecycle_upgrade_then_candidate(legacy_lifecycle):
    legacy, _, _ = legacy_lifecycle
    _chain(legacy)


def _chain(legacy):
    with _catalog() as source, _catalog() as target:
        assert journal_upgrade.main([str(legacy), str(source), "--offline-copy"]) == 0
        _compare(source, target)
