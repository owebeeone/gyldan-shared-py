"""Core Py and generated-object contracts against installed, persistent Shared."""

import subprocess
import sys
from pathlib import Path

import pytest
from gyldan import KeyMap, ObjectHandle, QueryKey, current, instance_id, query
from gyldan import folders
from gyldan_core import (
    ROOT_CONCEPT_ID, ROOT_PROPERTY_CONCEPT_ID,
    Condition, Handle, HandleEnum, LayerChange, NotAcceptable, NotAllowed, NotThere,
    PropertyKey, SortTerm, StorageIf, Test as Predicate,
)
from gyldan_core import PropertyType as T
from gyldan_core import PropertyValue as V
from gyldan_core.conformance.cases import ModelCases
from gyldan_core.conformance.layer_cases import (
    LayerCases, _assert_legacy_fallback_refusal_and_repair, _legacy_fallback_fixture,
)
from gyldan_core.conformance.lens_cases import LensCases
from gyldan_core.conformance.query_cases import QueryCases
import gyldan_shared as shared


def test_scalar_reuse_respects_visibility_and_caller_default(native_catalog):
    root, identity, _, _ = native_catalog
    with shared.Catalog(root).open(database_id=identity) as database:
        handle = database.get_handle()
        with handle.transaction():
            handle.define_concept("Item", {"text": "string", "optional": "string"})
            key = handle.create_record("Item", {"text": "before"})
        live = handle.get_instance(key)
        fixed = handle.snapshot(committed=True).get_instance(key)
        assert live.get_property_or("text").value == fixed.get_property_or("text").value == "before"
        with handle.transaction():
            handle.set(key, "text", "after")
        assert live.get_property_or("text").value == "after"
        assert fixed.get_property_or("text").value == "before"
        for default in ("one", "two"):
            assert fixed.get_property_or("optional", default) == default


def test_committed_page_preserves_snapshot_visibility_and_cursor_order(native_catalog):
    root, identity, _, _ = native_catalog
    with shared.Catalog(root).open(database_id=identity) as database:
        handle = database.get_handle()
        with handle.transaction():
            handle.define_concept("PageEvent", {
                "recorded_at": "string", "in_scope": "boolean", "note": "string",
            })
            concept_id = handle.get_concept("PageEvent").get_instance_id()

            tied = [
                handle.create_record("PageEvent", {"recorded_at": "2", "in_scope": True})
                for _ in range(51)
            ]
            oldest = handle.create_record("PageEvent", {
                "recorded_at": "1", "in_scope": True, "note": "oldest",
            })
            excluded = handle.create_record("PageEvent", {
                "recorded_at": "3", "in_scope": False,
            })

        read_options = {
            "order": (SortTerm("recorded_at", descending=True),),
            "fields": ("recorded_at", "note"),
        }
        condition = Condition.leaf("in_scope", Predicate.equals(V(True, T.BOOLEAN)))
        fixed = handle.snapshot(committed=True)

        def read(view=fixed, **options):
            return view.read_committed_page(concept_id, condition, **read_options, **options)

        expected = sorted(tied, reverse=True)
        first = read(descending_identity=True)
        assert first == {
            "rows": [(row, {"recorded_at": "2", "note": None}) for row in expected[:50]],
            "next_after": expected[49],
        }
        assert read(after=first["next_after"], descending_identity=True) == {
            "rows": [(expected[50], {"recorded_at": "2", "note": None}),
                     (oldest, {"recorded_at": "1", "note": "oldest"})],
            "next_after": None,
        }
        assert read(limit=1)["rows"][0][0] == expected[-1]
        assert read(after=oldest, descending_identity=True) == {"rows": [], "next_after": None}
        with pytest.raises(ValueError, match="cursor is no longer visible"):
            read(after=excluded, descending_identity=True)
        with pytest.raises(ValueError, match="fixed committed handle"):
            read(handle)

        with handle.transaction():
            latest = handle.create_record("PageEvent", {"recorded_at": "4", "in_scope": True})
            with pytest.raises(ValueError, match="fixed committed handle"):
                read(handle.snapshot())
            assert read(handle.snapshot(committed=True), descending_identity=True) == first
        assert read(descending_identity=True) == first
        assert read(handle.snapshot(committed=True), descending_identity=True)["rows"][0][0] == latest

        with handle.transaction():
            handle.install_migrations()
        assert read(descending_identity=True) == first
        with pytest.raises(NotAllowed, match="committed_read_requires_serialization"):
            read(handle.snapshot(committed=True))

    with pytest.raises(NotAllowed, match="storage_closed"):
        read()


def header_layout(path):
    """The B+ and radix node sizes recorded in a working copy's root file."""
    with path.open("rb") as stream:
        prefix = stream.read(32)
        assert prefix[16:20] == b"\x00\x04\x00\x00"
        common_size = int.from_bytes(prefix[24:28], "big")
        stream.seek(common_size + 144)
        return tuple(int.from_bytes(stream.read(8), "big") for _ in range(2))


