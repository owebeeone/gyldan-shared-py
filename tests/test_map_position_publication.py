"""Check the root journal carries a continuing overlay's exact placement pairs."""

from dataclasses import dataclass
import json
import os
import subprocess

import pytest

from gyldan import ObjectHandle, QueryKey, instance_id
from gyldan_core import HandleEnum, NotAcceptable, PropertyKey, PropertyType, PropertyValue, Version
from gyldan_core.migrations import encode_key, encode_version
from gyldan_shared import Catalog

from test_map_order_integration import (
    _assert_rebuilt, _displace, _entries, _legacy_map_edit, _legacy_map_shape, _property,
)
from test_map_order_review import _put_number


@dataclass(frozen=True)
class RecordedRow:
    owner: str
    change: int
    scope: str
    definition: str
    before: str
    key: list
    incarnation: tuple
    placement: tuple
    recipe: str


def _rows(path, database, record, journal):
    result = subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], "scoped-activation-rows",
         str(path).encode().hex(), database, record, "numbers", journal],
        check=True, capture_output=True, text=True,
    )
    rows = []
    for line in result.stdout.splitlines():
        owner, change, scope, definition, before, key, raw_owner, raw_rank, owner_id, rank, recipe = (
            line.split("\t")
        )
        rows.append(RecordedRow(
            owner, int(change), scope, definition, json.loads(before), json.loads(key),
            (raw_owner, int(raw_rank)), (owner_id, int(rank)), recipe,
        ))
    return rows


def _positions(path, database, record, version):
    result = subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], "effective-map-positions",
         str(path).encode().hex(), database, record, "numbers", version.to_text()],
        check=True, capture_output=True, text=True,
    )
    positions = {}
    for line in result.stdout.splitlines():
        key, raw_owner, raw_rank, owner, rank, recipe = line.split("\t")
        positions[tuple(json.loads(key))] = ((raw_owner, int(raw_rank)), (owner, int(rank)), recipe)
    return positions


def _collection(objects, name, shape):
    with objects.transaction():
        topic = objects.create("concept", name=name)
        definition = _property(objects, "numbers", "bigint", shape=shape)
        topic.properties["numbers"] = definition
    with objects.transaction():
        record = instance_id(objects.create(name))
    return record, instance_id(definition)


def _replace(objects, concept, definition=None):
    with objects.transaction():
        objects.get_concept(concept).properties["numbers"] = (
            objects.get(definition) if definition else _property(objects, "numbers", "bigint", shape="map")
        )


def _legacy_replace(path, database, handle, concept, definition=None, *, shape="map"):
    objects = ObjectHandle(handle)
    if definition is None:
        with objects.transaction():
            definition = instance_id(_property(objects, "numbers", "bigint", shape=shape))
    subject = instance_id(objects.get_concept(concept))
    _legacy_map_edit(path, database, handle, ("bind", subject, "numbers", definition))


def _adopt_link(context, concept):
    with context.transaction():
        links = context.get_concept(concept).properties
        links["numbers"] = links.pop("numbers")


