"""Explicit close releases native files even while invalid facades survive."""

import os
from pathlib import Path
import subprocess
import sys
import weakref

import pytest

from gyldan import ObjectHandle, query
from gyldan_core import CommitOutcomeUnknown, NotAllowed
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V
import gyldan_shared as shared


def _open_resource_count():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        count = wintypes.DWORD()
        if not kernel.GetProcessHandleCount(kernel.GetCurrentProcess(), ctypes.byref(count)):
            raise ctypes.WinError(ctypes.get_last_error())
        return count.value
    for directory in (Path("/proc/self/fd"), Path("/dev/fd")):
        if directory.is_dir():
            return len(os.listdir(directory))
    return None


def test_explicit_close_breaks_the_root_handle_cache_cycle(native_catalog):
    root, identity, _, _ = native_catalog
    for _ in range(10):
        database = shared.Catalog(root).open(database_id=identity)
        handle = database.get_handle("main")
        reference = weakref.ref(database)
        database.close()
        del handle, database
        assert reference() is None


def _check_stale_session(root, identity):
    import resource
    import signal

    catalog = shared.Catalog(root)
    with catalog.open(database_id=identity) as database:
        handle = database.get_handle()
        assert database.get_handle() is handle
        with handle.transaction():
            concept_id = handle.get_concept("concept").get_concept_builder("Retained").build()
            concept = handle.get_instance(concept_id)
            concept.define_property("value", T.STRING, False)
            instance_id = concept.create_instance()
            instance = handle.get_instance(instance_id)
            instance.set_property("value", V("committed", T.STRING))
        version = handle.get_version()
        fixed = handle.snapshot()

        handle.start_transaction()
        instance.set_property("value", V("pending", T.STRING))
        journal_name = next(item.root_journal for item in catalog.databases()
                            if item.database_id == identity)
        journal_size = (Path(root) / ".gyldan" / journal_name).stat().st_size
        limits = resource.getrlimit(resource.RLIMIT_FSIZE)
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (journal_size, limits[1]))
        try:
            with pytest.raises(CommitOutcomeUnknown):
                handle.commit()
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, limits)

        for action in (
            database.get_handle,
            lambda: handle.at(version.layers[0].change_number),
            lambda: handle.at(version),
            handle.snapshot,
            lambda: handle.snapshot(committed=True),
        ):
            with pytest.raises(NotAllowed) as refusal:
                action()
            assert refusal.value.reason == "stale_after_io_failure"

        assert handle.describe_instance(instance_id).concept_id == concept_id
        assert handle.schema(concept_id)[concept_id].schema_view == version
        assert handle.reading(instance_id, "value").value == V("pending", T.STRING)
        assert handle.reading(instance_id, "value", committed=True).value == V("committed", T.STRING)
        assert handle.record(instance_id)["properties"]["value"] == "pending"
        assert fixed.get_instance(instance_id).get_property("value") == V("committed", T.STRING)


def test_stale_session_refuses_new_handles_and_keeps_existing_reads(tmp_path):
    pytest.importorskip("resource")
    root = tmp_path / "catalog"
    # Leave room for the commit's model changes so the file limit hits the journal.
    with shared.Catalog(root).create("stale-session", segment_size=4 * 1024**2) as database:
        identity = database.database_id()
    # File size limits apply to the entire process. Constrain only the child.
    result = subprocess.run(
        [sys.executable, "-c",
         "import runpy, sys; runpy.run_path(sys.argv[1])['_check_stale_session'](*sys.argv[2:])",
         __file__, str(root), identity],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_explicit_close_releases_files_with_retained_native_facades(native_catalog):
    root, identity, _, _ = native_catalog
    with shared.Catalog(root).open(database_id=identity) as database:
        handle = database.get_handle("main")
        with handle.transaction():
            concept_id = handle.get_concept("concept").get_concept_builder("Lifetime").build()
            concept = handle.get_instance(concept_id)
            concept.define_property("value", T.NUMBER, False)
            instance_id = concept.create_instance()
            handle.get_instance(instance_id).set_property("value", V(1, T.NUMBER))
        with handle.transaction():
            handle.get_instance(instance_id).set_property("value", V(2, T.NUMBER))

    retained = []
    baseline = _open_resource_count()
    for _ in range(30):
        database = shared.Catalog(root).open(database_id=identity)
        handle = database.get_handle("main")
        fixed = handle.snapshot()
        cursor = handle.instances_of(concept_id)
        row = next(iter(cursor))
        historical = handle.previous(instance_id)
        historical_handle = historical.get_handle()
        reading = handle.reading(instance_id, "value")
        objects = ObjectHandle(handle)
        generated = objects.get_class("Lifetime")
        instance = objects.get(instance_id)
        q = query(generated)
        selection = q.where(q.value == 2)
        results = tuple(selection)
        assert results == (instance,) and instance.value == 2
        database.close()
        database.close()
        assert handle.is_closed() and fixed.is_closed() and historical_handle.is_closed()
        for action in (
            handle.get_version,
            fixed.get_version,
            historical_handle.get_version,
            lambda: iter(cursor),
            lambda: cursor.metadata(row),
            lambda: historical.get_property("value"),
            lambda: handle.reading(instance_id, "value", cached=reading),
            objects.get_version,
            lambda: instance.value,
            lambda: tuple(selection),
        ):
            with pytest.raises(NotAllowed) as failure:
                action()
            assert failure.value.reason == "storage_closed"
        retained.append((database, handle, fixed, cursor, row, historical, historical_handle,
                         reading, objects, generated, instance, q, selection, results))
        current = _open_resource_count()
        if baseline is not None:
            assert current <= baseline + 8
    assert len(retained) == 30