def test_default_tree_layout_is_one_value_everywhere(tmp_path, filesystem_at):
    """Python repeats the default sizes; the native library holds its own copy."""
    if filesystem_at(tmp_path) not in (None, "NTFS"):
        pytest.skip("Fresh native database creation requires a supported filesystem")
    from gyldan_shared.cli import parser

    default = shared.TreeLayout()
    expected = (default.bplus_node_size, default.radix_node_size)
    assert expected == (14, 32)
    arguments = parser().parse_args(["create", "defaults"])
    assert (arguments.bplus_node_size, arguments.radix_node_size) == expected

    path = tmp_path / "catalog"
    catalog = shared.Catalog(path)
    with catalog.create("defaults") as database:
        root = database.get_handle()
        root_id = root.get_id()
        child_id = root.create_handle(HandleEnum.COW).get_id()
        sibling = ObjectHandle(root).create_handle(HandleEnum.OVERLAY)
        sibling_id = sibling.get_version().layers[0].handle_uuid
    files = path / ".gyldan"

    def recorded():
        return [
            header_layout(next(files.glob(f"*.u{handle.replace('-', '')}.*.root.gyldan")))
            for handle in (root_id, child_id, sibling_id)
        ]

    assert recorded() == [expected] * 3
    # A rebuild with no layout options falls back to the native default.
    displaced = tmp_path / "working-copies"
    displaced.mkdir()
    for file in files.glob("*.gyldan"):
        file.replace(displaced / file.name)
    with catalog.open(name="defaults") as database:
        assert len(tuple(database.get_handle().iterator())) == 3
    assert recorded() == [expected] * 3


def test_per_handle_tree_layout_can_change_on_journal_rebuild(tmp_path, filesystem_at):
    if filesystem_at(tmp_path) not in (None, "NTFS"):
        pytest.skip("Fresh native database creation requires a supported filesystem")

    class LayoutRecord:
        number: int

    path = tmp_path / "catalog"
    catalog = shared.Catalog(path)
    with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
        catalog.create("layout", radix_node_size=1)
    assert not path.exists()
    with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
        catalog.create("layout", radix_node_size=2**28)
    assert not path.exists()
    with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
        catalog.create("layout", bplus_node_size=2**63 - 3)
    assert not path.exists()
    with catalog.create("layout", bplus_node_size=33, radix_node_size=5) as database:
        root = database.get_handle()
        root_id = root.get_id()
        with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
            root.create_handle(HandleEnum.OVERLAY, bplus_node_size=True)
        with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
            root.create_handle(HandleEnum.OVERLAY, radix_node_size=2**28)
        assert len(tuple(root.iterator())) == 1
        parent = ObjectHandle(root)
        with parent.transaction():
            parent.define(LayoutRecord)
        with parent.transaction():
            parent_ids = [instance_id(parent.create("LayoutRecord", number=i)) for i in range(80)]
        child = root.create_handle(HandleEnum.COW, bplus_node_size=2, radix_node_size=3)
        child_id = child.get_id()
        child_objects = ObjectHandle(child)
        with child_objects.transaction():
            child_objects.get(parent_ids[0]).number = -1
            child_record = child_objects.create("LayoutRecord", number=100)
            child_record_id = instance_id(child_record)
        sibling = parent.create_handle(HandleEnum.OVERLAY, bplus_node_size=732, radix_node_size=33)
        sibling_id = sibling.get_version().layers[0].handle_uuid

    files = path / ".gyldan"

    def working_root(handle_id):
        return next(files.glob(f"*.u{handle_id.replace('-', '')}.*.root.gyldan"))

    assert header_layout(working_root(root_id)) == (33, 5)
    assert header_layout(working_root(child_id)) == (2, 3)
    assert header_layout(working_root(sibling_id)) == (732, 33)

    def journal_headers():
        headers = {}
        for journal in files.glob("*.jrnl"):
            with journal.open("rb") as stream:
                prefix = stream.read(32)
                assert prefix[16:20] == b"\x00\x01\x00\x00"
                common_size = int.from_bytes(prefix[24:28], "big")
                stream.seek(common_size)
                kind = stream.read(64)
                assert kind[40:60] == bytes(20)
                headers[journal.name] = prefix, kind
        return headers

    before = journal_headers()
    assert len(before) == 3

    def verify(database):
        root = database.get_handle()
        handles = {handle.get_id(): handle for handle in root.iterator()}
        parent = ObjectHandle(root)
        child = ObjectHandle(handles[child_id])
        sibling = ObjectHandle(handles[sibling_id])
        assert [parent.get(identity).number for identity in parent_ids] == list(range(80))
        assert child.get(parent_ids[0]).number == -1
        assert child.get(child_record_id).number == 100
        assert sibling.get(parent_ids[0]).number == 0

    with catalog.open(name="layout", read_only=True) as database:
        verify(database)
    with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
        shared.TreeLayout(bplus_node_size=1)
    with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
        shared.TreeLayout(radix_node_size=True)
    with pytest.raises(TypeError, match="TreeLayout"):
        catalog.open(name="layout", replay_tree_layouts={root_id: (8, 64)})
    with pytest.raises(TypeError, match="TreeLayout"):
        catalog.open(name="layout", default_tree_layout=(8, 64))
    default_layout = shared.TreeLayout(bplus_node_size=5, radix_node_size=732)
    with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
        catalog.open(name="layout", read_only=True, default_tree_layout=default_layout)
    with catalog.open(name="layout", default_tree_layout=default_layout) as database:
        verify(database)
    assert header_layout(working_root(root_id)) == (33, 5)
    assert header_layout(working_root(child_id)) == (2, 3)
    displaced = tmp_path / "working-copies"
    displaced.mkdir()
    for file in files.glob("*.gyldan"):
        file.replace(displaced / file.name)
    whole_journals = {journal: journal.read_bytes() for journal in files.glob("*.jrnl")}
    with pytest.raises(NotAcceptable, match="invalid_tree_layout"):
        catalog.open(name="layout", default_tree_layout=shared.TreeLayout(radix_node_size=2**28))
    assert not list(files.glob("*.gyldan"))
    assert all(journal.read_bytes() == content for journal, content in whole_journals.items())
    with catalog.open(name="layout", default_tree_layout=default_layout) as database:
        verify(database)
    assert header_layout(working_root(root_id)) == (5, 732)
    assert header_layout(working_root(child_id)) == (5, 732)
    assert header_layout(working_root(sibling_id)) == (5, 732)
    assert journal_headers() == before
    with catalog.open(name="layout", read_only=True) as database:
        verify(database)

    displaced_child = tmp_path / "child-working-copy"
    displaced_child.mkdir()
    for file in files.glob(f"*.u{child_id.replace('-', '')}.*.gyldan"):
        file.replace(displaced_child / file.name)
    override = shared.TreeLayout(bplus_node_size=3, radix_node_size=2)
    with catalog.open(name="layout", default_tree_layout=default_layout,
                      replay_tree_layouts={child_id: override}) as database:
        verify(database)
    assert header_layout(working_root(root_id)) == (5, 732)
    assert header_layout(working_root(child_id)) == (3, 2)
    assert header_layout(working_root(sibling_id)) == (5, 732)
    assert journal_headers() == before


