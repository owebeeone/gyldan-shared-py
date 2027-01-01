"""Small atomicity controls for the streaming transaction qualification suite."""

import os
from pathlib import Path
from stat import S_IWRITE
import subprocess
import sys
from time import perf_counter

import pytest
from gyldan import ObjectHandle
from gyldan_shared import Catalog


def keys(count):
    # Reverse lexical order distinguishes placement from sorted traversal.
    return [f"k{i:04}" for i in reversed(range(count))]


def write_until_exit(folder, count, boundary):
    policy = "allow_best_effort" if sys.platform == "win32" else "required"
    with Catalog(folder).create("atomic", directory_durability=policy) as db:
        handle = db.get_handle()
        with handle.transaction():
            handle.define_concept("Sample", {
                "scores": {"property_type": "string", "shape": "map"},
            })
            identity = handle.create_record("Sample")
        print(handle.change, flush=True)
        handle.start_transaction()
        for key in keys(count):
            handle.set(identity, "scores", "value-" + key, key=key)
        if boundary == "before":
            os._exit(71)
        handle.commit()
        os._exit(72)


@pytest.mark.parametrize("boundary", ["before", "after"])
@pytest.mark.parametrize("count", [32, 64])
def test_map_transaction_from_journals(tmp_path, boundary, count):
    folder = tmp_path / "catalog"
    result = subprocess.run(
        [sys.executable, __file__, str(folder), str(count), boundary],
        stdout=subprocess.PIPE, text=True, timeout=120,
    )
    committed = boundary == "after"
    assert result.returncode == (72 if committed else 71)
    before = int(result.stdout)
    displaced = tmp_path / "displaced"
    displaced.mkdir()
    files = tuple((folder / ".gyldan").glob("*.w*.gyldan"))
    assert any(path.name.endswith(".root.gyldan") for path in files)
    for path in files:
        path.rename(displaced / path.name).chmod(S_IWRITE)
    expected = keys(count) if committed else []
    for _ in range(2):
        with Catalog(folder).open(name="atomic") as db:
            handle = db.get_handle()
            assert handle.change == before + int(committed)
            row, = handle.records("Sample")
            scores = ObjectHandle(handle).get(row["id"]).scores
            assert [key.value for key in scores.keys()] == expected
            assert [scores[key] for key in expected] == ["value-" + key for key in expected]
            assert not handle.at(before).record(row["id"])["keyed"]


def test_competing_writer(tmp_path):
    policy = "allow_best_effort" if sys.platform == "win32" else "required"
    contender = """
from gyldan_shared import Catalog
from gyldan_core import WriterBusy
from time import perf_counter
import sys
with Catalog(sys.argv[1]).open(name="contended") as db:
    handle = db.get_handle()
    start = perf_counter()
    try:
        handle.start_transaction()
    except WriterBusy as error:
        assert error.reason == "writer_busy"
        print("busy", perf_counter() - start)
    else:
        acquired = perf_counter() - start
        handle.rollback()
        print("available", acquired)
"""

    def check(expected):
        result = subprocess.run([sys.executable, "-c", contender, str(tmp_path)],
                                timeout=30, text=True, stdout=subprocess.PIPE, check=True)
        status, elapsed = result.stdout.split()
        assert status == expected
        print(status, float(elapsed))

    with Catalog(tmp_path).create("contended", directory_durability=policy) as db:
        handle = db.get_handle()
        start = perf_counter()
        with handle.transaction():
            handle.define_concept("Contended", {"field": "string"})
            check("busy")
        print("writer held including contender startup", perf_counter() - start)
        check("available")


if __name__ == "__main__":
    write_until_exit(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3])
