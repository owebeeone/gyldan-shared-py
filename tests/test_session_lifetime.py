"""Explicit close releases native files even while invalid facades survive."""

import os
from pathlib import Path
import weakref

import pytest

from gyldan import ObjectHandle, query
from gyldan_core import NotAllowed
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