class TestNativeModel(ModelCases):
    pass


class TestNativeLayers(LayerCases):
    pass


def test_replayed_incompatible_binding_allows_only_the_unchanged_pair_or_repair(native_catalog):
    from test_map_order_integration import _assert_rebuilt, _displace, _legacy_map_edit

    path, identity, _, _ = native_catalog
    catalog = shared.Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle()
        child, concept, parent, local, replacement = _legacy_fallback_fixture(root)
        root_id, child_id = root.get_id(), child.get_id()
        _legacy_map_edit(path, identity, child, ("bind", concept, "sample", local))

    working_sets = _displace(catalog, path, identity, root_id, child_id)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle()
        child = next(handle for handle in root.iterator() if handle.get_id() == child_id)
        _assert_legacy_fallback_refusal_and_repair(root, child, concept, parent, local, replacement)
    _assert_rebuilt(working_sets)


@pytest.mark.parametrize("identity", [ROOT_CONCEPT_ID, ROOT_PROPERTY_CONCEPT_ID])
def test_bootstrap_revision_follows_selected_layer(storage_factory, identity):
    root = storage_factory().get_handle("root")
    before_bootstrap = root.at(0)
    with pytest.raises(NotThere) as error:
        before_bootstrap.last_change_number(identity)
    assert error.value.reason == "unknown_instance"

    child = root.create_handle(HandleEnum.OVERLAY)
    root_zero = LayerChange(root.get_id(), 0)
    child_zero = LayerChange(child.get_id(), 0)
    for handle in (root, child):
        assert handle.get_instance(identity).get_instance_id() == identity
        assert handle.history(identity) == ()
        assert handle.previous(identity) is None
    assert root.last_change_number(identity) == root_zero
    assert child.last_change_number(identity) == child_zero
    assert child.history(identity, layer_uuid=root.get_id()) == ()
    assert child.last_change_number(identity, layer_uuid=root.get_id()) == root_zero
    with pytest.raises(NotThere) as error:
        root.last_change_number(identity, layer_uuid=child.get_id())
    assert error.value.reason == "unknown_branch"
    with pytest.raises(NotAcceptable) as error:
        root.last_change_number(identity, layer_uuid="invalid")
    assert error.value.reason == "invalid_uuid"

    bootstrap = root.snapshot()
    root.start_transaction()
    root.get_instance(identity).set_property("python_name", V("Edited", T.STRING))
    assert root.last_change_number(identity) == root_zero
    edited = LayerChange(root.get_id(), root.commit())
    assert root.history(identity) == (edited,)
    assert root.last_change_number(identity) == edited
    assert child.last_change_number(identity, layer_uuid=root.get_id()) == edited
    assert child.last_change_number(identity) == child_zero
    assert bootstrap.history(identity) == ()
    assert bootstrap.last_change_number(identity) == root_zero

    child.start_transaction()
    child.get_instance(identity).set_property("python_name", V("ChildEdited", T.STRING))
    child_edit = LayerChange(child.get_id(), child.commit())
    assert child.last_change_number(identity) == child_edit
    assert child.last_change_number(identity, layer_uuid=root.get_id()) == edited


def test_nonbootstrap_revision_requires_a_recorded_change(storage_factory):
    root = storage_factory().get_handle("root")
    root.start_transaction()
    component = root.get_concept("concept").get_concept_builder("Component").build()
    created = LayerChange(root.get_id(), root.commit())
    assert root.history(component) == (created,)
    assert root.last_change_number(component) == created

    child = root.create_handle(HandleEnum.OVERLAY)
    assert child.get_instance(component).get_instance_id() == component
    assert child.history(component) == ()
    assert child.last_change_number(component, layer_uuid=root.get_id()) == created
    with pytest.raises(NotThere) as error:
        child.last_change_number(component)
    assert error.value.reason == "change"

    unknown = "00000000-0000-0000-0000-000000000001"
    for read in (root.get_instance, root.history, root.last_change_number):
        with pytest.raises(NotThere) as error:
            read(unknown)
        assert error.value.reason == "unknown_instance"


