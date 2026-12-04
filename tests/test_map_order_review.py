"""Native regressions traced during independent map-order implementation review."""

import pytest

from gyldan import ObjectHandle, QueryKey, instance_id
from gyldan.migrations import PythonMigrationRunner, configure_runner, install
from gyldan_core import (
    HandleEnum, NotAcceptable, NotThere, PropertyKey, PropertyType as T, PropertyValue as V,
    SchemaChanged, Version, WriterBusy,
)
from gyldan_shared import Catalog

from test_map_order_integration import (
    _assert_rebuilt, _displace, _entries, _field, _legacy_map_edit,
    _legacy_map_shape, _map_field, _property, _stage,
)


def _change_shape(handle, concept_name, shape):
    objects = ObjectHandle(handle)
    with objects.transaction():
        objects.get_concept(concept_name).properties["numbers"].shape = shape


def _put_number(handle, record, key, value):
    handle.get_instance(record).set_keyed_property("numbers", key, V(value, T.BIGINT))


@pytest.mark.parametrize("activation", (
    "none", "overlay", "root", "chained", "late", "late_copy", "late_copy_rebind",
    "late_convert", "late_empty", "late_descendant",
))
def test_inherited_schema_link_move_keeps_dependent_map_placement(native_catalog, activation):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)

    def attachment_order(handle):
        properties = ObjectHandle(handle).get_concept("ContinuedBinding").properties
        return tuple(key.value for key in properties)

    def move_attachment(handle):
        objects = ObjectHandle(handle)
        with objects.transaction():
            properties = objects.get_concept("ContinuedBinding").properties
            properties["numbers"] = properties.pop("numbers")
            assert tuple(key.value for key in properties) == ("flag", "numbers")

    late = activation.startswith("late")
    empty = activation in ("late_empty", "late_descendant")
    in_place = activation == "late_convert" or empty
    copy = activation in ("late_copy", "late_copy_rebind")
    copy_on_rebind = activation == "late_copy_rebind"
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        root_id = root.get_id()
        objects = ObjectHandle(root)
        with objects.transaction():
            topic = objects.create("concept", name="ContinuedBinding")
            topic.properties["numbers"] = _property(
                objects, "numbers", "bigint", shape="map" if activation == "none" else "list",
            )
            topic.properties["flag"] = _property(objects, "flag", "boolean")
        with objects.transaction():
            record = instance_id(objects.create("ContinuedBinding"))
        if not empty:
            with root.transaction():
                keys = ("z", "a") if activation == "none" else (8, 0, 3)
                for key, value in zip(keys, (8, 0, 3), strict=False):
                    _put_number(root, record, key, value)
        if activation in ("root", "chained"):
            _change_shape(root, "ContinuedBinding", "map")
        over = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = over.get_id()
        publisher = root
        chain_id = None
        if copy:
            publisher = over
            over = publisher.create_handle(HandleEnum.OVERLAY)
            chain_id = over.get_id()
        if activation == "overlay" or late:
            _legacy_map_shape(path, identity, over, "ContinuedBinding", "map")
        expected = (("z", 8), ("a", 0)) if activation == "none" else ((0, 0), (3, 3), (8, 8))
        if empty:
            expected = ()
        assert _entries(over, record) == expected
        assert attachment_order(over) == ("numbers", "flag")
        fixed = over.at(over.get_version())
        move_attachment(over)
        # The second move is local and still changes the physical slot's placement.
        before = over.get_version().layers[0].change_number
        move_attachment(over)
        assert over.get_version().layers[0].change_number == before + 1
        assert _entries(over, record) == _entries(fixed, record) == expected
        assert attachment_order(fixed) == ("numbers", "flag")
        if activation == "chained":
            over = over.create_handle(HandleEnum.OVERLAY)
            chain_id = over.get_id()
            move_attachment(over)
        if late:
            with root.transaction():
                if empty:
                    for key in (8, 0, 3):
                        _put_number(root, record, key, key)
                _put_number(root, record, 1, 10)
            if not copy_on_rebind:
                with publisher.transaction():
                    _put_number(publisher, record, 1, 11)
            expected = _entries(over, record)
            assert dict(expected) == {0: 0, 1: 10 if copy_on_rebind else 11, 3: 3, 8: 8}
            prior = expected
            before_rebind = over.at(over.get_version())
        # The original activation table can also be superseded in the root.
        if in_place:
            _change_shape(publisher, "ContinuedBinding", "map")
            assert _entries(publisher, record) == ((0, 0), (1, 11), (3, 3), (8, 8))
            if activation == "late_descendant":
                over = over.create_handle(HandleEnum.OVERLAY)
                chain_id = over.get_id()
            assert _entries(over, record) == expected
        elif activation != "none":
            publishing_objects = ObjectHandle(publisher)
            with publishing_objects.transaction():
                replacement = _property(publishing_objects, "numbers", "bigint", shape="map")
            changed = publishing_objects.get_concept("ContinuedBinding")
            edits = [("number", record, 1, 11)] if copy_on_rebind else []
            edits.append(("bind", instance_id(changed), "numbers", instance_id(replacement)))
            _legacy_map_edit(path, identity, publisher, *edits)
            if copy_on_rebind:
                expected = tuple((key, 11 if key == 1 else value) for key, value in expected)
            assert _entries(over, record) == expected
        if late:
            with publisher.transaction():
                _put_number(publisher, record, 1, 12)
            assert _entries(before_rebind, record) == prior
            expected = tuple((key, 12 if key == 1 else value) for key, value in expected)
            assert _entries(over, record) == expected

    def verify(database):
        root = database.get_handle("main")
        view = next(child for child in root.iterator() if child.get_id() == overlay_id)
        if chain_id is not None:
            view = next(child for child in view.iterator() if child.get_id() == chain_id)
        assert attachment_order(view) == ("flag", "numbers")
        assert _entries(view, record) == expected
        return view

    with catalog.open(database_id=identity, read_only=True) as database:
        verify(database)
    units = (root_id, overlay_id) if chain_id is None else (root_id, overlay_id, chain_id)
    working_sets = _displace(catalog, path, identity, *units)
    with catalog.open(database_id=identity) as database:
        view = verify(database)
        if late:
            root = database.get_handle("main")
            publisher = (next(child for child in root.iterator() if child.get_id() == overlay_id)
                         if copy else root)
            fixed = view.at(view.get_version())
            with publisher.transaction():
                publisher.get_instance(record).remove_keyed_property("numbers", 1)
            with publisher.transaction():
                _put_number(publisher, record, 1, 12)
            assert _entries(fixed, record) == expected
            assert _entries(view, record) == (*((key, value) for key, value in expected if key != 1), (1, 12))
    _assert_rebuilt(working_sets)


