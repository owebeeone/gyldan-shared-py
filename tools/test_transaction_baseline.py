"""Run with pytest and psutil in the installed measurement environment."""

import subprocess
import sys

import pytest

from transaction_baseline import allocated, deadline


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
