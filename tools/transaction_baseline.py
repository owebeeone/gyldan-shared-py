"""Small Shared transaction controls. Run with installed Gyldan and psutil.

Use disposable catalogs only. The full-row oracle deliberately targets small
fixtures. Sampled RSS can miss short peaks and does not enforce a memory cap.
On Windows the optional job limit applies to each worker's committed memory
after interpreter startup and before importing Shared. File-backed resident
pages, the system cache and total RSS can exceed it. The supervisor and venv
launcher are outside the job. A worker failure fails the run.
"""

import argparse
from contextlib import contextmanager, nullcontext
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
from statistics import median
import sys
from tempfile import TemporaryDirectory
from threading import Event, Timer
from time import perf_counter, sleep

import psutil


def allocated(folder):
    """Sample file allocation in the private catalog. Exclude filesystem metadata."""
    if sys.platform == "win32":
        from windows_process_cap import allocated_size
    else:
        def allocated_size(path):
            return path.stat().st_blocks * 512

    total = 0
    for root, _, names in os.walk(folder, onerror=raise_walk_error):
        for name in names:
            try:
                total += allocated_size(Path(root) / name)
            except FileNotFoundError:
                continue  # A temporary file disappeared during sampling.
    return total


def raise_walk_error(error):
    if not isinstance(error, FileNotFoundError):
        raise error


def values(index, columns):
    return {f"field{i}": str(index) for i in range(columns)}


def rewrite_value(index):
    return f"{index}:" + "x" * 65536


def write(folder, case, rows, columns):
    from gyldan_core.errors import NotAcceptable
    from gyldan_shared import Catalog

    catalog = Catalog(folder)
    policy = "allow_best_effort" if sys.platform == "win32" else "required"
    opening = (catalog.open(name="probe") if case == "catchup"
               else catalog.create("probe", directory_durability=policy))
    with opening as db:
        handle = db.get_handle()
        if case != "catchup":
            with handle.transaction():
                handle.define_concept("Sample", dict.fromkeys(values(0, columns), "string"))
            if case == "seed":
                print(json.dumps({"seed": handle.change}))
                return
        before = handle.change
        print(json.dumps({"before": before}), flush=True)
        start = perf_counter()
        handle.start_transaction()
        for index in range(rows):
            if case in ("rewrite", "catchup"):
                if index:
                    handle.set(key, "field0", rewrite_value(index))
                else:
                    key = handle.create_record("Sample", {"field0": rewrite_value(index)})
            elif case == "hot" and index:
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
        expected = 1 if rows and case in ("hot", "rewrite", "catchup") else rows
        if len(records) != expected:
            raise AssertionError((len(records), expected))
        # Compare all values without assuming a provider-specific row order.
        if case in ("rewrite", "catchup") and rows:
            if next(iter(records))["properties"] != {"field0": rewrite_value(rows - 1)}:
                raise AssertionError("wrong final rewrite")
        else:
            for index, record in enumerate(sorted(records, key=lambda r: int(r["properties"]["field0"]))):
                if record["properties"] != values(rows - 1 if case == "hot" else index, columns):
                    raise AssertionError(f"wrong properties at {index}")
        print(json.dumps({"after": handle.change, "visible": len(records),
                          "open_s": opened - start, "first_read_s": elapsed}))


