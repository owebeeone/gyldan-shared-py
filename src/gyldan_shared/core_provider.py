"""Core Py facades over the file-backed C++ Engine.

Only boundary conversion and owning Python facades live here. The native
Engine validates model changes, captures views and evaluates the shared Query
AST; this module never selects or imports a reference storage provider.
"""

from dataclasses import dataclass, field
from types import MappingProxyType
from weakref import ReferenceType, ref

from gyldan_core import (
    ROOT_CONCEPT_ID, ROOT_PROPERTY_CONCEPT_ID,
    AllKeysEnum, ConceptBuilder, ConceptDescriptor, ConceptInstance, Condition,
    Handle, HandleEnum, LayerChange, NotAcceptable, NotAllowed, NotThere,
    PropertyDescriptor, PropertyKey, PropertyReading, PropertyType, PropertyValue,
    QueryCursor, QueryKey, QueryMetadata, QueryView, Version,
)
from gyldan_core.migrations import in_migration_callback, reject_migration_reentry
from gyldan_core.query import _query_order
from gyldan_core.values import _text, _uuid, _validate_tree_layout

from .model import NativeHandle


def _value(value):
    """Encode without conflating integer/real, bigint or the two null kinds."""
    if not isinstance(value, PropertyValue):
        raise NotAcceptable("invalid_value")
    return value.property_type.storage_type.value, value.value


def _order(order):
    return tuple((term.property_name, term.descending, term.missing == "first")
                 for term in _query_order(order))


def _unvalue(value):
    if value is None:
        return None
    kind, payload = value
    kind = PropertyType(kind)
    return PropertyValue(payload, kind)


def _key(key):
    return None if key is None else QueryKey(key).value


def _version(value):
    if isinstance(value, Version):
        return value
    return Version.from_bytes(value)


def _version_input(value):
    if isinstance(value, Version):
        return value.to_bytes()
    if type(value) is int:
        return value
    raise NotAcceptable("invalid_version")


def _change(value):
    return None if value is None else LayerChange(*value)


def _property_key(value):
    if not isinstance(value, PropertyKey):
        raise NotAcceptable("invalid_selection")
    return value.record_id, value.property_name, _key(value.property_instance_id)


def _property(value):
    if isinstance(value, PropertyDescriptor):
        return value
    metadata = []
    for name in ("target_concept", "python_name", "shape", "element_type", "value_type",
                 "validator"):
        item = value.get(name)
        if item is not None:
            if isinstance(item, (tuple, list)):
                item = _unvalue(item)
            else:
                kind = PropertyType.CONCEPT_INSTANCE if name == "target_concept" else PropertyType.STRING
                item = PropertyValue(item, kind)
            metadata.append((name, item))
    return PropertyDescriptor(
        value["identity"], value["name"], PropertyType(value.get("type", value.get("property_type"))),
        value["required"], _unvalue(value.get("default")), tuple(metadata),
    )


def _descriptors(values, schema_version):
    version = _version(schema_version)
    return MappingProxyType({
        item["identity"]: ConceptDescriptor(
            item["identity"], item["name"], tuple(item.get("parents", ())),
            tuple(_property(prop) for prop in item["properties"]), version,
            item.get("python_name"),
        )
        for item in values
    })


_CONCEPT_KEYS = {"identity", "name", "parents", "properties", "python_name"}
_OPTIONAL_PROPERTY_KEYS = (
    "default", "target_concept", "python_name", "shape", "element_type", "value_type", "validator",
)
_PROPERTY_KEYS = {"identity", "name", "type", "required", *_OPTIONAL_PROPERTY_KEYS}
_SCALAR_TYPES = {"bigint", "boolean", "bytes", "number", "string"}


def _reusable_schema(descriptors, version):
    """Admission for private core_descriptors/core_version output, including future wire fields."""
    if len(descriptors) != 1 or type(version) is not bytes or not version:
        return False
    concept = descriptors[0]
    if (concept.keys() != _CONCEPT_KEYS or concept["parents"] or concept["python_name"] is not None
            or len(concept["name"]) > 256 or len(concept["properties"]) > 8):
        return False
    for prop in concept["properties"]:
        if (prop.keys() != _PROPERTY_KEYS or prop["type"] not in _SCALAR_TYPES
                or len(prop["name"]) > 256 or type(prop["required"]) is not bool
                or any(prop[key] is not None for key in _OPTIONAL_PROPERTY_KEYS)):
            return False
    return True


def _query_view(value):
    return QueryView(
        _version(value["version"]),
        value.get("transaction_uuid", value.get("pending_revision")),
        value.get("revision", 0),
    )


