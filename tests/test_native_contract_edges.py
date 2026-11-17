"""Native object/value boundaries beyond ordinary small example values."""

import struct
import sys

import pytest
from gyldan import KeyMap, ObjectHandle, QueryKey, instance_id, query
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V
from gyldan_shared import Catalog


@pytest.fixture
def edge_objects(native_catalog):
    root, identity, _, _ = native_catalog
    with Catalog(root).open(database_id=identity) as database:
        backend = database.get_handle("main")
        objects = ObjectHandle(backend)

        class Boundary:
            wide: int
            number: float
            text: str

        with objects.transaction():
            concept = objects.define(Boundary)
            concept.properties["slots"] = objects.create(
                "property",
                name="slots",
                property_type="bigint",
                required=False,
                shape="map",
            )
        yield root, identity, database, backend, objects


@pytest.mark.parametrize("sign", [1, -1])
def test_arbitrary_bigint_values_keys_queries_and_native_reopen(edge_objects, sign):
    root, identity, database, backend, objects = edge_objects
    guard = sys.get_int_max_str_digits()
    # More than 6000 decimal digits; the bridge must not use int<->decimal text.
    huge = sign * ((1 << 20000) + (1 << 171) + 23)
    with objects.transaction():
        record = objects.create("Boundary", wide=huge, slots=KeyMap([(huge, -huge)]))
    assert record.wide == huge and record.slots[huge] == -huge
    raw = backend.get_instance(instance_id(record))
    assert raw.get_property("wide") == V(huge, T.BIGINT)
    assert raw.get_property_keys("slots") == (QueryKey(huge),)
    assert raw.get_keyed_property("slots", huge) == V(-huge, T.BIGINT)
    q = query(type(record))
    assert q.where(q.wide == huge).first() is record
    assert q.where(q.slots[huge] == -huge).first() is record
    assert sys.get_int_max_str_digits() == guard
    record_id = instance_id(record)
    database.close()
    with Catalog(root).open(database_id=identity, read_only=True) as reopened:
        restored = ObjectHandle(reopened.get_handle("main")).get(record_id)
        assert restored.wide == huge and restored.slots[huge] == -huge
    assert sys.get_int_max_str_digits() == guard


@pytest.mark.parametrize("value", [0, 1, -1, 255, -256, 1 << 64, -(1 << 64)])
def test_bigint_kind_survives_zero_small_and_byte_boundary_magnitudes(
    edge_objects, value
):
    _, _, _, backend, objects = edge_objects
    with objects.transaction():
        record = objects.create("Boundary", wide=value, slots=KeyMap([(value, value)]))
    assert record.wide == value and record.slots[value] == value
    assert backend.get_instance(instance_id(record)).get_property("wide") == V(
        value, T.BIGINT
    )


def test_native_text_tagged_keys_and_float_bits_preserve_exact_identity(edge_objects):
    root, identity, database, _, objects = edge_objects
    text = "embedded\0NUL λ 😀"
    pairs = [(True, 1), (1, 2), (1.0, 3), ("1", 4), (text, 5)]
    with objects.transaction():
        record = objects.create("Boundary", text=text, slots=KeyMap(pairs))
    assert record.text == text and len(record.slots) == len(pairs)
    for key, value in pairs:
        assert record.slots[key] == value
    for pattern in (
        "8000000000000000",
        "0000000000000000",
        "7ff8000000001234",
        "fff8000000005678",
        "7ff0000000000001",
    ):
        expected = bytes.fromhex(pattern)
        with objects.transaction():
            record.number = struct.unpack(">d", expected)[0]
        assert struct.pack(">d", record.number) == expected
    record_id = instance_id(record)
    database.close()
    with Catalog(root).open(database_id=identity, read_only=True) as reopened:
        restored = ObjectHandle(reopened.get_handle("main")).get(record_id)
        assert restored.text == text and len(restored.slots) == len(pairs)
        assert struct.pack(">d", restored.number) == expected
