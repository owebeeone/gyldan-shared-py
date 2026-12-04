"""Known-ID metadata must retain the same captured semantics as query results."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

import pytest
from gyldan import ObjectHandle, instance_id
from gyldan_core import HandleEnum, LayerChange, NotAllowed, NotThere, Version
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


def test_scalar_schema_reuse_tracks_captures_and_handle_ownership(storage_factory):
    backend = storage_factory().get_handle("main")
    objects = ObjectHandle(backend)

    class Sample:
        number: int

    class Other:
        name: str

    with objects.transaction():
        sample, other = objects.define(Sample), objects.define(Other)
    with objects.transaction():
        first = instance_id(objects.create(sample, number=7))
        second = instance_id(objects.create(sample, number=11))
        alternate = instance_id(objects.create(other, name="other"))

    concept = instance_id(sample)
    graph = backend.describe_instance(first).descriptors
    row = backend.describe_instance(second)
    assert row.descriptors is graph and row.instance_id == second
    cursor = backend.instances_of(concept)
    assert all(cursor.metadata(obj).descriptors is graph for obj in cursor)
    assert backend.reading(first, "number").metadata.descriptors is graph
    saved = objects.get(first)
    assert objects.get(second).number == 11 and saved.number == 7

    fixed = backend.snapshot(committed=True)
    assert fixed.describe_instance(first).descriptors is not graph
    backend.describe_instance(alternate)
    assert not backend._owns_immutable_schema(graph)
    assert objects.get(first) is saved and saved.number == 7
    fresh = backend.describe_instance(first).descriptors
    assert fresh is not graph and fresh == graph

    backend.start_transaction()
    try:
        backend.get_instance(first).set_property("number", V(8, T.BIGINT))
        pending = backend.describe_instance(first)
        assert pending.descriptors is not fresh and saved.number == 8
        backend.get_instance(concept).define_property("later", T.STRING, False)
    finally:
        backend.rollback()
    assert objects.get(first) is saved and saved.number == 7
    with backend.transaction():
        backend.get_instance(concept).define_property("later", T.STRING, False)
    assert objects.get(first).later is None
    assert {p.name for p in fixed.describe_instance(first).descriptors[concept].properties} == {"number"}

    def names(identity):
        captured = backend.describe_instance(identity)
        return tuple(p.name for p in captured.descriptors[captured.concept_id].properties)

    with ThreadPoolExecutor(max_workers=2) as workers:
        cases = [first, alternate] * 8
        expected = [names(identity) for identity in cases]
        assert list(workers.map(names, cases)) == expected


def test_native_schema_admission_distinguishes_equal_wire_values(storage_factory):
    backend = storage_factory().get_handle("main")
    objects = ObjectHandle(backend)

    class Sample:
        number: int

    with objects.transaction():
        sample = objects.define(Sample)
    with objects.transaction():
        identity = instance_id(objects.create(sample, number=1))
    raw = backend._core("describe_instance", identity)
    graph = backend._captured_schema(deepcopy(raw))
    assert backend._captured_schema(deepcopy(raw)) is graph

    for flag, value in (("staged_schema", True), ("migration_aware", True),
                        ("class_available", False), ("transaction_uuid", str(uuid4())),
                        ("pending_revision", str(uuid4()))):
        assert backend._captured_schema(dict(raw, **{flag: value})) is not graph
    for field, value in (("required", 0), ("future_field", None), ("name", "x" * 257),
                         ("default", ("bigint", 1)), ("python_name", "alias")):
        altered = deepcopy(raw)
        altered["descriptors"][0]["properties"][0][field] = value
        candidate = backend._captured_schema(altered)
        assert candidate is not graph and not backend._owns_immutable_schema(candidate)
    wide = deepcopy(raw)
    props = wide["descriptors"][0]["properties"]
    props.extend(dict(props[0], identity=str(uuid4()), name=f"p{i}") for i in range(8))
    assert not backend._owns_immutable_schema(backend._captured_schema(wide))
    layered = deepcopy(raw)
    capture = Version.from_bytes(raw["schema_version"])
    for i in range(8):
        capture = Version.compose(LayerChange(str(uuid4()), i), [(HandleEnum.OVERLAY, capture)])
    layered["schema_version"] = capture.to_bytes()
    assert not backend._owns_immutable_schema(backend._captured_schema(layered))
    assert backend._owns_immutable_schema(graph)

    advanced = deepcopy(raw)
    root, = Version.from_bytes(advanced["schema_version"]).layers
    advanced["schema_version"] = Version.compose(
        LayerChange(root.handle_uuid, root.change_number + 1),
    ).to_bytes()
    assert backend._captured_schema(advanced) != graph
    changed = deepcopy(raw)
    changed["descriptors"][0]["properties"][0]["identity"] = str(uuid4())
    replacement = backend._captured_schema(changed)
    assert backend._owns_immutable_schema(replacement) and replacement != graph
