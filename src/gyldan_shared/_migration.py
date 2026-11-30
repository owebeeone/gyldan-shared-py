"""Adapt the native migration wire and invocation-scoped record readers."""

from dataclasses import dataclass, field

from gyldan_core import (
    ConceptDescriptor, MigrationFailed, NotAcceptable, NotAllowed, PropertyDescriptor,
    PropertyType, QueryKey,
)
from gyldan_core.migrations import (
    MigrationAssessment, MigrationInvocation, MigrationMode, MigrationOutcome,
    MigrationProposal, MigrationReportRow, MigrationSchemaSnapshot, PreparedMigration,
    PythonMigrationScript, TransactionInfo, TransactionOrigin, ValidatorRetention, migration_callback,
)

from .core_provider import _descriptors, _key, _query_view, _unvalue, _value, _version


@dataclass(frozen=True)
class NativePreparedMigration(PreparedMigration):
    _capsule: object = field(repr=False, compare=False)


@dataclass(frozen=True)
class NativeMigrationAssessment(MigrationAssessment):
    _capsule: object = field(repr=False, compare=False)


_PROPERTY_METADATA = ("target_concept", "python_name", "shape", "element_type",
                      "value_type", "validator")


def _property_input(property_descriptor):
    if (not isinstance(property_descriptor, PropertyDescriptor)
            or not isinstance(property_descriptor.property_type, PropertyType)
            or type(property_descriptor.required) is not bool):
        raise NotAcceptable("invalid_migration")

    metadata = {}
    for name, value in property_descriptor.metadata:
        if name in metadata or name not in _PROPERTY_METADATA:
            raise NotAcceptable("invalid_migration")
        kind, payload = _value(value)
        expected = PropertyType.CONCEPT_INSTANCE if name == "target_concept" else PropertyType.STRING
        if kind != expected.value or payload is None:
            raise NotAcceptable("invalid_migration")
        metadata[name] = payload

    default = property_descriptor.default
    # Core Py PropertyDescriptor has no separate fields for these metadata items.
    return (
        property_descriptor.identity, property_descriptor.name, property_descriptor.property_type.value,
        property_descriptor.required, None if default is None else _value(default),
        *(metadata.get(name) for name in _PROPERTY_METADATA),
    )


def _concept_input(descriptor):
    if not isinstance(descriptor, ConceptDescriptor):
        raise NotAcceptable("invalid_migration")
    return (
        descriptor.identity, descriptor.name, descriptor.parents,
        tuple(_property_input(prop) for prop in descriptor.properties), descriptor.python_name,
    )


def proposal_input(proposal):
    if not isinstance(proposal, MigrationProposal):
        raise NotAcceptable("invalid_migration")
    script = proposal.script
    if script is not None:
        if not isinstance(script, PythonMigrationScript):
            raise NotAcceptable("invalid_migration")
        script = script.source, script.class_name, script.runtime_manifest, script.source_digest
    return (
        proposal.subject_concept, proposal.name,
        tuple(_concept_input(descriptor) for descriptor in proposal.target_graph), script,
        proposal.depends_on, proposal.input_definitions, proposal.output_definitions,
        ValidatorRetention(proposal.validator_policy).value,
    )


def _proposal(wire, anchor):
    return MigrationProposal(
        wire["subject_concept"], wire["name"],
        tuple(_descriptors(wire["target_graph"], anchor).values()), _script(wire["script"]),
        tuple(wire["depends_on"]), tuple(wire["input_definitions"]),
        tuple(wire["output_definitions"]), ValidatorRetention(wire["validator_policy"]),
    )


def _script(wire):
    return None if wire is None else PythonMigrationScript(**wire)


def _snapshot(wire):
    anchor = _version(wire["anchor"])
    return MigrationSchemaSnapshot(
        wire["id"], wire["subject_concept"], anchor,
        tuple(_descriptors(wire["graph"], anchor).values()), wire["digest"],
    )