class TestNativeQuery(QueryCases):
    # Every merge records its lifecycle intent in Main's journal.
    merges_need_root_writer = True


class TestNativeLens(LensCases):
    @pytest.fixture
    def lens(self, native_lens):
        # Each case opens a copy of one session-wide build (conftest.py).
        return native_lens


def test_property_validator_enforces_writes_and_persists_on_reopen(native_catalog):
    from gyldan_core.validation import field, value
    from gyldan_validator import Rule

    root, identity, _, _ = native_catalog
    with shared.Catalog(root).open(database_id=identity) as database:
        handle = database.get_handle("main")
        handle.start_transaction()
        with pytest.raises(NotAcceptable, match="validator_failed"):
            handle.get_concept("concept").get_concept_builder("Bad\x00Name").build()
        concept = handle.get_instance(
            handle.get_concept("concept").get_concept_builder("Measurement").build()
        )
        with pytest.raises(NotAcceptable, match="validator_failed"):
            concept.define_property("bad\x00name", T.NUMBER, False)
        with pytest.raises(NotAcceptable, match="validator_failed"):
            concept.define_property("score", T.NUMBER, False, V(-1, T.NUMBER),
                                    validator=value >= 0)
        with pytest.raises(NotAcceptable, match="unsupported_validator"):
            concept.define_property("other", T.NUMBER, False, validator=value > field("score"))
        definition_id = concept.define_property(
            "score", T.NUMBER, False, V(2, T.NUMBER), validator=value >= 0
        )
        instance_id = concept.create_instance()
        instance = handle.get_instance(instance_id)
        instance.set_property("score", V(5, T.NUMBER))
        with pytest.raises(NotAcceptable, match="validator_failed"):
            instance.set_property("score", V(-1, T.NUMBER))
        handle.commit()

    with shared.Catalog(root).open(database_id=identity) as database:
        handle = database.get_handle("main")
        stored = handle.get_instance(definition_id).get_property("validator").value
        assert Rule.from_json(stored).to_json() == (value >= 0).to_json()
        assert handle.get_instance(instance_id).get_property("score") == V(5, T.NUMBER)
        reading = handle.reading(instance_id, "score")
        assert dict(reading.definition.metadata)["validator"] == V(stored, T.STRING)
        point = handle.describe_instance(instance_id)
        descriptor = point.descriptors[point.concept_id]
        score = next(prop for prop in descriptor.properties if prop.name == "score")
        assert dict(score.metadata)["validator"] == V(stored, T.STRING)
        cursor = handle.instances_of(point.concept_id)
        row = next(iter(cursor))
        assert cursor.metadata(row).descriptors[point.concept_id] == descriptor
        handle.start_transaction()
        with pytest.raises(NotAcceptable, match="validator_failed"):
            handle.get_instance(instance_id).set_property("score", V(-1, T.NUMBER))
        handle.rollback()


def test_refused_redefinition_keeps_builtin_validator_and_default(storage_factory):
    from gyldan_core.validation import value

    handle = storage_factory().get_handle("main")
    concept = handle.get_concept("concept")
    definition = concept.get_property_definition("name")
    original_rule = definition.get_property("validator")
    default = V("some_name", T.STRING)
    handle.start_transaction()
    definition.set_property("default", default)
    handle.commit()
    before = handle.get_version()
    handle.start_transaction()
    with pytest.raises(NotAcceptable, match="unsupported_validator"):
        concept.define_property("name", T.STRING, False)
    with pytest.raises(NotAcceptable, match="unsupported_validator"):
        concept.define_property("name", T.STRING, False, validator=value != "invalid")
    assert definition.get_property("default") == default
    assert definition.get_property("validator") == original_rule
    handle.commit()
    assert handle.get_version() == before


@pytest.mark.parametrize("store_noncanonical_rule", [False, True])
def test_redefinition_preserves_explicit_builtin_validator(storage_factory, store_noncanonical_rule):
    from gyldan_validator import Rule

    handle = storage_factory().get_handle("main")
    concept = handle.get_concept("concept")
    property_concept = handle.get_concept("property")
    definition = concept.get_property_definition("name")
    original_rule = definition.get_property("validator")
    default = V("new_name", T.STRING)
    if store_noncanonical_rule:
        noncanonical = V("\n" + original_rule.value, T.STRING)
        handle.start_transaction()
        definition.set_property("validator", noncanonical)
        handle.commit()
        assert definition.get_property("validator") == noncanonical

    handle.start_transaction()
    identity = concept.define_property("name", T.STRING, True, default,
                                       validator=Rule.from_json(original_rule.value))
    assert identity == definition.get_instance_id()
    with pytest.raises(NotAcceptable, match="validator_failed"):
        concept.get_concept_builder("invalid-name").build()
    handle.commit()

    for owner in (concept, property_concept):
        definition = owner.get_property_definition("name")
        assert definition.get_instance_id() == identity
        assert definition.get_property("default") == default
        assert definition.get_property("validator") == original_rule


