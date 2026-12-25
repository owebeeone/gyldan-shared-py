"""Exercise durable mixed-link adoption, captured branches and process-visible leases."""

import pytest

from gyldan_core import (
    HandleEnum as Mode, NotAcceptable, NotThere, PropertyType as T,
    PropertyValue as V, WriterBusy,
)
from gyldan_shared import Catalog

from test_map_order_integration import _displace


@pytest.mark.parametrize("first_mode", (Mode.COW, Mode.OVERLAY))
@pytest.mark.parametrize("second_mode", (Mode.COW, Mode.OVERLAY))
def test_cyclic_multi_parent_birth_leaves_no_record_or_adoption(
    native_catalog, first_mode, second_mode,
):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as session:
        root = session.get_handle("main")
        root_id = root.get_id()
        with root.transaction():
            concepts = root.get_concept("concept")
            left = concepts.get_concept_builder("BirthLeft").build()
            right = concepts.get_concept_builder("BirthRight").build()
        first = root.create_handle(Mode.COW)
        second = root.create_handle(Mode.COW)
        with first.transaction():
            first.get_instance(left).set_keyed_property("extends", right, V(right, T.CONCEPT_INSTANCE))
        with second.transaction():
            second.get_instance(right).set_keyed_property("extends", left, V(left, T.CONCEPT_INSTANCE))
        versions = first.get_version(), second.get_version()
        journals = {file: file.read_bytes() for file in path.rglob("*.jrnl")}
        with pytest.raises(NotAcceptable) as refusal:
            first.create_handle(links=[(first, first_mode), (second, second_mode)])
        assert refusal.value.reason == "concept_cycle"
        assert (first.get_version(), second.get_version()) == versions
        assert [handle.get_id() for handle in first.iterator()] == [first.get_id()]
        assert [handle.get_id() for handle in second.iterator()] == [second.get_id()]
        assert {file: file.read_bytes() for file in path.rglob("*.jrnl")} == journals
        ordinary = first.create_handle(first_mode)
        first_id, second_id, ordinary_id = first.get_id(), second.get_id(), ordinary.get_id()
    with catalog.open(database_id=identity) as session:
        handles = {handle.get_id(): handle for handle in session.get_handle("main").iterator()}
        assert set(handles) == {root_id, first_id, second_id, ordinary_id}
        assert [handle.get_id() for handle in handles[first_id].iterator()] == [first_id, ordinary_id]
        assert [handle.get_id() for handle in handles[second_id].iterator()] == [second_id]


def test_owner_only_adoption_and_exact_frozen_subtree_survive_rebuild(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as session:
        root = session.get_handle("main")
        left = root.create_handle(Mode.OVERLAY)
        right = root.create_handle(Mode.OVERLAY)
        root_id, left_id, right_id = root.get_id(), left.get_id(), right.get_id()
        frozen = right.get_version()
        child = left.create_handle(links=[(left, Mode.OVERLAY), (right, Mode.COW)])
        child_id = child.get_id()
        assert dict(session.handle_relationships())[child_id] == (left_id, right_id)
        assert child.get_parent_ids() == (left_id, right_id)
        assert [h.get_id() for h in right.iterator()] == [right_id]
        with root.transaction():
            root.define_concept("AfterMixedBirth", {"value": "string"})
        captured = child.get_version()
        assert child.ancestor(path=[right_id]).get_version() == frozen
        assert child.ancestor(path=[left_id, root_id]).get_version() == root.get_version()
        with pytest.raises(NotThere) as ambiguous:
            child.ancestor(root_id)
        assert ambiguous.value.reason == "ambiguous_branch"
        assert {branch.path for branch in ambiguous.value.candidates} == {
            (left_id, root_id), (right_id, root_id),
        }
    sets = _displace(catalog, path, identity, root_id, left_id, right_id, child_id)
    with catalog.open(database_id=identity) as session:
        root = session.get_handle("main")
        # Replaying the owner restores adoption without creating child segments.
        assert not tuple(sets[-1][0].glob(sets[-1][1]))
        handles = {handle.get_id(): handle for handle in root.iterator()}
        child = handles[child_id]
        assert child.get_parent_ids() == (left_id, right_id)
        assert child.at(captured).get_version() == captured
        assert child.ancestor(path=[right_id]).get_version() == frozen
        assert [h.get_id() for h in handles[right_id].iterator()] == [right_id]
        assert tuple(sets[-1][0].glob(sets[-1][1]))


def test_busy_main_refuses_nested_births_until_its_writer_ends(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as creator, catalog.open(database_id=identity) as other:
        root = creator.get_handle("main")
        owner = root.create_handle(Mode.OVERLAY)
        secondary = root.create_handle(Mode.OVERLAY)
        busy = other.get_handle("main")
        busy.start_transaction()
        try:
            with pytest.raises(WriterBusy) as refusal:
                owner.create_handle(links=[(owner, Mode.OVERLAY), (secondary, Mode.OVERLAY)])
            assert refusal.value.unit == root.get_id()
            # Every birth records a lifecycle intent in Main, so one parent
            # needs Main's writer as well.
            with pytest.raises(WriterBusy) as refusal:
                owner.create_handle(Mode.OVERLAY)
            assert refusal.value.unit == root.get_id()
            assert [h.get_id() for h in owner.iterator()] == [owner.get_id()]
        finally:
            busy.rollback()
        only = owner.create_handle(Mode.OVERLAY)
        mixed = owner.create_handle(links=[(owner, Mode.OVERLAY), (secondary, Mode.OVERLAY)])
        assert [h.get_id() for h in owner.iterator()] == [owner.get_id(), only.get_id(), mixed.get_id()]
