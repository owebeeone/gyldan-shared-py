import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest
import gyldan_shared as shared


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
