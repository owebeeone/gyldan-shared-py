import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from gyldan_core import DatabaseInfo, DatabaseRefused, NotAcceptable
import gyldan_shared as shared
from gyldan_shared import _logging


@pytest.mark.parametrize("value, expected", [
    ("", None), ("0", None), ("false", None), ("no", None), ("off", None),
    ("1", "warning"), ("true", "warning"), ("yes", "warning"), ("on", "warning"),
    ("DEBUG", "debug"), ("trace", "trace"), ("warning", "warning"),
    ("error", "error"), ("critical", "critical"),
])
def test_environment_policy_is_python_plugin_only(value, expected):
    assert _logging._environment_level({"GYLDAN_ENABLE_LOGS": value}) == expected


def test_native_inventory_and_selectors_use_shared(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)
    info, = catalog.databases()
    assert isinstance(info, DatabaseInfo) and info.database_id == identity
    assert info.name == "alpha" and info.root_journal and not info.problems
    for selector in ({}, {"database_id": identity}, {"name": info.name}, {"root_journal": info.root_journal}):
        with catalog.open(**selector) as database:
            assert database.database_id() == identity and not database.is_closed()
        assert database.is_closed()
        database.close()
    assert not (root / ".gyldan" / "logs").exists()
    with pytest.raises(DatabaseRefused) as failure:
        catalog.open(name="missing")
    assert failure.value.reason == "no_database" or failure.value.reason == "database_not_found"


def test_default_custom_append_and_shutdown_write_actual_files(native_catalog):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)
    info, = catalog.databases()
    with catalog.open() as database:
        control = database.logging_control()
        default = shared.enable_logging(database, "debug")
        assert default == root / ".gyldan" / "logs" / (info.root_journal + ".log")
        shared.set_log_level(database, "warning", category="files")
        shared.disable_logging(database)
        first = default.read_text(encoding="utf-8")
        assert "logging.enabled" in first
        assert f'"database"="{identity}"' in first
        assert f'"process"="{os.getpid()}"' in first
        shared.enable_logging(database, "debug")
        shared.disable_logging(database)
        assert default.read_text(encoding="utf-8").startswith(first)
        custom = shared.enable_logging_in(database, root / "custom-λ" / "nested", "debug")
        assert custom.name == info.root_journal + ".log"
    text = custom.read_text(encoding="utf-8")
    assert "logging.enabled" in text and "logging.shutdown" in text
    assert control.statistics()["delivered"] >= 2
    assert control.statistics()["failed"] == 0
    control.shutdown()
    with pytest.raises(RuntimeError):
        control.enable_logging("debug")


def test_environment_enables_before_recovery_and_explicit_off_wins(native_catalog, monkeypatch):
    root, identity, _, _ = native_catalog
    catalog = shared.Catalog(root)
    info, = catalog.databases()
    monkeypatch.setenv("GYLDAN_ENABLE_LOGS", "debug")
    with catalog.open() as database:
        assert database.database_id() == identity
    path = root / ".gyldan" / "logs" / (info.root_journal + ".log")
    text = path.read_text(encoding="utf-8")
    assert "database.open_started" in text and "database.open_completed" in text
    assert "file.open_completed" in text and "logging.shutdown" in text
    before = path.read_bytes()
    with catalog.open(log_level="off"):
        pass
    assert path.read_bytes() == before
    assert len(catalog.databases()) == 1


def test_two_databases_have_independent_routes(native_catalog):
    root, alpha, _, seed = native_catalog
    beta, _ = seed("beta")
    catalog = shared.Catalog(root)
    inventory = {info.name: info for info in catalog.databases()}
    assert len(inventory) == 2
    with pytest.raises(DatabaseRefused, match="multiple_databases"):
        catalog.open()
    with catalog.open(name="alpha", log_level="debug"), catalog.open(name="beta", log_level="debug"):
        pass
    for name, identity in (("alpha", alpha), ("beta", beta)):
        output = root / ".gyldan" / "logs" / (inventory[name].root_journal + ".log")
        lines = output.read_text(encoding="utf-8").splitlines()
        assert lines and all(f'"database"="{identity}"' in line for line in lines)


def test_exit_hook_drains_native_worker_without_python_callbacks(native_catalog):
    root, _, _, _ = native_catalog
    info, = shared.Catalog(root).databases()
    source = (
        "import os,threading,gyldan_shared as s; "
        "os.environ['GYLDAN_ENABLE_LOGS']='debug'; "
        "database=s.Catalog(__import__('sys').argv[1]).open(); "
        "assert len(threading.enumerate())==1; print(os.getpid())"
    )
    result = subprocess.run([sys.executable, "-I", "-c", source, str(root)],
                            check=True, capture_output=True, text=True, timeout=60)
    output = root / ".gyldan" / "logs" / (info.root_journal + ".log")
    text = output.read_text(encoding="utf-8")
    assert "database.open_completed" in text and "logging.shutdown" in text
    assert f'"process"="{result.stdout.strip()}"' in text
    assert not result.stderr


def test_threaded_reconfiguration_close_and_invalid_inputs(native_catalog):
    root, _, _, _ = native_catalog
    database = shared.Catalog(root).open()
    with ThreadPoolExecutor(max_workers=3) as workers:
        paths = list(workers.map(lambda _: shared.enable_logging(database, "debug"), range(6)))
    assert len(set(paths)) == 1
    for level in ("bogus", 5, None):
        with pytest.raises((TypeError, ValueError)):
            shared.enable_logging(database, level)
    with pytest.raises(ValueError):
        shared.set_log_level(database, "info", category="unknown")
    with pytest.raises(ValueError):
        shared.enable_logging_in(database, "bad\0path")
    database.close()
    with pytest.raises(RuntimeError):
        shared.enable_logging(database, "debug")


def test_creation_exposes_native_capability_without_fallback(native_catalog, tmp_path, filesystem_at):
    _, _, capacity, _ = native_catalog
    destination = tmp_path / "created"
    filesystem = filesystem_at(tmp_path)
    catalog = shared.Catalog(destination)
    assert catalog.databases() == []
    assert not destination.exists()
    with pytest.raises(NotAcceptable) as failure:
        catalog.create("valid", segment_size=1)
    assert failure.value.reason == "invalid_segment_size"
    assert not destination.exists()
    if filesystem not in (None, "NTFS"):
        with pytest.raises(OSError) as failure:
            catalog.create("created", segment_size=capacity, log_level="debug")
        error = failure.value
        assert error.operation == "sync_folder" and error.unsupported_capability
        assert error.filename
        assert catalog.databases() == []
    else:
        with catalog.create("created", segment_size=capacity, log_level="debug") as database:
            identity = database.database_id()
        item, = catalog.databases()
        assert item.database_id == identity and item.name == "created"
        with catalog.open(identity, read_only=True):
            pass


def test_invalid_environment_precedes_native_directory_effects(tmp_path, monkeypatch):
    monkeypatch.setenv("GYLDAN_ENABLE_LOGS", "nonsense")
    path = tmp_path / "absent"
    with pytest.raises(ValueError, match="unknown log level"):
        shared.Catalog(path).create("valid")
    assert not path.exists()
