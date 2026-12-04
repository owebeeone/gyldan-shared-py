"""Persisted map positions across native activation, migration, and replay."""

from dataclasses import replace
from hashlib import sha256
import json
import os
import subprocess
from uuid import uuid4

import pytest

from gyldan import ObjectHandle, instance_id
from gyldan.migrations import (
    PythonMigrationRunner, check_migrations, configure_runner, install,
    prepare_schema_change, stage_schema_change,
)
from gyldan_core import (
    HandleEnum, MigrationProposal, NotAllowed, NotThere, PropertyDescriptor,
    PropertyKey, PropertyType as T, PropertyValue as V, PythonMigrationScript,
)
from gyldan_core.migrations import canonical_digest, encode_key, encode_value
from gyldan_shared import Catalog

from test_migration_live_binding import _displace_working_set, _root_journal
from test_migration_publication_integration import _head, _receipt


class _MergeRunner(PythonMigrationRunner):
    reverse = False

    def _load(self, invocation, importer):
        original = super()._load(invocation, importer)
        if invocation.script.class_name != "ReplaceNumbers" or not self.reverse:
            return original

        def replace_in_reverse(old, new):
            amount = old.amount
            new.numbers = {"c": amount + 2, "b": amount + 1, "a": amount}

        return replace_in_reverse


def _property(objects, name, kind, **metadata):
    return objects.create("property", name=name, property_type=kind, required=False, **metadata)


def _field(name, kind, metadata=()):
    return PropertyDescriptor(str(uuid4()), name, kind, False, None, metadata)


def _map_field():
    return _field("numbers", T.BIGINT, (("shape", V("map", T.STRING)),))


def _prepare(objects, before, fields, inputs, outputs, runner, name, source, class_name):
    updated = replace(before, properties=tuple(sorted(fields, key=lambda field: field.name)))
    script = PythonMigrationScript(
        source, class_name, runner.runtime_manifest(), sha256(source.encode()).digest()
    )
    proposal = MigrationProposal(
        before.identity, name, (updated,), script,
        input_definitions=tuple(field.identity for field in inputs),
        output_definitions=tuple(field.identity for field in outputs),
    )
    prepared = prepare_schema_change(objects, proposal)
    report = check_migrations(prepared)
    assert report.complete and report.eligible and report.token is not None
    return prepared, report.token


def _stage(objects, *args):
    prepared, token = _prepare(objects, *args)
    with objects.transaction() as transaction:
        stage_schema_change(transaction, prepared, token)


def _entries(handle, record):
    return tuple((key.value, value) for key, value in ObjectHandle(handle).get(record).numbers.items())


def _displace(catalog, path, identity, *units):
    journal = _root_journal(path, catalog, identity)
    return tuple(_displace_working_set(path, journal, unit) for unit in units)


def _assert_rebuilt(working_sets):
    assert all(tuple(files.glob(pattern)) for files, pattern in working_sets)