def _metadata(value, graph=None):
    schema_version = value.get("schema_version", value["version"])
    if graph is None:
        graph = _descriptors(value["descriptors"], schema_version)
    return QueryMetadata(
        value["instance_id"], value["concept_id"], _query_view(value),
        _version(schema_version), graph, value["class_available"], value["migration_aware"],
    )


def _condition(condition):
    if not isinstance(condition, Condition):
        raise NotAcceptable("invalid_condition")
    if condition.kind.value != "leaf":
        return condition.kind.value, [_condition(part) for part in condition.children]
    predicate = condition.test
    kind = predicate.kind.value
    if kind == "exists":
        test = (kind,)
    elif kind in ("equals", "substring"):
        test = kind, _value(predicate.values[0])
    elif kind == "one_of":
        test = kind, [_value(value) for value in predicate.values]
    else:
        def bound(item):
            return None if item is None else (_value(item.value), item.inclusive)
        test = kind, bound(predicate.lower), bound(predicate.upper)
    return "leaf", condition.property, condition.look.kind.value, _key(condition.look.key), test


def _graph_records(rows):
    return {
        identity: (
            concept, detail, {name: _unvalue(value) for name, value in values}, changes, rules,
        )
        for identity, concept, detail, values, changes, rules in rows
    }


def _graph_dependencies(found):
    reads, whole, inward, scans = found
    return (
        frozenset(tuple(slot) for slot in reads), frozenset(whole),
        frozenset(tuple(pair) for pair in inward), frozenset(scans),
    )


def _legacy_value(value):
    if isinstance(value, PropertyValue):
        return value
    if value is None:
        return PropertyValue(None, PropertyType.NULL)
    if type(value) is bool:
        return PropertyValue(value, PropertyType.BOOLEAN)
    if type(value) is str:
        return PropertyValue(value, PropertyType.STRING)
    if type(value) is bytes:
        return PropertyValue(value, PropertyType.BYTES)
    if type(value) in (int, float):
        return PropertyValue(value, PropertyType.NUMBER)
    if isinstance(value, dict) and len(value) == 1:
        if "$ref" in value:
            return PropertyValue(value["$ref"], PropertyType.CONCEPT_INSTANCE)
        if "$bigint" in value:
            return PropertyValue(int(value["$bigint"]), PropertyType.BIGINT)
    raise NotAcceptable("invalid_value")


def _legacy_output(value):
    value = _unvalue(value)
    if value.property_type is PropertyType.CONCEPT_INSTANCE:
        return {"$ref": value.value}
    if value.property_type is PropertyType.BIGINT:
        return {"$bigint": str(value.value)}
    return value.value


@dataclass(frozen=True)
class _NativePropertyReading(PropertyReading):
    _cache_token: tuple | None = field(default=None, repr=False, compare=False)
    _fixed_read_receipt: tuple[ReferenceType, ReferenceType] | None = field(
        default=None, init=False, repr=False, compare=False,
    )


@dataclass(frozen=True, slots=True)
class _FixedReadScope:
    _owner: "CoreHandle"
    _token: tuple

    def check_open(self):
        # The Python process check precedes the native connection mutex check.
        # Fixed handles cannot be closed independently, and the connection
        # marks storage closed before releasing any of its handle payloads.
        self._owner._database._check()

    def cached_reading(self, cached, instance_id, property_name):
        if type(cached) is not _NativePropertyReading:
            return None
        receipt = cached._fixed_read_receipt
        if (
            receipt is None or receipt[0]() is not self._owner or receipt[1]() is not cached
            or cached.database_identity is not self._owner._database._identity
            or cached.instance_id != instance_id or cached.property_name != property_name
            or cached.key.value is not None or cached.entries is not None
            or cached.entry_order != "canonical" or cached._cache_token != self._token
        ):
            return None
        self.check_open()
        return cached


@dataclass(frozen=True, slots=True)
class _TypedCreatePlan:
    owner: "CoreHandle"
    token: object
    concept_id: str
    attempt: str
    version: Version
    descriptors: MappingProxyType

    def stage(self, revision, encoded):
        created = self.owner._core(
            "create_typed_instance", self.token, revision,
            [(name, key, _value(value)) for name, key, value in encoded],
        )
        if created is None:
            return None
        identity, written_revision = created
        metadata = (
            None if written_revision is None else QueryMetadata(
                identity, self.concept_id, QueryView(self.version, self.attempt, written_revision),
                self.version, self.descriptors, True,
            )
        )
        return identity, metadata


