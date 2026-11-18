import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest
import gyldan_shared as shared


def pytest_addoption(parser):
    parser.addoption(
        "--run-performance", action="store_true", default=False,
        help="Run explicitly enabled native performance measurements",
    )


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "performance: opt-in native performance measurement",
    )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-performance"):
        return
    skip = pytest.mark.skip(reason="requires --run-performance")
    for item in items:
        if item.get_closest_marker("performance") is not None:
            item.add_marker(skip)


def _filesystem_at(existing_parent):
    """Inspect the actual test volume without creating the catalog target."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetVolumePathNameW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
    )
    kernel.GetVolumePathNameW.restype = wintypes.BOOL
    kernel.GetVolumeInformationW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD,
    )
    kernel.GetVolumeInformationW.restype = wintypes.BOOL
    volume = ctypes.create_unicode_buffer(32768)
    if not kernel.GetVolumePathNameW(str(existing_parent), volume, len(volume)):
        raise ctypes.WinError(ctypes.get_last_error())
    filesystem = ctypes.create_unicode_buffer(256)
    if not kernel.GetVolumeInformationW(
        volume.value, None, 0, None, None, None, filesystem, len(filesystem)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    result = filesystem.value.upper()
    expected = os.environ.get("GYLDAN_FILES_EXPECT_FILESYSTEM")
    if expected:
        assert result.casefold() == expected.casefold()
    return result


@pytest.fixture
def filesystem_at():
    return _filesystem_at


@pytest.fixture
def native_catalog(monkeypatch):
    monkeypatch.delenv("GYLDAN_ENABLE_LOGS", raising=False)
    executable = os.environ["GYLDAN_SHARED_PY_FIXTURE"]
    root = Path(tempfile.mkdtemp(prefix="gyldan-shared-py-λ-"))

    def seed(name="alpha"):
        result = subprocess.run([executable, "seed", str(root).encode("utf-8").hex(), name],
                                check=True, capture_output=True, text=True, timeout=30)
        identity, capacity = result.stdout.splitlines()
        return identity, int(capacity)

    identity, capacity = seed()
    try:
        yield root, identity, capacity, seed
    finally:
        subprocess.run([executable, "clean", str(root).encode("utf-8").hex()],
                       check=True, capture_output=True, timeout=30)
        assert root.parent == Path(tempfile.gettempdir())
        assert root.name.startswith("gyldan-shared-py-")
        shutil.rmtree(root)


@pytest.fixture
def storage_factory(native_catalog):
    """Fresh real Shared sessions for the provider-neutral contract cases.

    UnitFiles prepares an existing native root on every platform. This is test
    scaffolding, not a replacement for Catalog.create's durability guarantees.
    All schema, records, history and layered transactions use production Shared.
    """
    root, identity, _, seed = native_catalog
    sessions = []

    def create_storage():
        database_id = identity if not sessions else seed(f"contract-{len(sessions)}")[0]
        session = shared.Catalog(root).open(database_id=database_id)
        sessions.append(session)
        return session

    try:
        yield create_storage
    finally:
        for session in reversed(sessions):
            session.close()
