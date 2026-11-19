"""Known-ID metadata must retain the same captured semantics as query results."""

from uuid import uuid4

import pytest
from gyldan import ObjectHandle, instance_id
from gyldan_core import NotAllowed, NotThere
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V


def metadata_matches_query(handle, concept_id, identity):
    cursor = handle.instances_of(concept_id)
    row = next(row for row in cursor if row.get_instance_id() == identity)
    actual = handle.describe_instance(identity)
    expected = cursor.metadata(row)
    assert actual.instance_id == expected.instance_id
    assert actual.concept_id == expected.concept_id
    assert actual.query_view == expected.query_view
    assert actual.class_schema_view == expected.class_schema_view
    assert actual.class_available == expected.class_available
    # Queries can share descriptors for unrelated derived results. Point lookup
    # owns only its actual class and recursive schema closure (PYC-42/PYC-43).
    assert actual.descriptors.items() <= expected.descriptors.items()
    return actual


def test_point_metadata_preserves_inheritance_references_and_pending_schema(storage_factory):
    database = storage_factory()
    backend = database.get_handle("main")
    objects = ObjectHandle(backend)

    class Base:
        text: str

    with objects.transaction():
        base = objects.define(Base)
        base.properties["next"] = objects.create(
            "property", name="next", property_type="concept_instance",
            required=False, target_concept=base,
        )
        child = objects.create("concept", name="Child")
        child.extends[instance_id(base)] = base
    with objects.transaction():
        first = objects.create("Base", text="first")
        record = objects.create("Child", text="original", next=first)
    base_id, child_id, identity = instance_id(base), instance_id(child), instance_id(record)
    original = backend.get_version()
    committed = metadata_matches_query(backend, child_id, identity)
    assert committed.class_available
    assert set(committed.descriptors) == {base_id, child_id}
    reference = backend.reading(identity, "next").reference
    direct_reference = metadata_matches_query(backend, base_id, instance_id(first))
    assert set(direct_reference.descriptors) == {base_id}
    assert reference.instance_id == direct_reference.instance_id
    assert reference.query_view == direct_reference.query_view
    assert reference.class_schema_view == direct_reference.class_schema_view
    # Combined readings intentionally share the owner's merged descriptor graph.
    assert reference.descriptors[base_id] == direct_reference.descriptors[base_id]

    backend.start_transaction()
    try:
        backend.get_instance(identity).set_property("text", V("pending", T.STRING))
        backend.get_instance(base_id).define_property("later", T.NUMBER, False)
        pending = metadata_matches_query(backend, child_id, identity)
        assert pending.query_view.transaction_uuid
        assert pending.class_schema_view == committed.class_schema_view
        assert pending.descriptors == committed.descriptors
        frozen = backend.snapshot()
    finally:
        backend.rollback()
    assert metadata_matches_query(frozen, child_id, identity) == pending
    assert frozen.get_instance(identity).get_property("text") == V("pending", T.STRING)
    assert backend.get_instance(identity).get_property("text") == V("original", T.STRING)

    with backend.transaction():
        backend.get_instance(base_id).define_property("committed_later", T.NUMBER, False)
    current = metadata_matches_query(backend, child_id, identity)
    assert "committed_later" in {prop.name for prop in current.descriptors[base_id].properties}
    historical = metadata_matches_query(backend.at(original), child_id, identity)
    assert historical == committed


def test_point_metadata_reports_absent_class_for_pending_only_concept(storage_factory):
    backend = storage_factory().get_handle("main")
    with backend.transaction():
        concept_id = backend.get_concept("concept").get_concept_builder("Pending").build()
        identity = backend.get_instance(concept_id).create_instance()
        pending = metadata_matches_query(backend, concept_id, identity)
        assert not pending.class_available and not pending.descriptors
        frozen = backend.snapshot()
    assert metadata_matches_query(frozen, concept_id, identity) == pending
    committed = metadata_matches_query(backend, concept_id, identity)
    assert committed.class_available and concept_id in committed.descriptors


def test_point_metadata_follows_reference_chain_with_a_back_edge(storage_factory):
    handle = storage_factory().get_handle("main")
    with handle.transaction():
        schema = handle.get_concept("concept")
        chain = [schema.get_concept_builder(f"Step_{index}").build() for index in range(24)]
        for source, target in zip(chain, (*chain[1:], chain[0]), strict=True):
            concept = handle.get_instance(source)
            prop_id = concept.define_property("following", T.CONCEPT_INSTANCE, False)
            handle.get_instance(prop_id).set_property(
                "target_concept", V(target, T.CONCEPT_INSTANCE)
            )
        record = handle.get_instance(chain[0]).create_instance()

    metadata = metadata_matches_query(handle, chain[0], record)
    assert tuple(metadata.descriptors) == tuple(chain)
    for source, target in zip(chain, (*chain[1:], chain[0]), strict=True):
        prop, = metadata.descriptors[source].properties
        assert dict(prop.metadata)["target_concept"] == V(target, T.CONCEPT_INSTANCE)


def test_point_metadata_checks_unknown_identity_and_closed_owner(storage_factory):
    database = storage_factory()
    backend = database.get_handle("main")
    identity = backend.get_concept("concept").get_instance_id()
    frozen = backend.snapshot()
    unknown = str(uuid4())
    with pytest.raises(NotThere):
        backend.describe_instance(unknown)
    database.close()
    for handle in (backend, frozen):
        for selected in (identity, unknown):
            with pytest.raises(NotAllowed):
                handle.describe_instance(selected)