@pytest.mark.parametrize("define_on_ancestor", [False, True])
def test_refused_property_attachment_leaves_no_definition(storage_factory, define_on_ancestor):
    handle = storage_factory().get_handle("main")
    concept = handle.get_concept("concept")
    property_id = handle.get_concept("property").get_instance_id()

    def visible_properties():
        return {item.get_instance_id() for item in handle.instances_of(property_id)}

    handle.start_transaction()
    base_id = concept.get_concept_builder("Base").build()
    base = handle.get_instance(base_id)
    builder = concept.get_concept_builder("Derived")
    builder.set_keyed_property("extends", base_id, V(base_id, T.CONCEPT_INSTANCE))
    derived = handle.get_instance(builder.build())
    existing_owner, candidate_owner = (derived, base) if define_on_ancestor else (base, derived)
    existing = existing_owner.define_property("title", T.STRING, False)
    handle.commit()

    before = visible_properties()
    handle.start_transaction()
    with pytest.raises(NotAcceptable, match="conflicting_definition|definition_conflict"):
        candidate_owner.define_property("title", T.STRING, False)
    assert visible_properties() == before
    assert "title" not in candidate_owner.get_own_property_definitions()
    added = candidate_owner.define_property("subtitle", T.STRING, False)
    handle.commit()

    assert visible_properties() == before | {added}
    assert derived.get_property_definition("title").get_instance_id() == existing
    assert candidate_owner.get_property_definition("subtitle").get_instance_id() == added


def test_use_property_rejects_incomplete_or_wrong_kind_definitions(storage_factory):
    handle = storage_factory().get_handle("main")
    property_concept = handle.get_concept("property")
    with handle.transaction():
        owner_id = handle.get_concept("concept").get_concept_builder("AttachmentOwner").build()
        owner = handle.get_instance(owner_id)
        for missing in ("required", "property_type", "name"):
            name = "" if missing == "name" else f"missing_{missing}"
            builder = property_concept.get_concept_builder(name)
            if missing != "property_type":
                builder.set_property("property_type", V("number", T.STRING))
            if missing != "required":
                builder.set_property("required", V(False, T.BOOLEAN))
            incomplete = builder.build()
            with pytest.raises(NotAcceptable):
                owner.use_property(incomplete)
        with pytest.raises(NotAcceptable):
            owner.use_property(owner_id)
        assert owner.get_own_property_definitions() == {}

        builder = property_concept.get_concept_builder("score")
        builder.set_property("property_type", V("number", T.STRING))
        builder.set_property("required", V(False, T.BOOLEAN))
        valid = builder.build()
        owner.use_property(valid)
        instance = owner.create_instance()
        handle.get_instance(instance).set_property("score", V(7, T.NUMBER))

    assert set(owner.get_own_property_definitions()) == {"score"}
    assert owner.get_property_definition("score").get_instance_id() == valid
    assert handle.get_instance(instance).get_property("score") == V(7, T.NUMBER)


def test_use_property_preserves_writer_admission_errors(native_catalog):
    from uuid import uuid4

    root, identity, _, _ = native_catalog
    unknown = str(uuid4())
    with shared.Catalog(root).open(database_id=identity) as database:
        handle = database.get_handle("main")
        with pytest.raises(NotAllowed, match="no_transaction"):
            handle.get_concept("concept").use_property(unknown)
        with pytest.raises(NotAllowed, match="fixed_handle"):
            handle.snapshot().get_concept("concept").use_property(unknown)
        with handle.transaction():
            with pytest.raises(NotAcceptable):
                handle.get_concept("concept").use_property(unknown)

    with shared.Catalog(root).open(database_id=identity, read_only=True) as database:
        concept = database.get_handle("main").get_concept("concept")
        with pytest.raises(NotAllowed, match="read_only"):
            concept.use_property(unknown)


def test_redefinition_preserves_read_only_admission_error(native_catalog):
    root, identity, _, _ = native_catalog
    with shared.Catalog(root).open(database_id=identity) as database:
        database.get_handle("main")
    with shared.Catalog(root).open(database_id=identity, read_only=True) as database:
        concept = database.get_handle("main").get_concept("concept")
        with pytest.raises(NotAllowed, match="read_only"):
            concept.define_property("name", T.STRING, False)


def test_redefinition_refuses_bad_reference_before_staging_edits(storage_factory):
    from uuid import uuid4

    handle = storage_factory().get_handle("main")
    with handle.transaction():
        concept_id = handle.get_concept("concept").get_concept_builder("Record").build()
        concept = handle.get_instance(concept_id)
        identity = concept.define_property("item", T.STRING, False, V("old", T.STRING))
    before = handle.get_version()
    with handle.transaction():
        with pytest.raises(NotAcceptable, match="wrong_reference_target"):
            concept.define_property("item", T.CONCEPT_INSTANCE, True,
                                    V(str(uuid4()), T.CONCEPT_INSTANCE))
        definition = handle.get_instance(identity)
        assert definition.get_property("default") == V("old", T.STRING)
        assert definition.get_property("property_type") == V("string", T.STRING)
        assert definition.get_property("required") == V(False, T.BOOLEAN)
    assert handle.get_version() == before
    with handle.transaction():
        assert concept.define_property("item", T.NUMBER, True, V(3, T.NUMBER)) == identity
        assert concept.define_property("item", T.NUMBER, False) == identity
        assert concept.define_property("item", T.STRING, True, V("new", T.STRING)) == identity
    assert handle.get_instance(identity).get_property("default") == V("new", T.STRING)