class CoreHandle(NativeHandle, Handle):
    """An owning Core Py handle with the existing scripting conveniences."""

    _schema_entry = None
    _fixed_scalars = None

    def _owns_immutable_schema(self, graph):
        """Certify the exact converted graph for the typed facade's class cache."""
        entry = self._schema_entry
        return entry is not None and graph is entry[2]

    def _captured_schema(self, row):
        descriptors, version = row["descriptors"], row["schema_version"]
        if (row["class_available"] and not row["staged_schema"] and not row["migration_aware"]
                and row["transaction_uuid"] is None and row["pending_revision"] is None
                and _reusable_schema(descriptors, version)):
            entry = self._schema_entry
            if entry is not None and version == entry[0] and descriptors == entry[1]:
                return entry[2]
            selected = _version(version)
            graph = _descriptors(descriptors, selected)
            if len(selected.layers) > 8:
                return graph
            # The native call gave us fresh private comparison inputs. Only the
            # converted read-only graph escapes. Publish a complete entry at once.
            self._schema_entry = version, descriptors, graph
            return graph
        return _descriptors(descriptors, version)

    def _core(self, operation, *arguments):
        self._database._check()
        return self._database._extension.core_call(
            self._database._capsule, self._capsule, operation, arguments, in_migration_callback(),
        )

    def _begin_fixed_read_scope(self):
        try:
            token = self._core("begin_fixed_read_scope")
        except NotAllowed as error:
            if error.reason in ("storage_closed", "forked", "closed_handle"):
                return None
            raise
        return None if token is None else _FixedReadScope(self, token)

    def _wrap(self, capsule):
        return CoreHandle(self._database, capsule)

    def _call(self, operation, *arguments):
        # NativeHandle's CLI helpers use their original untyped scalar wire.
        if operation == "version":
            return self._core("get_version")
        if operation in ("begin", "commit", "rollback", "at"):
            return self._core(operation, *arguments)
        if operation == "acknowledge_staging_failure":
            return super()._call(operation, *arguments)
        if operation == "previous":
            result = self._core("previous_transaction", *arguments)
            return None if result is None else result[1]
        if operation == "find_concept":
            result = self._core(operation, *arguments)
            if result is None:
                raise NotThere("concept")
            return result
        if operation == "create":
            concept, name, initial = arguments
            return self._core("create_instance", concept, name, [
                (prop, _key(key), _value(_legacy_value(value)))
                for prop, key, value in initial
            ])
        if operation == "set":
            identity, prop, key, value = arguments
            return self._core("set", identity, prop, _key(key), _value(_legacy_value(value)))
        if operation == "remove":
            identity, prop, key = arguments
            return self._core("remove", identity, prop, _key(key))
        if operation == "instances":
            return [item.get_instance_id() for item in self.instances_of(*arguments)]
        if operation == "read":
            concept, fields = self._core("read_record", *arguments)
            return concept, [(name, key, _legacy_output(value)) for name, key, value in fields]
        raise NotAcceptable("unknown_model_operation")

    def database_identity(self):
        return self._database.database_identity()

    def in_transaction(self):
        return self._core("in_transaction")

    def is_fixed(self):
        return self._core("is_fixed")

    def is_closed(self):
        if self._database.is_closed():
            return True
        return self._core("is_closed")

    def get_id(self):
        return self._core("get_id")

    def get_version(self):
        return _version(self._core("get_version"))

    def transaction_info(self):
        from ._migration import transaction_info

        return transaction_info(self._core("transaction_info"))

    def install_migrations(self):
        reject_migration_reentry()
        self._core("install_migrations")

    def ensure_migrated(self, instance_id):
        reject_migration_reentry()
        return self._core("ensure_migrated", _uuid(instance_id))

    def run_migrations(self, concept_id):
        reject_migration_reentry()
        return self._core("run_migrations", _uuid(concept_id))

    def set_migration_runner(self, runner):
        reject_migration_reentry()
        from ._migration import NativeMigrationRunner

        bridge = None if runner is None else NativeMigrationRunner(self._database._extension, runner)
        self._core("set_migration_runner", bridge)

    def prepare_schema_change(self, proposal):
        from ._migration import prepared_migration, proposal_input

        return prepared_migration(self._core("prepare_schema_change", proposal_input(proposal)))

    def check_migrations(self, prepared, report):
        from ._migration import NativePreparedMigration, migration_assessment, report_sink

        if not isinstance(prepared, NativePreparedMigration):
            raise NotAllowed("migration_token_stale")
        sink = None if report is None else report_sink(report)
        return migration_assessment(self._core("check_migrations", prepared._capsule, sink))

    def stage_schema_change(self, expected_attempt, prepared, assessment):
        reject_migration_reentry()
        from ._migration import NativeMigrationAssessment, NativePreparedMigration

        if not isinstance(prepared, NativePreparedMigration) or not isinstance(
            assessment, NativeMigrationAssessment,
        ):
            raise NotAllowed("migration_token_stale")
        self._core(
            "stage_schema_change", _uuid(expected_attempt), prepared._capsule, assessment._capsule,
        )

    def close(self):
        reject_migration_reentry()
        self._core("close_handle")

    def start_transaction(self):
        reject_migration_reentry()
        self._core("begin")
        return self

    def commit(self):
        reject_migration_reentry()
        self.last_commit = self._core("commit")
        return self.last_commit

    def rollback(self):
        reject_migration_reentry()
        self._core("rollback")

    def at(self, version):
        if type(version) is int and not 0 <= version < (1 << 64):
            raise NotThere("change")
        requested = _version_input(version)
        if isinstance(version, Version) and any(layer.change_number >= (1 << 64) for layer in version.layers):
            raise NotThere("version")
        try:
            return self._wrap(self._core("at", requested))
        except (NotThere, NotAcceptable) as error:
            if isinstance(version, Version) and error.reason in ("unknown_change", "invalid_version"):
                raise NotThere("version") from error
            raise

    def snapshot(self, *, committed=False):
        if type(committed) is not bool:
            raise NotAcceptable("invalid_read_options")
        return self._wrap(self._core("snapshot", committed))

    def concept_is_a(self, concept_id, ancestor_id):
        return self._core("concept_is_a", _uuid(concept_id), _uuid(ancestor_id))

    def get_instance(self, instance_id):
        instance_id = _uuid(instance_id)
        self._core("get_instance", instance_id)
        return NativeInstance(self, instance_id)

    def get_concept(self, concept_name):
        _text(concept_name)
        identity = self._core("find_concept", concept_name)
        if identity is None:
            raise NotThere("concept")
        return NativeInstance(self, identity)

    def get_concept_instance(self, concept_name, instance_id, *, include_derived=False):
        if type(include_derived) is not bool:
            raise NotAcceptable("invalid_lookup_options")
        concept = self.get_concept(concept_name).get_instance_id()
        actual = self._core("concept_of", _uuid(instance_id))
        if actual != concept and not (include_derived and self.concept_is_a(actual, concept)):
            raise NotThere("concept_instance")
        self._core("get_instance", instance_id)
        return NativeInstance(self, instance_id)

    def instances_of(self, concept_id):
        return NativeQueryCursor(self, self._core("instances_of", _uuid(concept_id)))

    def find(self, concept_id, condition, *, order=()):
        return NativeQueryCursor(
            self, self._core("find", _uuid(concept_id), _condition(condition), _order(order))
        )

    def read_committed_page(self, concept_id, condition, *, order, fields, after=None,
                            limit=50, descending_identity=False):
        """Read a scalar page from an already-authorized fixed committed snapshot.

        Returns rows as (record UUID, field values) pairs and next_after as
        the last UUID when more rows remain. Catalogs with migration vocabulary
        raise NotAllowed("committed_read_requires_serialization").
        """
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("committed read limit must be between 1 and 50")
        if type(descending_identity) is not bool:
            raise ValueError("descending_identity must be a bool")
        return self._core(
            "read_committed_page", _uuid(concept_id), _condition(condition), _order(order),
            tuple(_text(name, nonempty=True) for name in fields),
            None if after is None else _uuid(after), limit, descending_identity,
        )

    def _evaluate_graph(self, selection, params):
        """Evaluate a gyldan_core.graph selection natively in one captured view.

        The provider hook used by gyldan_core.graph. Returns the view's version,
        identity -> (concept, detail level, {name: value}), the read set as
        (reads, whole, inward, scans), and an opaque native state for
        `_advance_graph`.
        """
        from ._graph import encode_parameters, encode_selection

        version, rows, found, state = self._core(
            "graph_track", encode_selection(selection, _condition), encode_parameters(params)
        )
        return _version(version), _graph_records(rows), _graph_dependencies(found), state

    def _advance_graph(self, selection, params, state):
        """Advance a natively tracked selection to this handle's view.

        Returns (affected, version, added, removed, updated, read set or None
        when unaffected, new state, work counts). Only the operator nodes and
        projections whose read sets the intervening changes meet are evaluated.
        """
        from ._graph import encode_parameters, encode_selection

        affected, version, added, removed, updated, found, state, work = self._core(
            "graph_advance", encode_selection(selection, _condition), encode_parameters(params),
            state,
        )
        return (
            affected, _version(version), _graph_records(added), frozenset(removed),
            _graph_records(updated), None if found is None else _graph_dependencies(found),
            state, work,
        )

    def describe_instance(self, instance_id):
        row = self._core("describe_instance", _uuid(instance_id))
        return _metadata(row, self._captured_schema(row))

    def schema(self, concept_id):
        # Native schema captures its version together with its descriptor graph.
        result = self._core("schema", _uuid(concept_id))
        if isinstance(result, dict):
            return _descriptors(result["descriptors"], result["version"])
        return _descriptors(result, self.get_version())

    def _prepare_typed_create(self, concept_id, attempt):
        captured = self._core("prepare_typed_create", concept_id, attempt)
        if captured is None:
            return None
        token, version, descriptors = captured
        if not _reusable_schema(descriptors, version):
            return None
        version = _version(version)
        return _TypedCreatePlan(
            self, token, concept_id, attempt, version, _descriptors(descriptors, version),
        )

    def reading(self, instance_id, property_name, key=None, *, cached=None,
                entries=False, entry_order="canonical", committed=False):
        selector = QueryKey(key)
        if (
            type(entries) is not bool or type(committed) is not bool
            or entry_order not in ("canonical", "insertion")
            or (entry_order == "insertion" and (not entries or selector.value is not None))
        ):
            raise NotAcceptable("invalid_read_options")
        _uuid(instance_id)
        _text(property_name)
        scope = self.database_identity()
        cache_token = None
        if isinstance(cached, _NativePropertyReading) and (
            cached.database_identity is scope and cached.instance_id == instance_id
            and cached.property_name == property_name and cached.key == selector
            and (cached.entries is not None) == entries
            and cached.entry_order == entry_order
        ):
            cache_token = cached._cache_token
        result = self._core("reading", instance_id, property_name, selector.value,
                            cache_token, entries, committed, entry_order == "insertion")
        if result is None and cache_token is not None:
            return cached
        reference = result.get("reference")
        pairs = result.get("entries")
        references = result.get("references") or ()
        owner = result["metadata"]
        related = ([reference] if reference is not None else []) + [row for _, row in references]
        graph = None
        if not related:
            graph = self._captured_schema(owner)
        elif not any(row["staged_schema"] for row in [owner, *related]):
            graph_items = {
                item["identity"]: item for row in [owner, *related] for item in row["descriptors"]
            }
            graph = _descriptors(graph_items.values(), owner["schema_version"])
        metadata = _metadata(owner, graph)
        reading = _NativePropertyReading(
            scope, instance_id, property_name, selector, _unvalue(result["value"]),
            _property(result["definition"]), metadata.query_view, metadata,
            None if reference is None else _metadata(reference, graph),
            None if pairs is None else tuple((QueryKey(k), _unvalue(v)) for k, v in pairs),
            MappingProxyType({QueryKey(k): _metadata(v, graph) for k, v in references}),
            entry_order,
            result["token"],
        )
        if result.get("fixed_read") is True:
            # Certify the produced object, even if its fields are copied.
            object.__setattr__(reading, "_fixed_read_receipt", (ref(self), ref(reading)))
        return reading

    def get_store_property(self, property_name):
        return self.get_keyed_property(property_name, None)

    def get_keyed_property(self, property_name, property_instance_id):
        _text(property_name)
        result = _unvalue(self._core("try_get_store", property_name, _key(property_instance_id)))
        if result is None:
            raise NotThere("store_property")
        return result

    def set_store_property(self, property_name, value):
        self.set_keyed_store_property(property_name, None, value)

    def set_keyed_store_property(self, property_name, key, value):
        reject_migration_reentry()
        _text(property_name)
        self._core("set_store", property_name, _key(key), _value(value))

    def get_parent_ids(self):
        return tuple(self._core("get_parent_ids"))

    def child_by_id(self, identity: str):
        """Open one direct child with the same session and visibility as iterator()."""
        return self._wrap(self._core("child_by_id", _uuid(identity)))

    def iterator(self):
        result, seen = [], set()
        def visit(handle):
            identity = handle.get_version().layers[0].handle_uuid
            if identity in seen:
                return
            seen.add(identity)
            result.append(handle)
            for capsule in handle._core("children"):
                visit(self._wrap(capsule))
        visit(self)
        return iter(result)

    def create_handle(self, mode=None, *, links=None, parents=(), bplus_node_size=14, radix_node_size=32):
        reject_migration_reentry()
        _validate_tree_layout(bplus_node_size, radix_node_size)
        if links is None:
            if not isinstance(mode, HandleEnum):
                raise NotAcceptable("invalid_mode")
            if not isinstance(parents, (tuple, list)):
                raise NotAcceptable("invalid_parents")
            links = [(parent, mode) for parent in (self, *parents)]
        elif mode is not None or parents:
            raise NotAcceptable("invalid_parents")
        if not isinstance(links, (tuple, list)) or not links:
            raise NotAcceptable("invalid_parents")
        requested = []
        ids = set()
        for link in links:
            if not isinstance(link, (tuple, list)) or len(link) != 2:
                raise NotAcceptable("invalid_parents")
            parent, link_mode = link
            if not isinstance(parent, CoreHandle):
                raise NotAcceptable("invalid_parents")
            if not isinstance(link_mode, HandleEnum):
                raise NotAcceptable("invalid_mode")
            capsule = self._parent(parent)
            identity = parent.get_id()
            if not requested and identity != self.get_id():
                raise NotAcceptable("invalid_parent_owner")
            if identity in ids:
                raise NotAcceptable("duplicate_parent")
            if parent.is_fixed():
                raise NotAllowed("fixed")
            ids.add(identity)
            requested.append((capsule, link_mode.value))
        return self._wrap(self._core("create_handle", requested, bplus_node_size, radix_node_size))

    def audit_structure(self, scope=()):
        """Check structural bindings across the selected committed receivers."""
        if not isinstance(scope, (tuple, list)):
            raise NotAcceptable("invalid_audit_scope")
        return self._core("audit_structure", tuple(_uuid(handle) for handle in scope))

    def branches(self):
        return self.get_version().branches()

    def ancestor(self, id=None, *, path=None):
        if (id is None) == (path is None):
            raise NotAcceptable("invalid_branch_selector")
        if path is not None:
            if not isinstance(path, (tuple, list)):
                raise NotAcceptable("invalid_branch_selector")
            return self._wrap(self._core("ancestor", tuple(_uuid(value) for value in path)))
        source = self if self.is_fixed() else self.snapshot()
        selected = _uuid(id)
        try:
            return self._wrap(source._core("ancestor", selected))
        except NotThere as error:
            if error.reason == "ambiguous_branch":
                source.get_version().ancestor(selected)  # Supplies the candidate paths and changes.
            raise

    def _parent(self, parent):
        if parent is None:
            return None
        if not isinstance(parent, CoreHandle) or parent.database_identity() is not self.database_identity():
            raise NotAcceptable("foreign_parent")
        return parent._capsule

    def merge(self, *, parent=None):
        return self.merge_to_parent(AllKeysEnum.ALL, parent=parent)

    def merge_to_parent(self, keys, *, parent=None):
        reject_migration_reentry()
        if keys is AllKeysEnum.ALL:
            selection = None
        elif isinstance(keys, (set, frozenset)):
            selection = [_property_key(key) for key in keys]
        else:
            raise NotAcceptable("invalid_selection")
        destination = self._parent(parent)
        parents = self.get_parent_ids()
        if parent is None and len(parents) > 1:
            raise NotAcceptable("merge_parent_required")
        if parent is not None and parent.get_id() not in parents:
            raise NotAcceptable("not_direct_parent")
        return self._core("merge_to_parent", selection, destination)

    def history(self, instance_id, *, layer_uuid=None, path=None):
        return tuple(_change(row[0]) for row in self._history(instance_id, layer_uuid, path))

    def _layer_call(self, operation, *arguments, layer_uuid=None, path=None):
        if layer_uuid is None and path is None:
            return self._core(operation, *arguments, None)
        source = self.ancestor(layer_uuid, path=path)
        return source._core(operation, *arguments, None)

    def _history(self, instance_id, layer_uuid=None, path=None):
        return self._layer_call("history", _uuid(instance_id), layer_uuid=layer_uuid, path=path)

    def last_change_number(self, instance_id, *, layer_uuid=None, path=None):
        rows = self.history(instance_id, layer_uuid=layer_uuid, path=path)
        if rows:
            return rows[-1]
        if instance_id in (ROOT_CONCEPT_ID, ROOT_PROPERTY_CONCEPT_ID):
            source = self if layer_uuid is None and path is None else self.ancestor(layer_uuid, path=path)
            return LayerChange(source.get_id(), 0)
        raise NotThere("change")

    def previous(self, instance_id, *, layer_uuid=None, path=None):
        rows = self._history(instance_id, layer_uuid, path)
        if len(rows) < 2:
            return None
        return self._history_instance(instance_id, rows[-2])

    def _history_instance(self, instance_id, row):
        source, capsule, concept_id, handle = row
        return NativeInstance(self._wrap(handle), instance_id, concept_id=concept_id, history=capsule)

    def record_at(self, instance_id, version):
        return self.at(version).get_instance(instance_id)

    def changed_properties(self, change):
        if not isinstance(change, LayerChange):
            raise NotAcceptable("invalid_change")
        rows = self._core("changed_properties", (change.handle_uuid, change.change_number))
        return tuple(PropertyKey(*row) for row in rows)

    def created_instances(self, change):
        if not isinstance(change, LayerChange):
            raise NotAcceptable("invalid_change")
        rows = self._core("created_instances", (change.handle_uuid, change.change_number))
        return tuple(sorted(rows))

    def last_property_change(self, property, *, layer_uuid=None, path=None):
        row = self._layer_call("last_property_change", _property_key(property), layer_uuid=layer_uuid, path=path)
        return _change(row)

    def iterator_for(self, properties, *, layer_uuid=None, path=None):
        if not isinstance(properties, (set, frozenset)):
            raise NotAcceptable("invalid_selection")
        return iter(tuple(self._wrap(capsule) for capsule in self._layer_call(
            "iterator_for", [_property_key(prop) for prop in properties],
            layer_uuid=layer_uuid, path=path,
        )))


