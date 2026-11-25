import pytest
import gyldan_shared as shared


def _schema(handle):
    return {name: sorted(handle.get_concept(name).get_property_definitions())
            for name in ("concept", "property")}


def test_read_index_is_on_by_default_and_serves_repeated_reads(native_catalog):
    root, _, _, _ = native_catalog
    with shared.Catalog(root).open() as database:
        first = database.read_index_statistics()
        assert first["built"] is True and first["enabled"] is True
        handle = database.get_handle("main")
        assert _schema(handle) == _schema(handle)
        after = database.read_index_statistics()
        assert after["hits"] > first["hits"] and after["derived_hits"] > first["derived_hits"]
        assert after["bypass_switched_off"] == first["bypass_switched_off"]


def test_read_index_can_be_switched_off_and_on(native_catalog):
    root, _, _, _ = native_catalog
    with shared.Catalog(root).open() as database:
        handle = database.get_handle("main")
        indexed = _schema(handle)
        database.set_read_index(False)
        off = database.read_index_statistics()
        assert off["enabled"] is False
        assert _schema(handle) == indexed
        unchanged = database.read_index_statistics()
        assert unchanged["hits"] == off["hits"]
        assert unchanged["bypass_switched_off"] > off["bypass_switched_off"]
        database.set_read_index(True)
        assert database.read_index_statistics()["enabled"] is True
        assert _schema(handle) == indexed
        with pytest.raises(TypeError):
            database.set_read_index(1)