def test_multistep_merge_composes_map_order_and_leaves_equal_selection_detached(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        runner = _MergeRunner()
        configure_runner(objects, runner)
        with objects.transaction():
            install(objects)
            concept = objects.create("concept", name="OrderedMerge")
            concept.properties["amount"] = _property(objects, "amount", "bigint")
            concept.properties["label"] = _property(objects, "label", "string")
        with objects.transaction():
            record = instance_id(objects.create("OrderedMerge", amount=10, label="selected"))
            lazy = instance_id(objects.create("OrderedMerge", amount=11, label="unchanged"))
        child = root.create_handle(HandleEnum.COW)
        child_objects = ObjectHandle(child)
        with child_objects.transaction():
            child_objects.get(record).amount = 40
        child_id = child.get_id()

        subject = root.get_concept("OrderedMerge").get_instance_id()
        before = root.schema(subject)[subject]
        amount, label = sorted(before.properties, key=lambda field: field.name)
        numbers = _map_field()
        _stage(
            objects, before, (label, numbers), (amount,), (numbers,), runner,
            "first_edge", """\
class ReplaceNumbers:
    def migrator(self, old, new):
        amount = old.amount
        new.numbers = {"a": amount, "b": amount + 1, "c": amount + 2}
""", "ReplaceNumbers",
        )
        midpoint = root.schema(subject)[subject]
        carried = next(field for field in midpoint.properties if field.name == "numbers")
        stage = _field("stage", T.BIGINT)
        _stage(
            objects, midpoint, (label, carried, stage), (carried,), (carried, stage), runner,
            "second_edge", """\
class AppendNumber:
    def migrator(self, old, new):
        new.numbers["d"] = old.numbers["a"] + 3
        new.stage = 2
""", "AppendNumber",
        )

        version = root.get_version()
        target = root.get_instance(_head(root, "OrderedMerge")).get_property("target_schema").value
        assert child.merge_to_parent({PropertyKey(lazy, "label", None)}) == version.layers[0].change_number
        assert root.get_version() == version
        with pytest.raises(NotThere):
            _receipt(root, lazy, target)

        with objects.transaction():
            assert objects.get(record).numbers["a"] == 10
        selected = {PropertyKey(record, "amount", None)}
        first = child.merge_to_parent(selected)
        initial = (("a", 40), ("b", 41), ("c", 42), ("d", 43))
        assert _entries(root, record) == initial
        historical = root.at(root.get_version())
        runner.reverse = True
        second = child.merge_to_parent(selected)
        final = (("c", 42), ("b", 41), ("a", 40), ("d", 43))
        assert second == first + 1
        assert _entries(root, record) == final
        assert child.merge_to_parent(selected) == second
        assert _entries(historical, record) == initial

    with catalog.open(database_id=identity, read_only=True) as database:
        assert _entries(database.get_handle("main"), record) == final
    working_sets = _displace(catalog, path, identity, identity, child_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        child = next(handle for handle in root.iterator() if handle.get_id() == child_id)
        runner = _MergeRunner()
        runner.reverse = True
        configure_runner(ObjectHandle(root), runner)
        assert _entries(root, record) == final
        assert child.merge_to_parent(selected) == second
    _assert_rebuilt(working_sets)


def _activation_recipes(path, identity, record):
    result = subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], "activation-recipes",
         str(path).encode("utf-8").hex(), identity, record, "numbers"],
        check=True, capture_output=True, text=True, timeout=30,
    )
    rows = []
    for line in result.stdout.splitlines():
        encoded, raw_origin, raw_rank, origin, rank, recipe = line.split("\t")
        kind, key = json.loads(encoded)
        assert kind == "integer"
        assert (raw_origin, raw_rank) == (origin, rank)
        assert len(bytes.fromhex(recipe)) == 32
        rows.append((int(key), ["durable", origin, rank], recipe))
    assert len(rows) == len({row[2] for row in rows}) == 3
    return rows


