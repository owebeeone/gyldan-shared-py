"""Private native proof for normal typed create on the Shared provider."""

import pytest
from gyldan import ObjectHandle, concept, instance_id, query
from gyldan.migrations import (
    PythonMigrationRunner,
    check_migrations,
    configure_runner,
    install,
    prepare_schema_change,
    stage_schema_change,
)
from gyldan_core import NotAcceptable, NotAllowed, NotThere, PropertyType, PropertyValue
from gyldan_core.migrations import migration_callback
from gyldan_shared import Catalog
from gyldan_testing import MemoryStorage


class Sample:
    number: int
    text: str


@concept(name="Sample")
class SampleWithTag:
    number: int
    text: str
    tag: str


def _trace(backend, patch, transform=None):
    call = backend._core
    seen = []

    def observe(operation, *args):
        result = call(operation, *args) if transform is None else transform(call, operation, args)
        seen.append((operation, result))
        return result

    patch.setattr(backend, "_core", observe)
    return seen


def _operations(trace):
    return [operation for operation, _ in trace]


def _define_sample(owner):
    with owner.transaction():
        return owner.define(Sample)


def test_create_reuses_schema_and_wraps_fresh_uuid(native_catalog):
    folder, database_id, _, _ = native_catalog
    catalog = Catalog(folder)
    with catalog.open(database_id=database_id) as database:
        backend = database.get_handle("root")
        owner = ObjectHandle(backend)
        sample = _define_sample(owner)
        cls = owner.get_class(sample)
        with owner.transaction() as transaction:
            with pytest.MonkeyPatch.context() as patch:
                trace = _trace(backend, patch)
                first = owner.create(sample, number=10, text="first")
                second = owner.create(sample, number=20, text="second")
            ops = _operations(trace)
            assert ops.count("prepare_typed_create") == 1
            assert ops.count("create_typed_instance") == 2
            assert ops.count("transaction_info") == 4
            assert ops.count("is_closed") == 2
            assert not {"schema", "describe_instance", "create_instance", "get_instance"}.intersection(ops)
            assert type(first) is type(second) is cls
            assert owner.get(instance_id(first)) is first
            assert owner.get(instance_id(second)) is second
            assert transaction.created == [first, second]
        change = backend.get_version().layers[0]
        assert set(backend.created_instances(change)) == {instance_id(first), instance_id(second)}
    with catalog.open(database_id=database_id, read_only=True) as database:
        opened = ObjectHandle(database.get_handle("root"))
        assert [(row.number, row.text) for row in query(opened.get_class("Sample"))] == [
            (10, "first"), (20, "second"),
        ]


def test_native_rechecks_revision_after_alias_changes_schema(storage_factory, monkeypatch):
    database = storage_factory()
    backend = database.get_handle("root")
    alias = backend._wrap(database._extension.core_get_handle(
        database._capsule, "root", False,
    ))
    owner = ObjectHandle(backend)
    sample = _define_sample(owner)
    with owner.transaction() as transaction:
        owner.create(sample, number=1)
        original = backend.transaction_info()
        assert alias.transaction_info() == original

        def mutate_before_stage(call, operation, args):
            if operation == "create_typed_instance":
                alias.get_instance(instance_id(sample)).define_property(
                    "added", PropertyType.STRING, False,
                )
                assert alias.transaction_info().logical_revision > original.logical_revision
            return call(operation, *args)

        trace = _trace(backend, monkeypatch, mutate_before_stage)
        second = owner.create(sample, number=2)
        assert ("create_typed_instance", None) in trace
        assert _operations(trace).count("create_instance") == 1
        assert "schema" in _operations(trace)
        assert "describe_instance" in _operations(trace)
        assert owner.get(instance_id(second)) is second
        assert transaction.created[-1] is second
        owner.rollback()


def test_callback_cannot_use_or_change_the_admitted_proof(storage_factory):
    database = storage_factory()
    backend = database.get_handle("root")
    owner = ObjectHandle(backend)
    sample = _define_sample(owner)
    with owner.transaction() as transaction:
        owner.create(sample, number=1)
        assert transaction._typed_create is not None
        _, _, plan, _ = transaction._typed_create
        before = backend.transaction_info()
        with migration_callback():
            with pytest.raises(NotAllowed, match="migration_transaction_control"):
                owner.create(sample, number=2)
            with pytest.raises(NotAllowed, match="migration_transaction_control"):
                backend._core("create_typed_instance", plan.token, before.logical_revision, [])
            with pytest.raises(NotAllowed, match="migration_transaction_control"):
                backend._core(
                    "define_property", instance_id(sample), "added", "string", False, None, None,
                )
        assert backend.transaction_info() == before
        owner.create(sample, number=3)
        assert len(transaction.created) == 2
        owner.rollback()