class NativeInstance(ConceptInstance):
    def __init__(self, handle, identity, *, concept_id=None, history=None):
        self._handle, self._identity = handle, identity
        self._concept_id, self._history = concept_id, history
        self._fixed_scalar = None

    def get_handle(self):
        self._handle._database._check()
        return self._handle

    def get_instance_id(self):
        self._handle._database._check()
        return self._identity

    def get_concept_id(self):
        self._handle._database._check()
        return self._concept_id if self._concept_id is not None else self._handle._core("concept_of", self._identity)

    def get_concept_name(self):
        identity = self.get_concept_id()
        if identity == ROOT_CONCEPT_ID:
            return self.get_property("name").value
        return self._handle._core("concept_name", identity)

    def _definitions(self, own):
        return {item["name"]: NativeInstance(self._handle, item["identity"])
                for item in self._handle._core("definitions", self._identity, own)}

    def get_property_definitions(self):
        return self._definitions(False)

    def get_own_property_definitions(self):
        return self._definitions(True)

    def get_property_definition(self, property_name):
        _text(property_name)
        definitions = self.get_property_definitions()
        if property_name not in definitions:
            raise NotAcceptable("undefined_property")
        return definitions[property_name]

    def define_property(self, name, property_type, required, default=None, *, validator=None):
        from gyldan_core._property_validator import property_validator_json

        self._writable()
        _text(name, nonempty=True)
        if not isinstance(property_type, PropertyType) or type(required) is not bool:
            raise NotAcceptable("invalid_definition")
        if default is not None and (
            not isinstance(default, PropertyValue) or default.property_type.storage_type is not property_type.storage_type
        ):
            raise NotAcceptable("invalid_definition")
        validator_json = property_validator_json(validator, property_type, default)
        return self._handle._core("define_property", self._identity, name, property_type.value,
                                 required, None if default is None else _value(default),
                                 validator_json)

    def use_property(self, property_id):
        self._writable()
        self._handle._core("use_property", self._identity, _uuid(property_id))

    def create_instance(self):
        self._writable()
        return NativeBuilder(self._handle, self._identity, "").build()

    def get_concept_builder(self, concept_name):
        self._writable()
        self._handle._database._check()
        return NativeBuilder(self._handle, self._identity, concept_name)

    def _raw(self, name, key=None):
        _text(name)
        key = _key(key)
        if self._history is not None:
            return _unvalue(self._handle._core("history_get", self._history, name, key))
        return _unvalue(self._handle._core("try_get", self._identity, name, key))

    def get_property_or(self, property_name, default=None):
        # Only a committed, callback-free fixed view can reuse a scalar.
        # Reading the version still enters the engine's handle admission
        # path, so a deletion or lost Main takes effect on the next access.
        cached = self._fixed_scalar
        if (cached is not None and type(property_name) is str
                and cached[0] == property_name and not in_migration_callback()):
            database = self._handle._database
            database._check()
            database._extension.core_call(
                database._capsule, self._handle._capsule, "get_version", (), False,
            )
            return cached[1]
        value = self._raw(property_name)
        if self._history is None and value is not None and not in_migration_callback():
            handle = self._handle
            if handle._fixed_scalars is None:
                handle._fixed_scalars = handle._begin_fixed_read_scope() is not None
            if handle._fixed_scalars:
                self._fixed_scalar = property_name, value
        return default if value is None else value

    def get_property(self, property_name):
        return self.get_keyed_property(property_name, None)

    def get_keyed_property(self, property_name, property_instance_id):
        _text(property_name)
        key = _key(property_instance_id)
        if key is None:
            reading = (
                self._handle._core("instance_reading", self._identity, property_name)
                if self._history is None else
                self._handle._core("history_reading", self._history, property_name)
            )
            value = _unvalue(reading["value"])
            if value is not None:
                return value
            if reading["definition"] is None:
                raise NotAcceptable("undefined_property")
            if reading["required"]:
                raise NotAcceptable("required_property")
            default = _unvalue(reading["default"])
            if default is None:
                raise NotThere("property")
            return default
        value = self._raw(property_name, key)
        if value is None:
            raise NotThere("property")
        return value

    def get_property_keys(self, property_name):
        _text(property_name)
        if self._history is not None:
            rows = self._handle._core("history_keys", self._history, property_name)
        else:
            rows = self._handle._core("keys", self._identity, property_name)
        return tuple(sorted(QueryKey(key) for key in rows if key is not None))

    def _writable(self):
        reject_migration_reentry()
        self._handle._database._check()
        if self._history is not None:
            raise NotAllowed("fixed")

    def set_property(self, property_name, value):
        self.set_keyed_property(property_name, None, value)

    def set_keyed_property(self, property_name, property_instance_id, value):
        self._writable()
        _text(property_name)
        self._handle._core("set", self._identity, property_name, _key(property_instance_id), _value(value))

    def move_map_entry_to_end(self, property_name, key, value):
        self._writable()
        _text(property_name)
        key = _key(key)
        if key is None:
            raise NotAcceptable("no_entry_key")
        self._handle._core("move_map_entry", self._identity, property_name, key, _value(value))

    def remove_property(self, property_name):
        self._writable()
        _text(property_name)
        self._handle._core("remove", self._identity, property_name, None)

    def remove_keyed_property(self, property_name, key):
        self._writable()
        _text(property_name)
        key = _key(key)
        if key is None:
            raise NotAcceptable("no_entry_key")
        self._handle._core("remove", self._identity, property_name, key)