def test_conversion_and_activation_commit_the_recipes_under_their_effective_owner(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        runner = PythonMigrationRunner()
        configure_runner(objects, runner)
        with objects.transaction():
            install(objects)
            concept = objects.create("concept", name="OrderedActivation")
            concept.properties["numbers"] = _property(objects, "numbers", "bigint", shape="list")
        with objects.transaction():
            record = instance_id(objects.create("OrderedActivation", numbers=[10, 20, 30]))

        subject = root.get_concept("OrderedActivation").get_instance_id()
        before = root.schema(subject)[subject]
        previous, = before.properties
        numbers = _map_field()
        prepared, token = _prepare(
            objects, before, (numbers,), (previous,), (numbers,), runner,
            "activate_map", """\
class Convert:
    def migrator(self, old, new):
        new.numbers = {2: old.numbers[2], 0: old.numbers[0], 1: old.numbers[1]}
""", "Convert",
        )
        with objects.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
            assert objects.get(record).numbers[2] == 30
        target = root.get_instance(_head(root, "OrderedActivation")).get_property("target_schema").value
        receipt = root.record(_receipt(root, record, target))
        assert receipt["properties"]["writes_digest"]
        expected = ((2, 30), (0, 10), (1, 20))
        assert _entries(root, record) == expected

    recipes = _activation_recipes(path, identity, record)
    assert [key for key, _, _ in recipes] == [key for key, _ in expected]
    values = dict(expected)

    def attest(handle, positions):
        rows = [
            [record, numbers.identity, "numbers", encode_key(key), encode_value(V(values[key], T.BIGINT)),
             identity, placement, recipe]
            for key, placement, recipe in sorted(positions)
        ]
        traversal = [[encode_key(key), ["layer", identity], placement] for key, placement, _ in positions]
        witnesses = [[record, numbers.identity, "numbers", traversal]]
        digest = canonical_digest(["gyldan.migration.ordered_patch.v1", rows, witnesses]).hex()
        assert handle.record(_receipt(handle, record, target))["properties"]["writes_digest"] == digest

    with catalog.open(database_id=identity, read_only=True) as database:
        root = database.get_handle("main")
        assert _entries(root, record) == expected
        assert root.record(_receipt(root, record, target)) == receipt
        attest(root, recipes)
    working_sets = _displace(catalog, path, identity, identity)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        assert _entries(root, record) == expected
        assert root.record(_receipt(root, record, target)) == receipt
        attest(root, recipes)
    _assert_rebuilt(working_sets)
    assert _activation_recipes(path, identity, record) == recipes


def _legacy_map_edit(path, database, handle, *edits):
    """Author pre-guard binding history using the disposable native fixture."""
    return subprocess.run(
        [os.environ["GYLDAN_SHARED_PY_FIXTURE"], "publish-legacy-map",
         str(path).encode().hex(), database, handle.get_id(),
         *(str(field) for edit in edits for field in edit)],
        check=True, capture_output=True, text=True,
    )


def _legacy_map_shape(path, database, handle, concept, shape):
    definition = ObjectHandle(handle).get_concept(concept).properties["numbers"]
    _legacy_map_edit(path, database, handle, ("shape", instance_id(definition), "", shape))


def _put_number(handle, record, key, value):
    handle.get_instance(record).set_keyed_property("numbers", key, V(value, T.BIGINT))


def test_committed_list_update_preserves_a_stable_overlay_map_position(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        with objects.transaction():
            concept = objects.create("concept", name="OrderedOverlay")
            concept.properties["numbers"] = _property(objects, "numbers", "bigint", shape="list")
        with objects.transaction():
            record = instance_id(objects.create("OrderedOverlay", numbers=[0, 1, 2]))
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        _legacy_map_shape(path, identity, overlay, "OrderedOverlay", "map")
        with objects.transaction():
            objects.get_concept("OrderedOverlay").properties["numbers"].shape = "map"

        child = root.create_handle(HandleEnum.COW)
        child_objects = ObjectHandle(child)
        with child_objects.transaction():
            numbers = child_objects.get(record).numbers
            del numbers[0]
            numbers[0] = 17
        root.start_transaction()
        _put_number(root, record, 10, 10)
        _put_number(root, record, 3, 3)
        root.get_instance(record).remove_keyed_property("numbers", 10)
        root.commit()
        child.merge_to_parent({PropertyKey(record, "numbers", 0)})
        historical = overlay.at(overlay.get_version())
        prior = ((1, 1), (2, 2), (0, 17), (3, 3))
        assert _entries(overlay, record) == prior
        _legacy_map_shape(path, identity, root, "OrderedOverlay", "list")
        assert _entries(overlay, record) == prior
        root.start_transaction()
        _put_number(root, record, 0, 18)
        root.commit()
        assert list(objects.get(record).numbers) == [18, 1, 2, 3]
        expected = ((1, 1), (2, 2), (0, 18), (3, 3))
        assert _entries(overlay, record) == expected
        assert _entries(historical, record) == prior

    working_sets = _displace(catalog, path, identity, identity, overlay_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        overlay = next(handle for handle in root.iterator() if handle.get_id() == overlay_id)
        assert _entries(overlay, record) == expected
    _assert_rebuilt(working_sets)


def test_order_only_pending_edit_makes_schema_assessment_stale(native_catalog):
    path, identity, _, _ = native_catalog
    with Catalog(path).open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        runner = PythonMigrationRunner()
        configure_runner(objects, runner)
        with objects.transaction():
            install(objects)
            concept = objects.create("concept", name="OrderedRead")
            concept.properties["numbers"] = _property(objects, "numbers", "bigint", shape="map")
            unrelated_type = objects.create("concept", name="UnrelatedWrite")
            unrelated_type.properties["label"] = _property(objects, "label", "string")
        with objects.transaction():
            record = instance_id(objects.create("OrderedRead", numbers={"a": 1, "b": 2}))
            unrelated = instance_id(objects.create("UnrelatedWrite", label="before"))

        def prepare():
            subject = root.get_concept("OrderedRead").get_instance_id()
            before = root.schema(subject)[subject]
            numbers, = before.properties
            first_key = _field("first_key", T.STRING)
            return _prepare(
                objects, before, (first_key, numbers), (numbers,), (first_key,), runner,
                "read_position", """\
class ReadOrder:
    def migrator(self, old, new):
        new.first_key = next(iter(old.numbers)).value
""", "ReadOrder",
            )

        prepared, token = prepare()
        previous = root.get_version()
        with pytest.raises(NotAllowed, match="migration_token_stale"):
            with objects.transaction() as transaction:
                other = objects.get(unrelated)
                other.label = "pending"
                numbers = objects.get(record).numbers
                value = numbers.pop("a")
                numbers["a"] = value
                try:
                    stage_schema_change(transaction, prepared, token)
                finally:
                    assert other.label == "pending"
        assert root.get_version() == previous
        with objects.transaction():
            numbers = objects.get(record).numbers
            value = numbers.pop("a")
            numbers["a"] = value
        prepared, token = prepare()
        with objects.transaction() as transaction:
            stage_schema_change(transaction, prepared, token)
            current = objects.get(record)
            assert current.first_key == "b"
            # This edit uses the target schema although it shares the old read's raw slot.
            value = current.numbers.pop("b")
            current.numbers["b"] = value
        assert _entries(root, record) == (("a", 1), ("b", 2))
        assert objects.get(record).first_key == "b"