@contextmanager
def deadline(child, seconds):
    """Cover the PID handshake as well as the workload and output drain."""
    expired = Event()

    def stop():
        try:
            descendants = psutil.Process(child.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            descendants = []
        for process in reversed(descendants):
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        child.kill()

    def expire():
        expired.set()
        stop()

    timer = Timer(seconds, expire)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()
        if child.poll() is None:
            stop()
        if expired.is_set():
            raise subprocess.TimeoutExpired(child.args, seconds)


def worker(mode, folder, case, rows, columns, cap=None, timeout=300):
    command = [sys.executable, __file__, mode, folder, case, str(rows), str(columns)]
    peak = 0
    handles = 0
    private = 0
    disk = 0
    # Windows venv launchers can have a different PID from the interpreter.
    with (subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child,
          deadline(child, timeout)):
        pid = int(child.stdout.readline())
        job = nullcontext()
        if cap is not None:
            from windows_process_cap import process_cap

            job = process_cap(pid, cap)
        with job:
            process = psutil.Process(pid)
            if cap is not None and process.memory_info().private >= cap:
                raise RuntimeError(f"{mode} already at or above {cap} bytes before workload")
            child.stdin.write("start\n")
            child.stdin.flush()
            try:
                while child.poll() is None:
                    memory = process.memory_info()
                    peak = max(peak, memory.rss)
                    if sys.platform == "win32":
                        private = max(private, memory.private)
                        handles = max(handles, process.num_handles())
                    if mode != "probe":
                        disk = max(disk, allocated(folder))
                    sleep(0.01)
            except psutil.NoSuchProcess:
                pass
            output, _ = child.communicate()
            if child.returncode != (73 if mode == "write" and case == "crash" else 0):
                raise RuntimeError(f"{case} {mode} exited {child.returncode}, cap bytes={cap}, "
                                   f"sampled RSS={peak}, output={output!r}")
    report = {f"{mode}_sampled_rss": peak or None}
    if mode != "probe":
        report[f"{mode}_sampled_disk"] = max(disk, allocated(folder))
    if sys.platform == "win32":
        report.update({f"{mode}_sampled_private": private or None,
                       f"{mode}_sampled_handles": handles or None})
    for line in output.splitlines():
        report.update(json.loads(line))
    return report


def check_windows_cap(timeout):
    # Same allocation in fresh interpreters. An arbitrary crash cannot pass.
    size = 80 * 1024**2
    limit = 64 * 1024**2
    for cap, expected in ((None, "allocated"), (limit, "MemoryError")):
        result = worker("probe", "-", "allocation", size, 0, cap, timeout)
        if result.get("allocation") != expected:
            raise AssertionError((cap, expected, result))
        print(json.dumps({"windows_process_commit_limit_bytes": cap,
                          "requested_bytes": size, **result}), flush=True)


def run(case, rows, columns, expect, cap=None, timeout=300, rebuild=False):
    with TemporaryDirectory(prefix="gyldan-txn-") as folder:
        if case == "catchup":
            # Save a closed working set before the new journal commit.
            seed = worker("write", folder, "seed", 0, columns, cap, timeout)
            root = Path(folder)
            saved = root / "prior"
            saved.mkdir()
            prior = {}
            for index, path in enumerate((root / ".gyldan").rglob("*.w*.gyldan")):
                prior[path] = shutil.copyfile(path, saved / str(index))
            if not any(path.name.endswith(".root.gyldan") for path in prior):
                raise AssertionError("missing seed root")
        report = worker("write", folder, case, rows, columns, cap, timeout)
        if case == "catchup":
            if seed["seed"] != report["before"] or report["outcome"] != "committed":
                raise AssertionError("missing catch-up transition")
            if set(prior) != set((root / ".gyldan").rglob("*.w*.gyldan")):
                raise AssertionError("catch-up fixture requires unchanged file membership")
            for member, snapshot in prior.items():
                shutil.copyfile(snapshot, member)
            report["restored"] = len(prior)
        if case == "crash":
            report["outcome"] = "crashed"
        committed = report["outcome"] == "committed"
        if rebuild:
            if not committed:
                raise AssertionError("journal rebuild requires a committed change")
            # Only this disposable, single-database catalog is in scope.
            root = Path(folder)
            members = list((root / ".gyldan").rglob("*.w*.gyldan"))
            if not any(p.name.endswith(".root.gyldan") for p in members):
                raise AssertionError("missing working set before rebuild")
            saved = root / "displaced"
            saved.mkdir()
            for index, member in enumerate(members):
                member.rename(saved / str(index))
            report["displaced"] = len(members)
        report.update(worker("read", folder, case, rows if committed else 0, columns, cap, timeout))
        if rebuild or case == "catchup":
            if not any((root / ".gyldan").rglob("*.w*.root.gyldan")):
                raise AssertionError("no reconstructed root")
            again = worker("read", folder, case, rows, columns, cap, timeout)
            if again["after"] != report["after"] or again["visible"] != report["visible"]:
                raise AssertionError("repeated restart diverged")
            report["second_open_s"] = again["open_s"]
        print(json.dumps({"case": case, "rows": rows, "columns": columns,
                          "windows_process_commit_limit_bytes": cap,
                          "python": sys.version.split()[0], **report}), flush=True)
        if report["staged"] != rows or report["after"] != report["before"] + int(committed):
            raise AssertionError("unexpected staged count or version transition")
        if report["outcome"] != expect:
            raise AssertionError(f"expected {expect}")
        return report


if __name__ == "__main__":
    if sys.argv[1:2] in (["write"], ["read"], ["probe"]):
        print(os.getpid(), flush=True)
        if sys.stdin.readline() != "start\n":
            sys.exit("supervisor did not authorize workload")
        _, mode, path, name, count, width = sys.argv
        if mode == "probe":
            try:
                bytearray(int(count))
            except MemoryError:
                print(json.dumps({"allocation": "MemoryError"}))
            else:
                print(json.dumps({"allocation": "allocated"}))
        else:
            (write if mode == "write" else read)(Path(path), name, int(count), int(width))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--timeout", type=int, default=300, help="seconds per worker")
        parser.add_argument("--rewrites", type=int,
                            help="only overwrite a single property N times with 64 KiB values")
        parser.add_argument("--catch-up", action="store_true",
                            help="restore a closed pre-write working set after --rewrites")
        parser.add_argument("--rebuild-wide", action="store_true",
                            help="displace derived files, rebuild the wide case and reopen twice")
        parser.add_argument("--small-repeats", type=int,
                            help="only repeat the two small commits and report medians")
        parser.add_argument("--expect-wide", choices=("committed", "value_too_large"),
                            default="committed", help="use value_too_large for the RC2 control")
        windows = parser.add_mutually_exclusive_group()
        windows.add_argument("--windows-process-mib", type=int,
                             help="Windows process commit limit per writer and reader in MiB "
                                  "(default uncapped)")
        windows.add_argument("--check-windows-cap", action="store_true",
                             help="only verify an 80 MiB allocation with and without a 64 MiB cap")
        args = parser.parse_args()
        if args.timeout <= 0:
            parser.error("--timeout must be positive")
        cap = None
        if args.check_windows_cap or args.windows_process_mib is not None:
            if sys.platform != "win32":
                parser.error("Windows Job Objects require Windows")
            if args.check_windows_cap:
                check_windows_cap(args.timeout)
                sys.exit(0)
            if args.windows_process_mib <= 0:
                parser.error("--windows-process-mib must be positive")
            cap = args.windows_process_mib * 1024**2
        versions = {}
        for package in ("gyldan", "gyldan-shared-py", "psutil"):
            try:
                versions[package] = metadata.version(package)
            except metadata.PackageNotFoundError:
                continue
        print(json.dumps(versions), flush=True)
        if args.catch_up and (args.rewrites is None or args.rebuild_wide):
            parser.error("--catch-up requires --rewrites and excludes --rebuild-wide")
        if args.rewrites is not None:
            if args.rewrites < 1 or args.small_repeats is not None:
                parser.error("--rewrites requires a positive count and excludes --small-repeats")
            run("catchup" if args.catch_up else "rewrite", args.rewrites, 1, "committed",
                cap, args.timeout, args.rebuild_wide)
            sys.exit(0)
        if args.small_repeats is not None:
            if args.small_repeats < 1:
                parser.error("--small-repeats must be positive")
            for name in ("create", "hot"):
                runs = [run(name, 64, 1, "committed", cap, args.timeout)
                        for _ in range(args.small_repeats)]
                fields = ("stage_s", "end_s", "write_sampled_disk", "first_read_s")
                print(json.dumps({"case": name, "medians": {
                    field: median(row[field] for row in runs) for field in fields}}))
            sys.exit(0)
        for name, outcome in [("create", "committed"), ("hot", "committed"),
                              ("abort", "aborted"), ("crash", "crashed")]:
            run(name, 64, 1, outcome, cap, args.timeout)
        run("wide", 1024, 128, args.expect_wide, cap, args.timeout, args.rebuild_wide)
