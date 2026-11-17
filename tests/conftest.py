import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest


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
