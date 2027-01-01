"""Small Shared transaction controls. Run with installed Gyldan and psutil.

Use disposable catalogs only. The full-row oracle deliberately targets small
fixtures. Sampled RSS can miss short peaks and does not enforce a memory cap.
"""

import argparse
from importlib import metadata
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

import psutil


def values(index, columns):
    return {f"field{i}": str(index) for i in range(columns)}


def write(folder, case, rows, columns):
    from gyldan_core.errors import NotAcceptable
    from gyldan_shared import Catalog

    catalog = Catalog(folder)
    policy = "allow_best_effort" if sys.platform == "win32" else "required"
    with catalog.create("probe", directory_durability=policy) as db:
        handle = db.get_handle()
        with handle.transaction():
            handle.define_concept("Sample", dict.fromkeys(values(0, columns), "string"))
        before = handle.change
        print(json.dumps({"before": before}), flush=True)
        start = perf_counter()
        handle.start_transaction()
        for index in range(rows):
            if case == "hot" and index:
                handle.set(key, "field0", str(index))
            else:
                key = handle.create_record("Sample", values(index, columns))
        staged = perf_counter()
        if case == "crash":
            print(json.dumps({"staged": rows}), flush=True)
            os._exit(73)
        if case == "abort":
            handle.rollback()
            outcome = "aborted"
        else:
            try:
                handle.commit()
            except NotAcceptable as exc:
                if "value_too_large" not in str(exc):
                    raise
                outcome = "value_too_large"
            else:
                outcome = "committed"
        print(json.dumps({"outcome": outcome, "staged": rows,
                          "stage_s": staged - start, "end_s": perf_counter() - staged}))


def read(folder, case, rows, columns):
    from gyldan_shared import Catalog

    start = perf_counter()
    with Catalog(folder).open(name="probe") as db:
        handle = db.get_handle()
        opened = perf_counter()
        records = handle.records("Sample")
        elapsed = perf_counter() - opened
        expected = 1 if case == "hot" else rows
        if len(records) != expected:
            raise AssertionError((len(records), expected))
        # Compare all values without assuming a provider-specific row order.
        for index, record in enumerate(sorted(records, key=lambda r: int(r["properties"]["field0"]))):
            if record["properties"] != values(rows - 1 if case == "hot" else index, columns):
                raise AssertionError(f"wrong properties at {index}")
        print(json.dumps({"after": handle.change, "visible": len(records),
                          "open_s": opened - start, "first_read_s": elapsed}))


def worker(mode, folder, case, rows, columns):
    command = [sys.executable, __file__, mode, folder, case, str(rows), str(columns)]
    peak = 0
    # Windows venv launchers can have a different PID from the interpreter.
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as child:
        pid = int(child.stdout.readline())
        try:
            process = psutil.Process(pid)
            while child.poll() is None:
                peak = max(peak, process.memory_info().rss)
                sleep(0.01)
        except psutil.NoSuchProcess:
            pass
        output, _ = child.communicate()
        if child.returncode != (73 if mode == "write" and case == "crash" else 0):
            raise RuntimeError(f"{mode} exited {child.returncode}")
    report = {f"{mode}_sampled_rss": peak or None}
    for line in output.splitlines():
        report.update(json.loads(line))
    return report


def run(case, rows, columns, expect):
    with TemporaryDirectory(prefix="gyldan-txn-") as folder:
        report = worker("write", folder, case, rows, columns)
        if case == "crash":
            report["outcome"] = "crashed"
        committed = report["outcome"] == "committed"
        report.update(worker("read", folder, case, rows if committed else 0, columns))
        print(json.dumps({"case": case, "rows": rows, "columns": columns,
                          "python": sys.version.split()[0], **report}), flush=True)
        if report["staged"] != rows or report["after"] != report["before"] + int(committed):
            raise AssertionError("unexpected staged count or version transition")
        if report["outcome"] != expect:
            raise AssertionError(f"expected {expect}")


if __name__ == "__main__":
    if sys.argv[1:2] in (["write"], ["read"]):
        print(os.getpid(), flush=True)
        _, mode, path, name, count, width = sys.argv
        (write if mode == "write" else read)(Path(path), name, int(count), int(width))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--expect-wide", choices=("committed", "value_too_large"),
                            default="value_too_large")
        args = parser.parse_args()
        versions = {}
        for package in ("gyldan", "gyldan-shared-py", "psutil"):
            try:
                versions[package] = metadata.version(package)
            except metadata.PackageNotFoundError:
                continue
        print(json.dumps(versions), flush=True)
        for name, outcome in [("create", "committed"), ("hot", "committed"),
                              ("abort", "aborted"), ("crash", "crashed")]:
            run(name, 64, 1, outcome)
        run("wide", 1024, 128, args.expect_wide)