@pytest.fixture
def library(native_catalog):
    root, identity, _, _ = native_catalog
    with shared.Catalog(root).open(database_id=identity) as database:
        backend = database.get_handle("main")
        objects = ObjectHandle(backend)
        folders.install_folders(objects)

        class Book:
            title: str
            pages: float
            serial: int

        with objects.transaction():
            book = objects.define(Book)
            folders.allow_in_folders(book)
            book.properties["title"].default = "untitled"
            for name, kind, shape in (
                ("tags", "string", "list"),
                ("ratings", "number", "map"),
                ("misc", "unknown", "scalar"),
                ("nullable", "null", "scalar"),
            ):
                book.properties[name] = objects.create(
                    "property", name=name, property_type=kind, required=False, shape=shape
                )
            person = objects.create("concept", name="Person")
            person.properties["name"] = objects.create(
                "property", name="name", property_type="string", required=False
            )
        with objects.transaction():
            book.properties["author"] = objects.create(
                "property", name="author", property_type="concept_instance",
                required=False, target_concept=person,
            )
        with objects.transaction():
            frank = objects.create("Person", name="Frank Herbert")
            dune = objects.create(
                "Book", name="Dune", title="Dune", pages=412, serial=1 << 200,
                tags=["sf", "classic"], author=frank,
            )
            blank = objects.create("Book")
            shelf = objects.create("Folder", name="Reading")
            folders.add(shelf, dune)
        yield root, database, backend, objects, book, dune, blank, frank, shelf


def test_generated_book_identity_inheritance_and_native_readings(library):
    _, database, backend, objects, _, dune, blank, frank, shelf = library
    assert isinstance(database, StorageIf) and isinstance(backend, Handle)
    assert database.get_handle("main") is backend
    assert database.database_identity() is backend.database_identity()
    Book = objects.get_class("Book")
    assert type(dune) is Book and Book.__name__ == "Book"
    assert isinstance(dune, objects.get_class("FolderEntry"))
    assert objects.get(instance_id(dune)) is dune
    assert dune.author is frank and dune.serial == 1 << 200
    assert dune.tags == ("sf", "classic") and blank.title == "untitled"
    assert folders.entries(shelf) == (dune,)
    assert folders.folders_of(dune) == (shelf,)
    scalar = backend.reading(instance_id(dune), "author")
    assert scalar.value == V(instance_id(frank), T.CONCEPT_INSTANCE)
    assert scalar.reference.instance_id == instance_id(frank)
    entries = backend.reading(instance_id(shelf), "entries", entries=True)
    assert entries.entries == (
        (QueryKey(instance_id(dune)), V(instance_id(dune), T.CONCEPT_INSTANCE)),
    )
    assert entries.references[QueryKey(instance_id(dune))].concept_id == (
        backend.get_concept("Book").get_instance_id()
    )