def test_schema_link_move_respects_an_explicitly_older_ancestor(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        with objects.transaction():
            topic = objects.create("concept", name="OlderAncestor")
            definition = _property(objects, "numbers", "bigint", shape="map")
            topic.properties["numbers"] = definition
        with objects.transaction():
            record = instance_id(objects.create("OlderAncestor", numbers={"z": 8, "a": 0}))
        earlier = root.get_version()
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        born = overlay.get_version()
        with objects.transaction():
            del objects.get_concept("OlderAncestor").properties["numbers"]
        with objects.transaction():
            objects.get_concept("OlderAncestor").properties["numbers"] = definition
        context = ObjectHandle(overlay)
        with context.transaction():
            links = context.get_concept("OlderAncestor").properties
            links["numbers"] = links.pop("numbers")
        selected = Version.compose(overlay.get_version().layers[0], [(HandleEnum.OVERLAY, earlier)])

    def verify(database):
        root = database.get_handle("main")
        overlay = next(child for child in root.iterator() if child.get_id() == overlay_id)
        assert _entries(overlay, record) == (("a", 0), ("z", 8))
        assert _entries(overlay.at(born), record) == (("z", 8), ("a", 0))
        # This local publication observed the later ancestor during its commit.
        with pytest.raises(NotThere, match="version"):
            overlay.at(selected)

    with catalog.open(database_id=identity, read_only=True) as database:
        verify(database)
    working_sets = _displace(catalog, path, identity, overlay_id)
    with catalog.open(database_id=identity) as database:
        verify(database)
    _assert_rebuilt(working_sets)


def test_committed_detachment_and_same_reference_reattachment_starts_new_binding(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        with objects.transaction():
            topic = objects.create("concept", name="RestartedBinding")
            topic.properties["numbers"] = _property(objects, "numbers", "bigint", shape="map")
        with objects.transaction():
            record = instance_id(objects.create("RestartedBinding", numbers={"z": 8, "a": 0}))
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        fixed = overlay.at(overlay.get_version())
        context = ObjectHandle(overlay)
        with context.transaction():
            definition = context.get_concept("RestartedBinding").properties.pop("numbers")
        with context.transaction():
            context.get_concept("RestartedBinding").properties["numbers"] = definition
        assert _entries(fixed, record) == (("z", 8), ("a", 0))
        assert _entries(overlay, record) == (("a", 0), ("z", 8))

    working_sets = _displace(catalog, path, identity, overlay_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        overlay = next(child for child in root.iterator() if child.get_id() == overlay_id)
        assert _entries(overlay, record) == (("a", 0), ("z", 8))
        assert _entries(root, record) == (("z", 8), ("a", 0))
    _assert_rebuilt(working_sets)


@pytest.mark.parametrize("write", ("direct", "selected_merge", "full_merge"))
def test_map_update_retains_position_of_a_late_inherited_list_entry(native_catalog, write):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        with objects.transaction():
            topic = objects.create("concept", name="LateListEntry")
            topic.properties["numbers"] = _property(objects, "numbers", "bigint", shape="list")
        with objects.transaction():
            record = instance_id(objects.create("LateListEntry", numbers=[0]))
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        _legacy_map_shape(path, identity, overlay, "LateListEntry", "map")
        root.start_transaction()
        _put_number(root, record, 1, 1)
        root.commit()

        before = _entries(overlay, record)
        assert dict(before) == {0: 0, 1: 1}
        before_update = overlay.get_version()
        historical = overlay.at(before_update)
        overlay.start_transaction()
        _put_number(overlay, record, 1, 1)
        overlay.commit()
        assert overlay.get_version() == before_update

        expected = tuple((key, 17 if key == 1 else value) for key, value in before)
        if write == "direct":
            objects = ObjectHandle(overlay)
            with objects.transaction() as transaction:
                objects.get(record).numbers[1] = 17
                transaction._flush()
                assert _entries(overlay, record) == expected
        else:
            child = overlay.create_handle(HandleEnum.COW)
            objects = ObjectHandle(child)
            with objects.transaction():
                objects.get(record).numbers[1] = 17
            assert _entries(child, record) == expected
            if write == "selected_merge":
                child.merge_to_parent({PropertyKey(record, "numbers", 1)})
            else:
                child.merge()
        assert _entries(overlay, record) == expected
        assert _entries(historical, record) == before

    with catalog.open(database_id=identity, read_only=True) as database:
        root = database.get_handle("main")
        overlay = next(handle for handle in root.iterator() if handle.get_id() == overlay_id)
        assert _entries(overlay, record) == expected
    working_sets = _displace(catalog, path, identity, identity, overlay_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        overlay = next(handle for handle in root.iterator() if handle.get_id() == overlay_id)
        assert _entries(overlay, record) == expected
    _assert_rebuilt(working_sets)


@pytest.mark.parametrize("detached", (False, True), ids=("attached", "detached"))
def test_empty_map_activation_excludes_a_concurrent_overlay_list_writer(native_catalog, detached):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        with objects.transaction():
            topic = objects.create("concept", name="EmptyBeforeActivation")
            attached = _property(objects, "numbers", "bigint", shape="list")
            topic.properties["numbers"] = attached
            changed_definition = (
                _property(objects, "numbers", "bigint", shape="list") if detached else attached
            )
            definition_id = instance_id(changed_definition)
        with objects.transaction():
            record = instance_id(objects.create("EmptyBeforeActivation"))
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        cow = root.create_handle(HandleEnum.COW)
        if detached:
            with objects.transaction():
                del objects.get_concept("EmptyBeforeActivation").properties["numbers"]
        overlay.start_transaction()
        if detached:
            overlay.get_concept("EmptyBeforeActivation").set_keyed_property(
                "properties", "numbers", V(definition_id, T.CONCEPT_INSTANCE),
            )
        _put_number(overlay, record, 8, 80)
        _put_number(overlay, record, 0, 90)
        captured = root.get_version()

        def activate():
            with objects.transaction():
                objects.get(definition_id).shape = "map"

        # Both published lists are empty while the overlay holds a writer.
        # The prospective defining property can also be absent from the published graph.
        expected = ((0, 90), (8, 80))
        try:
            activate()
        except (WriterBusy, SchemaChanged):
            assert root.get_version() == captured
            overlay.commit()
            activate()
        else:
            try:
                overlay.commit()
            except SchemaChanged:
                expected = None if detached else ()

        def check(overlay):
            if expected is None:
                assert list(ObjectHandle(overlay).get(record).numbers) == []
            else:
                assert _entries(overlay, record) == expected

        check(overlay)
        assert list(ObjectHandle(cow).get(record).numbers) == []

    working_sets = _displace(catalog, path, identity, identity, overlay_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        overlay = next(handle for handle in root.iterator() if handle.get_id() == overlay_id)
        check(overlay)
    _assert_rebuilt(working_sets)


def test_map_activation_reserves_also_a_shadowed_publishing_write(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        with objects.transaction():
            item = objects.create("concept", name="ShadowedList")
            item.properties["numbers"] = _property(objects, "numbers", "bigint", shape="list")
            other = objects.create("concept", name="AlternativeList")
            other.properties["numbers"] = _property(objects, "numbers", "bigint", shape="list")
        with objects.transaction():
            record = instance_id(objects.create("ShadowedList"))
        overlay = root.create_handle(HandleEnum.OVERLAY)
        overlay_id = overlay.get_id()
        over = ObjectHandle(overlay)
        _legacy_map_edit(
            path, identity, overlay,
            ("bind", instance_id(over.get_concept("ShadowedList")), "numbers",
             instance_id(over.get_concept("AlternativeList").properties["numbers"])),
            ("number", record, 0, 10), ("number", record, 1, 11),
        )
        # Advance the publisher's high-water beyond both overlay allocations.
        for key in (20, 21, 22):
            root.start_transaction()
            _put_number(root, record, key, key)
            root.commit()
            root.start_transaction()
            root.get_instance(record).remove_keyed_property("numbers", key)
            root.commit()
        prior = overlay.at(overlay.get_version())
        _legacy_map_edit(
            path, identity, root, ("number", record, 1, 100),
            ("shape", instance_id(objects.get_concept("AlternativeList").properties["numbers"]), "", "map"),
        )
        assert list(objects.get(record).numbers) == [100]
        assert list(ObjectHandle(prior).get(record).numbers) == [10, 11]
        assert _entries(overlay, record) == ((0, 10), (1, 11))

    working_sets = _displace(catalog, path, identity, identity, overlay_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        overlay = next(handle for handle in root.iterator() if handle.get_id() == overlay_id)
        assert list(ObjectHandle(root).get(record).numbers) == [100]
        assert _entries(overlay, record) == ((0, 10), (1, 11))
    _assert_rebuilt(working_sets)


@pytest.mark.parametrize("full", (False, True), ids=("selected", "full"))
def test_migration_vocabulary_preserves_an_unmanaged_same_value_map_move(native_catalog, full):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)

    def merge(handle):
        if full:
            return handle.merge()
        return handle.merge_to_parent({PropertyKey(record, "numbers", "a")})

    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        with objects.transaction():
            install(objects)
            topic = objects.create("concept", name="UnmanagedMapMove")
            topic.properties["numbers"] = _property(objects, "numbers", "bigint", shape="map")
        with objects.transaction():
            record = instance_id(objects.create("UnmanagedMapMove", numbers={"a": 1, "b": 2}))
        historical = root.at(root.get_version())
        child = root.create_handle(HandleEnum.COW)
        child_id = child.get_id()
        child_objects = ObjectHandle(child)
        with child_objects.transaction():
            numbers = child_objects.get(record).numbers
            numbers["a"] = numbers.pop("a")
        before = root.get_version().layers[0].change_number
        moved = merge(child)
        assert moved == before + 1
        assert _entries(root, record) == (("b", 2), ("a", 1))
        assert _entries(historical, record) == (("a", 1), ("b", 2))
        assert merge(child) == moved
        ordered = root.reading(record, "numbers", entries=True, entry_order="insertion")
        assert root.reading(
            record, "numbers", QueryKey(None), entries=True, entry_order="insertion", cached=ordered,
        ) is ordered

    working_sets = _displace(catalog, path, identity, identity, child_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        child = next(handle for handle in root.iterator() if handle.get_id() == child_id)
        assert _entries(root, record) == (("b", 2), ("a", 1))
        assert merge(child) == moved
    _assert_rebuilt(working_sets)


class _ProjectionRunner(PythonMigrationRunner):
    canonical = False

    def _load(self, invocation, importer):
        original = super()._load(invocation, importer)
        if invocation.script.class_name != "ProjectNumbers" or not self.canonical:
            return original

        def canonical_projection(old, new):
            amount = old.amount
            new.numbers = {"a": amount, "b": amount + 1}

        return canonical_projection


def test_receiving_migration_reads_a_detached_child_map_in_its_order(native_catalog):
    path, identity, _, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        runner = _ProjectionRunner()
        configure_runner(objects, runner)
        with objects.transaction():
            install(objects)
            topic = objects.create("concept", name="DetachedMapOrder")
            topic.properties["amount"] = _property(objects, "amount", "bigint")
        with objects.transaction():
            record = instance_id(objects.create("DetachedMapOrder", amount=10))
        subject = root.get_concept("DetachedMapOrder").get_instance_id()
        before = root.schema(subject)[subject]
        amount, = before.properties
        numbers = _map_field()
        _stage(
            objects, before, (numbers,), (amount,), (numbers,), runner,
            "project_child_numbers", """\
class ProjectNumbers:
    def migrator(self, old, new):
        amount = old.amount
        new.numbers = {"b": amount + 1, "a": amount}
""", "ProjectNumbers",
        )
        child = root.create_handle(HandleEnum.COW)
        child_id = child.get_id()
        configure_runner(ObjectHandle(child), runner)
        midpoint = root.schema(subject)[subject]
        carried, = midpoint.properties
        first = _field("first_key", T.STRING)
        canonical = _field("canonical_key", T.STRING)
        _stage(
            objects, midpoint, (carried, first, canonical), (carried,), (first, canonical), runner,
            "read_child_numbers", """\
from gyldan.migrations import migration_view

class ReadChildNumbers:
    def migrator(self, old, new):
        new.first_key = next(iter(old.numbers)).value
        new.canonical_key = next(iter(migration_view(old).keys("numbers"))).value
""", "ReadChildNumbers",
        )
        runner.canonical = True
        with objects.transaction():
            assert objects.get(record).first_key == "a"
        runner.canonical = False

        selected_a = PropertyKey(record, "numbers", "a")
        selected_b = PropertyKey(record, "numbers", "b")
        version = root.get_version()
        with pytest.raises(NotAcceptable, match="migration_dependency_missing"):
            child.merge_to_parent({selected_b})
        assert root.get_version() == version

        merged = child.merge_to_parent({selected_a, selected_b})
        assert merged == version.layers[0].change_number + 1
        assert objects.get(record).first_key == "b"
        assert objects.get(record).canonical_key == "a"
        assert child.merge_to_parent({selected_a, selected_b}) == merged

    working_sets = _displace(catalog, path, identity, identity, child_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle("main")
        objects = ObjectHandle(root)
        runner = _ProjectionRunner()
        configure_runner(objects, runner)
        child = next(handle for handle in root.iterator() if handle.get_id() == child_id)
        configure_runner(ObjectHandle(child), runner)
        assert objects.get(record).first_key == "b"
        assert objects.get(record).canonical_key == "a"
        assert child.merge_to_parent({selected_a, selected_b}) == merged
    _assert_rebuilt(working_sets)