class NativeBuilder(ConceptBuilder):
    def __init__(self, handle, concept, name):
        self._handle, self._concept, self._name = handle, concept, name
        self._values = {}
        self._built = False

    def _check(self):
        self._handle._database._check()
        if self._built:
            raise NotAllowed("builder_consumed")

    def get_concept_name(self):
        self._check()
        return self._name

    def set_property(self, property_name, value):
        self.set_keyed_property(property_name, None, value)

    def set_keyed_property(self, property_name, property_instance_id, value):
        reject_migration_reentry()
        self._check()
        _text(property_name)
        key = QueryKey(property_instance_id)
        self._values[property_name, key] = _value(value)

    def build(self):
        reject_migration_reentry()
        self._check()
        _text(self._name)
        result = self._handle._core("create_instance", self._concept, self._name, [
            (name, key.value, value) for (name, key), value in self._values.items()
        ])
        self._built = True
        return result


class NativeQueryCursor(QueryCursor):
    def __init__(self, handle, capsule):
        self._handle, self._capsule = handle, capsule
        self._metadata = {}
        self._rows = []
        self._finished = False

    def __iter__(self):
        self._handle._database._check()
        return self._iterate_rows()

    def _iter_fixed(self, proof):
        if type(proof) is not _FixedReadScope or proof._owner is not self._handle:
            return iter(self)
        proof.check_open()
        return self._iterate_rows(share_metadata=True)

    def _iterate_rows(self, *, share_metadata=False):
        index = 0
        common = None
        while index < len(self._rows) or not self._finished:
            if index == len(self._rows):
                cursor = (self._capsule, common is not None) if share_metadata else (self._capsule,)
                row = self._handle._core("cursor_next", *cursor)
                if row is None:
                    self._finished = True
                    return
                if isinstance(row, tuple):
                    identity, concept, available, migration_aware = row
                    metadata = QueryMetadata(
                        identity, concept, common.query_view, common.class_schema_view,
                        common.descriptors, available, migration_aware,
                    )
                else:
                    metadata = _metadata(row, self._handle._captured_schema(row))
                    if row.get("shared_capture"):
                        common = metadata
                instance = NativeInstance(
                    self._handle, metadata.instance_id, concept_id=metadata.concept_id,
                )
                self._metadata[id(instance)] = (instance, metadata)
                self._rows.append(instance)
            instance = self._rows[index]
            index += 1
            yield instance

    def metadata(self, instance):
        self._handle._database._check()
        item = self._metadata.get(id(instance))
        if item is None or item[0] is not instance:
            raise NotAcceptable("foreign_query_instance")
        return item[1]


__all__ = ["CoreHandle", "NativeInstance", "NativeBuilder", "NativeQueryCursor"]