def test_persistent_reopen_fixed_history_and_rollback(library):
    root, database, backend, objects, _, dune, _, _, shelf = library
    original = objects.get_version()
    dune_id, shelf_id = instance_id(dune), instance_id(shelf)
    with pytest.raises(ValueError, match="abort"), objects.transaction():
        dune.title = "uncommitted"
        dune.tags.append("discarded")
        raise ValueError("abort")
    assert dune.title == "Dune" and dune.tags == ("sf", "classic")
    assert objects.get_version() == original
    with objects.transaction():
        dune.title = "Dune Messiah"
        dune.pages = 500
        folders.remove(shelf, dune)
        assert current(dune).title == "Dune"
    saved = objects.at(original)
    assert saved.get(dune_id).title == "Dune"
    assert folders.entries(saved.get(shelf_id))[0].title == "Dune"
    with pytest.raises(NotAllowed), saved.transaction():
        pass
    assert backend.previous(dune_id).get_property("title") == V("Dune", T.STRING)
    assert PropertyKey(dune_id, "title", None) in backend.changed_properties(
        backend.last_change_number(dune_id)
    )
    identity = database.database_id()
    database.close()
    with shared.Catalog(root).open(database_id=identity, read_only=True) as reopened:
        reader = ObjectHandle(reopened.get_handle("main"))
        assert reopened.is_read_only()
        assert reader.get(dune_id).title == "Dune Messiah"
        assert reader.get(dune_id).serial == 1 << 200
        assert folders.entries(reader.get(shelf_id)) == ()
        assert reader.at(original).get(dune_id).pages == 412
        assert reader.get(dune_id).author.name == "Frank Herbert"
        with pytest.raises(NotAllowed), reader.transaction():
            pass
    source = """
import sys
from gyldan import ObjectHandle, folders
from gyldan_shared import Catalog
path, database_id, book_id, folder_id, change = sys.argv[1:]
with Catalog(path).open(database_id=database_id, read_only=True) as database:
    objects = ObjectHandle(database.get_handle('main'))
    book = objects.get(book_id)
    assert type(book) is objects.get_class('Book')
    assert book.title == 'Dune Messiah' and book.serial == 1 << 200
    assert objects.at(int(change)).get(book_id).title == 'Dune'
    assert folders.entries(objects.get(folder_id)) == ()
assert 'gyldan_testing' not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-I", "-c", source, str(root), identity, dune_id, shelf_id,
         str(original.layers[0].change_number)],
        check=True, capture_output=True, text=True, timeout=60,
    )


def test_typed_bigint_null_reference_and_heterogeneous_keys(library):
    _, _, backend, objects, _, dune, _, _, _ = library
    keys = (QueryKey(True), QueryKey(1), QueryKey(1.0), QueryKey("1"),
            QueryKey(1 << 300), QueryKey("a\0λ"))
    with objects.transaction():
        dune.serial = 1  # The schema retains bigint even for a small integer.
        dune.nullable = None
        dune.author = None
        dune.misc = True
        dune.ratings = KeyMap((key, index) for index, key in enumerate(keys))
    raw = backend.get_instance(instance_id(dune))
    assert raw.get_property("serial") == V(1, T.BIGINT)
    assert raw.get_property("nullable") == V(None, T.NULL)
    assert raw.get_property("author") == V(None, T.CONCEPT_INSTANCE)
    assert raw.get_property("nullable") != raw.get_property("author")
    assert len(dune.ratings) == len(keys)
    for index, key in enumerate(keys):
        assert dune.ratings[key] == index
        assert raw.get_keyed_property("ratings", key) == V(index, T.NUMBER)
    q = query(type(dune))
    assert list(q.where(q.misc == True)) == [dune]  # noqa: E712
    assert list(q.where(q.misc == 1)) == []
    for index, key in enumerate(keys):
        assert list(q.where(q.ratings[key] == index)) == [dune]


def test_map_reinsertion_order_survives_warm_reopen_and_journal_replay(library):
    root, database, backend, objects, _, dune, _, _, _ = library
    record = instance_id(dune)
    keys = tuple(map(QueryKey, ("z", True, 1, 1.0, "a")))
    with objects.transaction():
        dune.ratings = KeyMap(zip(keys, range(len(keys))))
    captured = objects.get_version()
    with objects.transaction():
        value = dune.ratings[True]
        del dune.ratings[True]
        dune.ratings[True] = value
    expected = (keys[0], *keys[2:], keys[1])
    assert tuple(dune.ratings) == expected
    assert objects.get_version() != captured
    assert backend.get_instance(record).get_property_keys("ratings") == tuple(sorted(keys))
    identity = database.database_id()
    database.close()
    catalog = shared.Catalog(root)
    with catalog.open(database_id=identity, read_only=True) as warm:
        objects = ObjectHandle(warm.get_handle("main"))
        assert tuple(objects.get(record).ratings) == expected
        assert tuple(objects.at(captured).get(record).ratings) == keys

    journal = next(item.root_journal for item in catalog.databases() if item.database_id == identity)
    location = (root / ".gyldan" / journal).resolve(strict=True)
    pattern = f"{location.stem}.u{identity.replace('-', '')}.w*.gyldan"
    derived = tuple(location.parent.glob(pattern))
    assert any(item.name.endswith(".root.gyldan") for item in derived)
    displaced = root / "before-map-replay"
    displaced.mkdir()
    for item in derived:
        item.resolve(strict=True).relative_to(root.resolve(strict=True))
        item.rename(displaced / item.name).chmod(0o600)
    assert not tuple(location.parent.glob(pattern))
    with catalog.open(database_id=identity) as replayed:
        objects = ObjectHandle(replayed.get_handle("main"))
        assert tuple(objects.get(record).ratings) == expected
        assert tuple(objects.at(captured).get(record).ratings) == keys
    assert tuple(location.parent.glob(pattern))


def test_native_queries_derived_classes_and_folder_graph(library):
    _, _, backend, objects, book, dune, blank, frank, shelf = library
    with objects.transaction():
        novel = objects.create("concept", name="Novel")
        novel.extends[instance_id(book)] = book
    with objects.transaction():
        sequel = objects.create("Novel", name="Messiah", title="Messiah", pages=256)
        folders.add(shelf, sequel)
    q = query(objects.get_class("Book"))
    assert list(q.where((q.title == "Dune") & (q.pages.between(400, 500)))) == [dune]
    assert list(q.where(q.tags.contains("classic"))) == [dune]
    assert list(q.where(q.author == frank)) == [dune]
    assert blank in list(q.where(q.title.missing()))
    assert list(q.where(q.title == "untitled")) == []  # Queries do not apply defaults.
    found = q.where(q.title == "Messiah").first()
    assert found is sequel and type(found) is objects.get_class("Novel")
    assert isinstance(found, objects.get_class("Book"))
    folder_query = query(objects.get_class("Folder"))
    assert list(folder_query.where(folder_query.entries.contains(sequel))) == [shelf]
    assert set(instance_id(entry) for entry in folders.walk(shelf)) == {
        instance_id(dune), instance_id(sequel)
    }
    concept_id = backend.get_concept("Book").get_instance_id()
    cursor = backend.instances_of(concept_id)
    rows = tuple(cursor)
    before = cursor.metadata(rows[0])
    with objects.transaction():
        dune.pages = 600
    assert cursor.metadata(rows[0]) == before
    assert before.query_view.version != backend.get_version()


def test_combined_reading_cache_view_and_transaction_revision(library):
    _, _, backend, objects, book, dune, blank, _, _ = library
    identity = instance_id(dune)
    initial = backend.reading(identity, "pages")
    assert backend.reading(identity, "pages", cached=initial) is initial
    default = backend.reading(instance_id(blank), "title")
    assert default.value is None and default.definition.default == V("untitled", T.STRING)
    backend.start_transaction()
    try:
        pending = backend.reading(identity, "pages", cached=initial)
        assert pending.view.transaction_uuid and pending.view != initial.view
        assert backend.reading(identity, "pages", cached=pending) is pending
        backend.get_instance(identity).set_property("pages", V(700, T.NUMBER))
        changed = backend.reading(identity, "pages", cached=pending)
        assert changed.value == V(700, T.NUMBER)
        assert changed.view.transaction_uuid == pending.view.transaction_uuid
        assert changed.view.revision > pending.view.revision
        frozen_pending = backend.snapshot()
        assert frozen_pending.is_fixed()
        assert frozen_pending.get_instance(identity).get_property("pages") == V(700, T.NUMBER)
        assert backend.snapshot(committed=True).get_instance(identity).get_property("pages") == (
            V(412, T.NUMBER)
        )
        committed = backend.reading(identity, "pages", committed=True)
        assert committed.value == V(412, T.NUMBER)
    finally:
        backend.rollback()
    assert backend.reading(identity, "pages").value == V(412, T.NUMBER)
    assert frozen_pending.get_instance(identity).get_property("pages") == V(700, T.NUMBER)
    assert dune.pages == 412
    with objects.transaction():
        dune.pages = 800
    latest = backend.reading(identity, "pages", cached=initial)
    assert latest is not initial and latest.value == V(800, T.NUMBER)
    Book = type(dune)
    with objects.transaction():
        book.properties["title"].default = "new default"
    assert blank.title == "new default"
    assert objects.get_class("Book") is Book
    refreshed = backend.reading(instance_id(blank), "title", cached=default)
    assert refreshed is not default
    assert refreshed.definition.default == V("new default", T.STRING)


def test_close_rejects_retained_handles_cursors_and_cached_values(library):
    _, database, backend, _, _, dune, _, _, _ = library
    identity = instance_id(dune)
    reading = backend.reading(identity, "pages")
    fixed = backend.snapshot()
    cursor = backend.instances_of(backend.get_concept("Book").get_instance_id())
    row = next(iter(cursor))
    assert dune.pages == 412
    database.close()
    database.close()
    assert backend.is_closed() and fixed.is_closed()
    for action in (
        backend.get_version,
        fixed.get_version,
        lambda: backend.reading(identity, "pages", cached=reading),
        lambda: iter(cursor),
        lambda: cursor.metadata(row),
        lambda: dune.pages,
    ):
        with pytest.raises(NotAllowed):
            action()


def test_absent_native_removals_are_named_and_leave_the_transaction_usable(library):
    _, _, backend, _, _, dune, _, _, _ = library
    before = backend.get_version()
    backend.start_transaction()
    raw = backend.get_instance(instance_id(dune))
    with pytest.raises(NotThere):
        raw.remove_keyed_property("ratings", "absent")
    with pytest.raises(NotThere):
        raw.remove_property("misc")
    assert backend.in_transaction()
    backend.rollback()
    assert backend.get_version() == before


def test_books_example_uses_generated_classes_on_existing_native_catalog(native_catalog):
    root, identity, _, _ = native_catalog
    example = Path(__file__).resolve().parents[1] / "docs/examples/books.py"
    result = subprocess.run(
        [sys.executable, str(example), str(root), "--database-id", identity],
        check=True, capture_output=True, text=True, timeout=60,
    )
    assert "Generated class: Book" in result.stdout
    assert "Historical title: Dune" in result.stdout
    assert "Current title: Dune Messiah" in result.stdout
    assert "Folder entries: ['Dune Messiah']" in result.stdout


def test_child_by_id_checks_ownership_and_session(native_catalog):
    root, identity, _, seed = native_catalog
    catalog = shared.Catalog(root)
    with catalog.open(database_id=seed("other")[0]) as other:
        foreign = other.get_handle().create_handle(HandleEnum.OVERLAY).get_id()
    with catalog.open(database_id=identity) as writer:
        main = writer.get_handle()
        first = main.create_handle(HandleEnum.OVERLAY)
        grandchild = first.create_handle(HandleEnum.COW)
        peer = main.create_handle(HandleEnum.OVERLAY)
        with first.transaction():
            first.define_concept("Direct", {"count": "number"})
            key = first.create_record("Direct", {"count": 1})
        with catalog.open(database_id=identity, read_only=True) as database:
            reader = database.get_handle()
            relationships = database.handle_relationships()
            assert relationships == (
                (main.get_id(), ()),
                (first.get_id(), (main.get_id(),)),
                (peer.get_id(), (main.get_id(),)),
                (grandchild.get_id(), (first.get_id(),)),
            )
            selected = reader.child_by_id(first.get_id())
            assert selected.database_identity() is reader.database_identity()
            snapshot = selected.snapshot(committed=True)
            assert selected.child_by_id(grandchild.get_id()).get_id() == grandchild.get_id()
            for invalid in (reader.get_id(), foreign, grandchild.get_id()):
                with pytest.raises(NotThere):
                    reader.child_by_id(invalid)
            with pytest.raises(NotThere):
                selected.child_by_id(peer.get_id())
            with pytest.raises(NotAcceptable):
                reader.child_by_id("bad-id")
            with pytest.raises(NotAllowed):
                selected.start_transaction()
            with first.transaction():
                first.set(key, "count", 2)
            assert snapshot.record(key)["properties"]["count"] == 1
            assert selected.snapshot(committed=True).record(key)["properties"]["count"] == 2
            late = main.create_handle(HandleEnum.OVERLAY)
            assert reader.child_by_id(late.get_id()).get_id() == late.get_id()
            assert (late.get_id(), (main.get_id(),)) in database.handle_relationships()
        with pytest.raises(NotAllowed):
            database.handle_relationships()
        with pytest.raises(NotAllowed):
            reader.child_by_id(first.get_id())
