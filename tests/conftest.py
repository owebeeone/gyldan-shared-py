import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest
import gyldan_shared as shared


def pytest_addoption(parser):
    parser.addoption(
        "--cold-projection-baseline", type=float, metavar="SECONDS",
        help="Fail cold projection more than 5%% above a same-host reference in seconds",
    )
    parser.addoption(
        "--fixed-read-baseline-ns", type=float, metavar="NS",
        help="Fail fixed overlay reads more than 5%% above a same-host reference in ns/read",
    )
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


def _new_root():
    return Path(tempfile.mkdtemp(prefix="gyldan-shared-py-λ-"))


def _seed(root, name="alpha"):
    result = subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], "seed", str(root).encode("utf-8").hex(), name],
        check=True, capture_output=True, text=True, timeout=30,
    )
    identity, capacity = result.stdout.splitlines()
    return identity, int(capacity)


def _discard(root):
    subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], "clean", str(root).encode("utf-8").hex()],
        check=True, capture_output=True, timeout=30,
    )
    assert root.parent == Path(tempfile.gettempdir())
    assert root.name.startswith("gyldan-shared-py-")
    shutil.rmtree(root)


@pytest.fixture
def native_catalog(monkeypatch):
    monkeypatch.delenv("GYLDAN_ENABLE_LOGS", raising=False)
    root = _new_root()

    def seed(name="alpha"):
        return _seed(root, name)

    identity, capacity = seed()
    try:
        yield root, identity, capacity, seed
    finally:
        _discard(root)


@pytest.fixture(scope="session")
def lens_template():
    """The lens fixture, built once per pytest session into a closed catalog.

    Building it costs seconds in Debug; copying the closed catalog costs
    milliseconds. A copy opens as it is because the fixture never seals a
    segment, and unsealed segments and the root file are trusted when last
    written in the running boot (gyldan-mapped MAP-40, MAP-41, MAP-44). So the
    template is copied only after its builder's session is closed, and it
    never outlives the pytest session.
    """
    from gyldan_core.conformance.lens_fixture import build_lens_fixture

    root = _new_root()
    try:
        identity, _ = _seed(root)
        with pytest.MonkeyPatch.context() as patch:
            patch.delenv("GYLDAN_ENABLE_LOGS", raising=False)
            session = shared.Catalog(root).open(database_id=identity)
            try:
                fixture = build_lens_fixture(session.get_handle("root"))
            finally:
                session.close()
        yield root, identity, fixture
    finally:
        _discard(root)


@pytest.fixture
def native_lens(lens_template, monkeypatch):
    """A private copy of the lens template, open on its root handle.

    The copy has the template's bytes, so the template's identities hold in
    it, and a case that writes changes only its own copy. Copies share the
    database identity, so a case opens one copy at a time.
    """
    template, identity, fixture = lens_template
    monkeypatch.delenv("GYLDAN_ENABLE_LOGS", raising=False)
    root = _new_root()
    try:
        shutil.copytree(template / ".gyldan", root / ".gyldan")
        session = shared.Catalog(root).open(database_id=identity)
        try:
            yield session.get_handle("root"), fixture
        finally:
            session.close()
    finally:
        _discard(root)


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