def _versions(entries):
    return tuple((handle, _version(version)) for handle, version in entries)


def prepared_migration(wire):
    return NativePreparedMigration(
        _proposal(wire["proposal"], wire["target_anchor"]),
        wire["proposal_digest"], wire["topology_digest"], _versions(wire["versions"]),
        wire["capsule"],
    )


def migration_assessment(wire):
    return NativeMigrationAssessment(
        wire["proposal_digest"], wire["topology_digest"], wire["runtime_digest"],
        wire["read_set_digest"], _versions(wire["versions"]), wire["complete"], wire["eligible"],
        tuple((MigrationOutcome(outcome), count) for outcome, count in wire["counts"]),
        wire["blocking_count"], wire["capsule"],
    )


def transaction_info(wire):
    if wire is None:
        return None
    return TransactionInfo(
        wire["attempt"], TransactionOrigin(wire["origin"]), _version(wire["base"]),
        wire["logical_revision"], wire["rollback_only"],
    )


def report_sink(report):
    if not callable(report):
        raise NotAcceptable("invalid_migration")

    def deliver(wire):
        with migration_callback():
            # Native wire uses an outer tuple to distinguish a scalar slot from
            # a row that has no applicable property key.
            key = wire["key"]
            wire["key"] = None if key is None else QueryKey(key[0])
            wire["version"] = _version(wire["version"])
            wire["outcome"] = MigrationOutcome(wire["outcome"])
            return bool(report(MigrationReportRow(**wire)))

    return deliver


class _MigrationRecord:
    __slots__ = ("_extension", "_capsule")

    def __init__(self, extension, capsule):
        self._extension = extension
        self._capsule = capsule

    def _call(self, operation, *arguments):
        return self._extension.migration_record_call(self._capsule, operation, arguments)

    @property
    def uuid(self):
        return self._call("uuid")

    @property
    def concept_uuid(self):
        return self._call("concept_uuid")

    @property
    def schema(self):
        return _snapshot(self._call("schema"))

    def get(self, property, key=None):
        return _unvalue(self._call("get", property, _key(key)))

    def keys(self, property):
        return tuple(QueryKey(key) for key in self._call("keys", property))

    def ordered_map_keys(self, property):
        return tuple(QueryKey(key) for key in self._call("ordered_map_keys", property))

    def reference(self, target_uuid):
        return _MigrationRecord(self._extension, self._call("reference", target_uuid))


class _MigrationTarget(_MigrationRecord):
    __slots__ = ()

    def set(self, property, value, key=None):
        self._call("set", property, _key(key), _value(value))

    def remove(self, property, key=None):
        self._call("remove", property, _key(key))

    def set_map_replacement_member(self, property, value, key):
        self._call("set_map_replacement_member", property, _key(key), _value(value))


class NativeMigrationRunner:
    """Own the configured runner without holding a database or endpoint."""

    __slots__ = ("_extension", "_runner")

    def __init__(self, extension, runner):
        self._extension = extension
        self._runner = runner

    def runtime_manifest(self):
        with migration_callback():
            return self._runner.runtime_manifest()

    def invoke(self, wire, source, target):
        with migration_callback():
            invocation = MigrationInvocation(
                wire["migration"], wire["database_uuid"], wire["handle"], wire["record"],
                wire["actual_concept"], _query_view(wire["source_capture"]),
                _snapshot(wire["source_schema"]), _snapshot(wire["target_schema"]),
                _script(wire["script"]), MigrationMode(wire["mode"]), wire["transaction"],
            )
            try:
                result = self._runner.invoke(
                    invocation, _MigrationRecord(self._extension, source),
                    _MigrationTarget(self._extension, target),
                )
                if result is not None:
                    raise NotAcceptable("invalid_migration_result")
            except (MigrationFailed, NotAllowed):
                raise
            except Exception as error:
                raise MigrationFailed(
                    invocation.migration, invocation.handle, invocation.record, phase="execute",
                    reason=getattr(error, "reason", "migration_failed"),
                ) from error