@pytest.mark.parametrize("commit", [True, False])
@pytest.mark.parametrize("miss", ["missing", "overtaken"])
def test_post_create_proof_miss_finishes_one_uuid(native_catalog, commit, miss):
    folder, database_id, _, _ = native_catalog
    catalog = Catalog(folder)
    with catalog.open(database_id=database_id) as database:
        backend = database.get_handle("root")
        alias = backend._wrap(database._extension.core_get_handle(
            database._capsule, "root", False,
        ))
        owner = ObjectHandle(backend)
        sample = _define_sample(owner)
        before = backend.get_version().layers[0]
        created = []

        def miss_after_stage(call, operation, args):
            result = call(operation, *args)
            if operation == "create_typed_instance":
                identity, revision = result
                assert revision is not None
                created.append(identity)
                if miss == "missing":
                    return identity, None
                alias.get_instance(identity).set_property(
                    "text", PropertyValue("written through alias", PropertyType.STRING),
                )
            return result

        with owner.transaction() as transaction:
            with pytest.MonkeyPatch.context() as patch:
                trace = _trace(backend, patch, miss_after_stage)
                row = owner.create(sample, number=30, text="one record")
            assert _operations(trace).count("create_typed_instance") == 1
            assert _operations(trace).count("describe_instance") == 1
            assert "create_instance" not in _operations(trace)
            assert created == [instance_id(row)]
            assert owner.get(created[0]) is row
            assert transaction.created == [row]
            assert row.text == (
                "one record" if miss == "missing" else "written through alias"
            )
            if not commit:
                owner.rollback()
        after = backend.get_version().layers[0]
        if commit:
            assert backend.created_instances(after) == (created[0],)
        else:
            assert after == before
            with pytest.raises(NotThere, match="rolled_back_instance"):
                _ = row.number
    with catalog.open(database_id=database_id, read_only=True) as database:
        owner = ObjectHandle(database.get_handle("root"))
        rows = tuple(query(owner.get_class("Sample")))
        assert [instance_id(item) for item in rows] == (created if commit else [])


def test_migration_aware_concept_uses_ordinary_create(storage_factory, monkeypatch):
    owner = ObjectHandle(storage_factory().get_handle("root"))
    backend = owner._backend
    configure_runner(owner, PythonMigrationRunner())
    with owner.transaction():
        install(owner)
        sample = owner.define(Sample)
    with owner.transaction():
        existing = owner.create(sample, number=1)
    prepared = prepare_schema_change(owner, {
        "name": "identity_extension", "definition": SampleWithTag,
    })
    report = check_migrations(prepared)
    assert report.eligible and report.token is not None
    with owner.transaction() as transaction:
        stage_schema_change(transaction, prepared, report.token)
        backend.get_instance(instance_id(existing))
    trace = _trace(backend, monkeypatch)
    with owner.transaction():
        added = owner.create(sample, number=2, tag="retained")
        assert added.tag == "retained"
        assert backend.describe_instance(instance_id(added)).migration_aware
    assert "create_typed_instance" not in _operations(trace)
    assert "create_instance" in _operations(trace)


def test_collections_references_and_invalid_fields_keep_ordinary_validation(
    storage_factory, monkeypatch,
):
    owner = ObjectHandle(storage_factory().get_handle("root"))
    with owner.transaction():
        sample = owner.define(Sample)
        other = owner.create("concept", name="Other")
        other.properties["items"] = owner.create(
            "property", name="items", property_type="bigint", required=False, shape="list",
        )
        other.properties["source"] = owner.create(
            "property", name="source", property_type="concept_instance",
            required=False, target_concept=sample,
        )
    with owner.transaction():
        row = owner.create(sample, number=1)
    trace = _trace(owner._backend, monkeypatch)
    with owner.transaction():
        with pytest.raises(NotAcceptable, match="undefined_property"):
            owner.create(sample, absent=2)
        with pytest.raises(NotAcceptable):
            owner.create(sample, number="wrong")
        related = owner.create(other, items=[7, 9], source=row)
        assert list(related.items) == [7, 9] and related.source is row
    assert "create_typed_instance" not in _operations(trace)
    assert _operations(trace).count("create_instance") == 1


def test_provider_without_private_proof_keeps_typed_create():
    owner = ObjectHandle(MemoryStorage().get_handle("main"))
    sample = _define_sample(owner)
    with owner.transaction() as transaction:
        first = owner.create(sample, number=1)
        assert transaction.created == [first]
        assert owner.get(instance_id(first)) is first
    assert first.number == 1


def test_list_subclass_does_not_compare_its_class_during_create(storage_factory, monkeypatch):
    class ItemsMeta(type):
        def __eq__(cls, other):
            raise RuntimeError("compared input class")

    class Items(list, metaclass=ItemsMeta):
        pass

    backend = storage_factory().get_handle("root")
    owner = ObjectHandle(backend)
    with owner.transaction():
        target = owner.create("concept", name="Target")
        target.properties["items"] = owner.create(
            "property", name="items", property_type="bigint", required=False, shape="list",
        )

    trace = _trace(backend, monkeypatch)
    with owner.transaction() as transaction:
        row = owner.create(target, items=Items([7, 9]))
        assert list(row.items) == [7, 9]
        assert transaction.created == [row]
    assert _operations(trace).count("create_instance") == 1
    assert "prepare_typed_create" not in _operations(trace)
    assert "create_typed_instance" not in _operations(trace)
    assert backend.created_instances(backend.get_version().layers[0]) == (instance_id(row),)
