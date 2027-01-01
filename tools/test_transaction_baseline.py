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


def test_catchup_restores_only_the_previous_working_set(monkeypatch):
    calls = []

    def fixture(mode, folder, case, rows, columns, cap, timeout):
        calls.append((mode, case))
        root = transaction_baseline.Path(folder) / ".gyldan"
        member = root / "probe.w1.root.gyldan"
        journal = root / "probe.journal.gyldan"
        if case == "seed":
            root.mkdir()
            member.write_bytes(b"old")
            journal.write_bytes(b"prefix")
            return {"seed": 2}
        if mode == "write":
            member.write_bytes(b"new")
            journal.write_bytes(b"committed")
            return {"before": 2, "staged": rows, "outcome": "committed"}
        assert journal.read_bytes() == b"committed"
        assert member.read_bytes() == (b"old" if len(calls) == 3 else b"new")
        member.write_bytes(b"new")
        return {"after": 3, "visible": 1, "open_s": 0}

    monkeypatch.setattr(transaction_baseline, "worker", fixture)
    report = transaction_baseline.run("catchup", 8, 1, "committed")
    assert report["restored"] == 1
    assert calls == [("write", "seed"), ("write", "catchup"),
                     ("read", "catchup"), ("read", "catchup")]
