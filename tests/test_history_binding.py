"""History instances retain their publication's read-only handle and schema."""

import pytest

from gyldan_core import HandleEnum, NotAllowed
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V


def test_previous_concept_binds_fixed_handle_and_historical_metadata(storage_factory):
    root = storage_factory().get_handle("root")
    with root.transaction():
        concept_id = root.get_concept("concept").get_concept_builder("Archive").build()
        root.get_instance(concept_id).define_property("old", T.STRING, False)
    original = root.get_version()
    with root.transaction():
        root.get_instance(concept_id).define_property("later", T.NUMBER, False)

    historical = root.previous(concept_id)
    fixed = historical.get_handle()
    assert fixed is not root and fixed.is_fixed()
    assert fixed.get_version() == original
    assert fixed.get_instance(concept_id).get_property("name") == V("Archive", T.STRING)

    with root.transaction():
        root.get_instance(concept_id).set_property("name", V("ArchiveCurrent", T.STRING))
    assert historical.get_concept_name() == "Archive"
    assert set(historical.get_own_property_definitions()) == {"old"}
    assert set(historical.get_property_definitions()) == {"old"}
    assert {prop.name for prop in fixed.schema(concept_id)[concept_id].properties} == {"old"}

    before = root.get_version()
    root.start_transaction()
    try:
        for action in (
            historical.create_instance,
            lambda: historical.get_concept_builder("forbidden"),
            fixed.start_transaction,
            lambda: historical.get_property_definition("old").set_property(
                "required", V(True, T.BOOLEAN)
            ),
        ):
            with pytest.raises(NotAllowed):
                action()
        assert tuple(root.instances_of(concept_id)) == ()
    finally:
        root.rollback()
    assert root.get_version() == before


def test_previous_ancestor_instance_binds_the_selected_layer(storage_factory):
    root = storage_factory().get_handle("root")
    with root.transaction():
        concept_id = root.get_concept("concept").get_concept_builder("Item").build()
        concept = root.get_instance(concept_id)
        concept.define_property("value", T.NUMBER, False)
        identity = concept.create_instance()
    with root.transaction():
        root.get_instance(identity).set_property("value", V(10, T.NUMBER))
    original = root.get_version()
    with root.transaction():
        root.get_instance(identity).set_property("value", V(20, T.NUMBER))

    child = root.create_handle(HandleEnum.OVERLAY)
    with child.transaction():
        child.get_instance(identity).set_property("value", V(99, T.NUMBER))
    root_uuid = original.layers[0].handle_uuid
    historical = child.previous(identity, layer_uuid=root_uuid)
    fixed = historical.get_handle()
    assert fixed.is_fixed()
    assert fixed.get_version() == original
    assert historical.get_property("value") == V(10, T.NUMBER)
    assert fixed.get_instance(identity).get_property("value") == V(10, T.NUMBER)