def test_first_list_entries_are_placed_on_conversion_in_the_same_commit(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        root_id = root.get_id()
        record, definition = _collection(ObjectHandle(root), "FirstListEntries", "list")
        with root.transaction():
            _put_number(root, record, 8, 81)
            _put_number(root, record, 0, 17)
            root.get_instance(definition).set_property("shape", PropertyValue("map", PropertyType.STRING))
        expected = ((0, 17), (8, 81))
        assert _entries(root, record) == expected
        rows = _rows(path, identity, record, root_id)
        assert [row.key for row in rows] == [encode_key(QueryKey(key)) for key, _ in expected]
        assert all(row.scope == root_id and row.definition == definition for row in rows)

    with catalog.open(database_id=identity, read_only=True) as database:
        assert _entries(database.get_handle("main"), record) == expected
    working = _displace(catalog, path, identity, root_id)
    with catalog.open(database_id=identity) as database:
        assert _entries(database.get_handle("main"), record) == expected
        assert _rows(path, identity, record, root_id) == rows
    _assert_rebuilt(working)


@pytest.mark.parametrize("rebind", ("map", "list", "membership", "selected-merge", "full-merge"))
def test_root_rebind_records_each_exact_surviving_overlay_position(native_catalog, rebind):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        root_id = root.get_id()
        objects = ObjectHandle(root)
        with objects.transaction():
            topic = objects.create("concept", name="CarriedRebind")
            topic_id = instance_id(topic)
            definition = _property(objects, "numbers", "bigint", shape="list")
            topic.properties["numbers"] = definition
            definition_id = instance_id(definition)
            replacement = _property(
                objects, "numbers", "bigint", shape="list" if rebind == "list" else "map",
            )
            replacement_id = instance_id(replacement)
        with objects.transaction():
            record = instance_id(objects.create("CarriedRebind"))
        with root.transaction():
            for key in (8, 0, 3):
                _put_number(root, record, key, key)
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        _legacy_map_shape(path, identity, overlay, "CarriedRebind", "map")
        context = ObjectHandle(overlay)
        with context.transaction():
            links = context.get_concept("CarriedRebind").properties
            links["numbers"] = links.pop("numbers")
        # The late position first becomes effective through the root's genuine
        # activation. Its key did not exist in the overlay's takeover capture.
        with root.transaction():
            _put_number(root, record, 1, 11)
            root.get_instance(definition_id).set_property(
                "shape", PropertyValue("map", PropertyType.STRING)
            )
        late = encode_key(QueryKey(1))
        original = tuple(_entries(overlay, record))
        historical_version = overlay.get_version()
        older = overlay.at(historical_version)
        early = [row for row in _rows(path, identity, record, overlay_id) if row.scope == overlay_id]
        parent_late = [row for row in _rows(path, identity, record, root_id)
                       if row.scope == root_id and row.definition == definition_id and row.key == late]
        assert len(early) == 3 and len(parent_late) == 1
        prior = sorted((*early, *parent_late), key=lambda row: (row.placement[1], row.placement[0]))
        assert [row.key for row in prior] == [encode_key(QueryKey(key)) for key, _ in original]
        assert dict(original) == {0: 0, 1: 11, 3: 3, 8: 8}

        if rebind.endswith("-merge"):
            branch = root.create_handle(HandleEnum.COW)
            branch_id = branch.get_id()
            _replace(ObjectHandle(branch), "CarriedRebind", replacement_id)

            def merge(handle):
                return (handle.merge() if rebind == "full-merge" else
                        handle.merge_to_parent({PropertyKey(topic_id, "properties", "numbers")}))

            prior_version = root.get_version()
            prior_rows = _rows(path, identity, record, root_id)
            with pytest.raises(NotAcceptable, match="migration_conflict"):
                merge(branch)
            assert root.get_version() == prior_version
            assert _rows(path, identity, record, root_id) == prior_rows
            assert _entries(overlay, record) == original
        edits = []
        if rebind == "membership":
            edits = [("number", record, 3, "absent"), ("number", record, 8, "absent"),
                     ("number", record, 8, 8), ("number", record, 13, 13)]
        edits.append(("bind", topic_id, "numbers", replacement_id))
        _legacy_map_edit(path, identity, root, *edits)
        published = root.get_version()
        if rebind.endswith("-merge"):
            assert merge(branch) == published.layers[0].change_number
        accepted_rows = _rows(path, identity, record, root_id)
        carried = [row for row in accepted_rows if row.scope == overlay_id]
        if rebind == "membership":
            expected = (*(pair for pair in original if pair[0] in (0, 1)), (8, 8), (13, 13))
            original_rows = {tuple(row.key): row for row in prior}
            for row in carried[:2]:
                old = original_rows[tuple(row.key)]
                assert (row.incarnation, row.placement, row.recipe) == (old.incarnation, old.placement, old.recipe)
            assert carried[2].incarnation != original_rows[tuple(carried[2].key)].incarnation
        else:
            expected = original
            assert [(row.key, row.incarnation, row.placement, row.recipe) for row in carried] == [
                (row.key, row.incarnation, row.placement, row.recipe) for row in prior
            ]
        assert [row.key for row in carried] == [encode_key(QueryKey(key)) for key, _ in expected]
        assert all(row.owner == root_id and row.change == published.layers[0].change_number
                   and row.before == encode_version(historical_version)
                   and row.definition == definition_id for row in carried)
        assert len([row for row in accepted_rows if row.scope == root_id
                    and row.definition == replacement_id]) == (0 if rebind == "list" else 4)
        assert _entries(overlay, record) == expected
        assert _entries(older, record) == original

        with objects.transaction():
            objects.get_concept("CarriedRebind").properties["numbers"] = replacement
        assert root.get_version() == published
        assert _rows(path, identity, record, root_id) == accepted_rows

    def verify(database):
        root = database.get_handle("main")
        overlay = next(handle for handle in root.iterator() if handle.get_id() == overlay_id)
        assert root.get_version() == published
        assert _entries(overlay, record) == expected
        assert _entries(overlay.at(historical_version), record) == original
        assert _rows(path, identity, record, root_id) == accepted_rows
        return overlay

    with catalog.open(database_id=identity, read_only=True) as database:
        verify(database)
    units = (root_id, overlay_id, branch_id) if rebind.endswith("-merge") else (root_id, overlay_id)
    working_sets = _displace(catalog, path, identity, *units)
    with catalog.open(database_id=identity) as database:
        overlay = verify(database)
        if rebind.endswith("-merge"):
            root = database.get_handle("main")
            branch = next(handle for handle in root.iterator() if handle.get_id() == branch_id)
            assert merge(branch) == published.layers[0].change_number
        fixed = overlay.at(overlay.get_version())
        context = ObjectHandle(overlay)
        key = expected[0][0]
        before_move = overlay.get_version().layers[0].change_number
        with context.transaction():
            numbers = context.get(record).numbers
            numbers[key] = numbers.pop(key)
        assert overlay.get_version().layers[0].change_number == before_move + 1
        assert _entries(overlay, record) == (*expected[1:], expected[0])
        assert _entries(fixed, record) == expected
    _assert_rebuilt(working_sets)


@pytest.mark.parametrize("earlier", ("overlay-activation", "earlier-root-carry", "lower-activation"))
def test_rebind_keeps_eligible_positions_in_older_overlay(native_catalog, earlier):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    concept = "OlderCarry"
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        root_id = root.get_id()
        objects = ObjectHandle(root)
        record, definition = _collection(objects, concept, "list")
        with root.transaction():
            for key in (8, 0, 3):
                _put_number(root, record, key, key)
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        context = ObjectHandle(overlay)
        _legacy_map_shape(path, identity, overlay, concept, "map")
        _adopt_link(context, concept)
        with objects.transaction():
            _put_number(root, record, 1, 41)
            root.get_instance(definition).set_property("shape", PropertyValue("map", PropertyType.STRING))
        if earlier == "overlay-activation":
            _legacy_replace(path, identity, overlay, concept)
            _replace(context, concept, definition)
        elif earlier == "earlier-root-carry":
            _legacy_replace(path, identity, root, concept)
            assert len([row for row in _rows(path, identity, record, root_id)
                        if row.scope == overlay_id]) == 4
            _replace(objects, concept, definition)
        previous = overlay.get_version()
        wanted = _entries(overlay, record)
        assert dict(wanted) == {0: 0, 1: 41, 3: 3, 8: 8}
        if earlier == "lower-activation":
            _adopt_link(context, concept)
            survivor = wanted
        else:
            with context.transaction():
                del context.get(record).numbers[1]
            survivor = tuple(item for item in wanted if item[0] != 1)
        assert overlay.get_version().layers[0].change_number > previous.layers[0].change_number
        assert _entries(overlay, record) == survivor
        _legacy_replace(path, identity, root, concept)
        newer = root.get_version()
        joined = Version.compose(previous.layers[0], [(HandleEnum.OVERLAY, newer)])
        new_rows = [row for row in _rows(path, identity, record, root_id)
                    if row.scope == overlay_id and row.change == newer.layers[0].change_number]
        if earlier == "lower-activation":
            assert [row.key for row in new_rows] == [encode_key(QueryKey(key)) for key, _ in survivor]
        else:
            assert new_rows == []
        assert _entries(overlay, record) == survivor
        assert _entries(overlay.at(joined), record) == wanted

    def check(database):
        overlay = next(handle for handle in database.get_handle("main").iterator()
                       if handle.get_id() == overlay_id)
        assert _entries(overlay, record) == survivor
        assert _entries(overlay.at(joined), record) == wanted

    with catalog.open(database_id=identity, read_only=True) as database:
        check(database)
    working = _displace(catalog, path, identity, root_id, overlay_id)
    with catalog.open(database_id=identity) as database:
        check(database)
    _assert_rebuilt(working)


@pytest.mark.parametrize("shape", ("map", "list"))
def test_tombstoned_live_key_keeps_its_earlier_lower_activation_in_a_mixed_capture(native_catalog, shape):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    concept = "HistoricalTombstone"
    key = tuple(encode_key(QueryKey(1)))
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        root_id = root.get_id()
        objects = ObjectHandle(root)
        record, definition = _collection(objects, concept, "list")
        with root.transaction():
            for member in (8, 0, 3):
                _put_number(root, record, member, member)
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        context = ObjectHandle(overlay)
        _legacy_map_shape(path, identity, overlay, concept, "map")
        _adopt_link(context, concept)
        with root.transaction():
            _put_number(root, record, 1, 41)
            root.get_instance(definition).set_property("shape", PropertyValue("map", PropertyType.STRING))
        original = overlay.get_version()
        wanted = _entries(overlay, record)
        assert dict(wanted) == {0: 0, 1: 41, 3: 3, 8: 8}
        source, = [row for row in _rows(path, identity, record, root_id)
                   if row.scope == root_id and row.definition == definition and tuple(row.key) == key]
        with context.transaction():
            del context.get(record).numbers[1]
        survivor = tuple(pair for pair in wanted if pair[0] != 1)
        _legacy_replace(path, identity, root, concept, shape=shape)
        mixed = Version.compose(original.layers[0], [(HandleEnum.OVERLAY, root.get_version())])
        assert _entries(overlay, record) == survivor
        assert _entries(overlay.at(original), record) == _entries(overlay.at(mixed), record) == wanted
        assert not any(row.scope == overlay_id for row in _rows(path, identity, record, root_id))
        with root.transaction():
            root.get_instance(record).remove_keyed_property("numbers", 1)
        with root.transaction():
            _put_number(root, record, 1, 41)
        replaced = Version.compose(original.layers[0], [(HandleEnum.OVERLAY, root.get_version())])
        assert dict(_entries(overlay.at(replaced), record)) == dict(wanted)

    def verify(database):
        root = database.get_handle("main")
        overlay = next(handle for handle in root.iterator() if handle.get_id() == overlay_id)
        assert _entries(overlay, record) == survivor
        assert _entries(overlay.at(original), record) == _entries(overlay.at(mixed), record) == wanted
        assert dict(_entries(overlay.at(replaced), record)) == dict(wanted)

    def verify_positions():
        old = _positions(path, identity, record, original)
        assert _positions(path, identity, record, mixed) == old
        assert old[key] == (source.incarnation, source.placement, source.recipe)
        fresh = _positions(path, identity, record, replaced)
        assert fresh[key][0] != source.incarnation
        assert fresh[key][1:] == (fresh[key][0], "absent")
        assert {member: pair for member, pair in fresh.items() if member != key} == {
            member: pair for member, pair in old.items() if member != key
        }

    with catalog.open(database_id=identity, read_only=True) as database:
        verify(database)
    verify_positions()
    working = _displace(catalog, path, identity, root_id, overlay_id)
    with catalog.open(database_id=identity) as database:
        verify(database)
    _assert_rebuilt(working)
    verify_positions()


def test_root_without_owner_activation_does_not_record_a_carry(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    concept = "EmptyRootCarry"
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        root_id = root.get_id()
        objects = ObjectHandle(root)
        record, _ = _collection(objects, concept, "map")
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        context = ObjectHandle(overlay)
        _adopt_link(context, concept)
        with overlay.transaction():
            for key in (8, 3, 0):
                _put_number(overlay, record, key, key)
        wanted = ((8, 8), (3, 3), (0, 0))
        assert _entries(overlay, record) == wanted
        assert _entries(root, record) == ()
        _legacy_replace(path, identity, root, concept)
        assert _entries(overlay, record) == wanted
        assert _rows(path, identity, record, root_id) == []

    working = _displace(catalog, path, identity, root_id, overlay_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        rebuilt = next(handle for handle in root.iterator() if handle.get_id() == overlay_id)
        assert _entries(rebuilt, record) == wanted
        assert _entries(root, record) == ()
    _assert_rebuilt(working)


@pytest.mark.performance
def test_carry_over_native_replay_budget_refuses_entire_rebind(native_catalog):
    path, _, _, _ = native_catalog
    catalog = Catalog(path)
    concept = "OversizedCarry"
    with catalog.create("oversized", directory_durability="allow_best_effort") as database:
        identity = database.database_id()
        root = database.get_handle("main")
        root_id = root.get_id()
        objects = ObjectHandle(root)
        record, _ = _collection(objects, concept, "list")
        with objects.transaction():
            replacement = instance_id(_property(objects, "numbers", "bigint", shape="map"))
        # One scope fits the default budget. Six copies of at least 23
        # encoded items per entry exceed the 500,000-item limit.
        keys = tuple(range(3700))
        with root.transaction():
            for key in keys:
                _put_number(root, record, key, key)
        overlays = {}
        for _ in range(5):
            overlay = root.create_handle(HandleEnum.OVERLAY)
            _legacy_map_shape(path, identity, overlay, concept, "map")
            _adopt_link(ObjectHandle(overlay), concept)
            overlays[overlay.get_id()] = overlay
        with objects.transaction():
            _put_number(root, record, len(keys), len(keys))
            objects.get_concept(concept).properties["numbers"].shape = "map"
        selected = root.get_version()
        versions = {key: overlay.get_version() for key, overlay in overlays.items()}
        before = _rows(path, identity, record, root_id)
        assert len(before) == len(keys) + 1

        with pytest.raises(subprocess.CalledProcessError, match="non-zero") as refusal:
            _legacy_replace(path, identity, root, concept, replacement)
        assert "value exceeds storage limit" in refusal.value.stderr
        assert root.get_version() == selected
        assert {key: overlay.get_version() for key, overlay in overlays.items()} == versions
        assert _rows(path, identity, record, root_id) == before

    working = _displace(catalog, path, identity, root_id, *versions)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        assert root.get_version() == selected
        rebuilt = {handle.get_id(): handle for handle in root.iterator()}
        assert {key: rebuilt[key].get_version() for key in versions} == versions
        for handle in (root, *(rebuilt[key] for key in versions)):
            item = handle.get_instance(record)
            assert item.get_keyed_property("numbers", 0) == PropertyValue(0, PropertyType.BIGINT)
            assert item.get_keyed_property("numbers", len(keys)) == PropertyValue(len(keys), PropertyType.BIGINT)
    _assert_rebuilt(working)
