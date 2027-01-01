"""Run with pytest and psutil in the installed measurement environment."""

import subprocess
import sys

import pytest
import transaction_baseline

from transaction_baseline import allocated, deadline


def test_cap_deadlines(monkeypatch):
    seen = []

    def probe(mode, folder, case, rows, columns, cap, timeout):
        seen.append(timeout)
        return {"allocation": "MemoryError" if cap else "allocated"}

    monkeypatch.setattr(transaction_baseline, "worker", probe)
    transaction_baseline.check_windows_cap(2)
    assert seen == [2, 2]


@pytest.mark.parametrize("announce", [False, True])
def test_worker_deadline(announce):
    program = "import time\n"
    if announce:
        program += "print('ready', flush=True)\n"
    program += "time.sleep(30)"
    with subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE) as child:
        with pytest.raises(subprocess.TimeoutExpired), deadline(child, 2):
            if announce:
                assert child.stdout.readline().strip() == b"ready"
            child.stdout.read()
        assert child.wait(timeout=5) != 0


def test_disk_sample(tmp_path):
    initial = allocated(tmp_path)
    path = tmp_path / "fixture"
    path.write_bytes(bytes(range(256)) * 1024)
    assert allocated(tmp_path) > initial
    path.unlink()
    assert allocated(tmp_path) == initial
