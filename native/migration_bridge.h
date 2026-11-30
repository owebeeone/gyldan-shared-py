// Included by core_provider.h after its typed value and descriptor adapters.

constexpr const char *prepared_migration_tag = "gyldan.shared.migration.prepared.v1";
constexpr const char *migration_assessment_tag = "gyldan.shared.migration.assessment.v1";
constexpr const char *migration_record_tag = "gyldan.shared.migration.record.v1";

c::Uuid migration_uuid(PyObject *object) {
    return c::Uuid::parse(model_text(object));
}

PyObject *migration_uuid(const std::optional<c::Uuid> &uuid) {
    return uuid ? model_text(uuid->text()) : Py_NewRef(Py_None);
}

c::MigrationDigest migration_digest(PyObject *object) {
    c::MigrationDigest digest;
    if (!PyBytes_Check(object) ||
        PyBytes_Size(object) != static_cast<Py_ssize_t>(digest.size())) {
        throw c::ValueError(c::ValueFault::invalid_migration);
    }
    std::memcpy(digest.data(), PyBytes_AsString(object), digest.size());
    return digest;
}

PyObject *migration_digest(const c::MigrationDigest &digest) {
    return PyBytes_FromStringAndSize(reinterpret_cast<const char *>(digest.data()),
                                     static_cast<Py_ssize_t>(digest.size()));
}

template <class Convert> auto migration_vector(PyObject *object, Convert convert) {
    PyOwner sequence(PySequence_Fast(object, "migration field must be a sequence"));
    if (!sequence.get()) {
        throw PythonFailure{};
    }
    const auto size = fast_sequence_size(sequence.get());
    std::vector<decltype(convert(object))> result;
    result.reserve(static_cast<std::size_t>(size));
    for (Py_ssize_t index = 0; index < size; ++index) {
        result.push_back(convert(fast_sequence_item(sequence.get(), index)));
    }
    return result;
}

std::optional<std::string> migration_optional_text(PyObject *object) {
    return object == Py_None ? std::nullopt : std::optional(model_text(object));
}

c::PropertyDefinition migration_property(PyObject *object) {
    const auto item = [object](Py_ssize_t index) { return core_item(object, index); };
    if (!PyBool_Check(item(3))) {
        throw c::ValueError(c::ValueFault::invalid_migration);
    }
    return {
        migration_uuid(item(0)),
        model_text(item(1)),
        c::parse_type(model_text(item(2))),
        item(3) == Py_True ? c::Required::required : c::Required::optional,
        item(4) == Py_None ? std::nullopt : std::optional(core_value(item(4))),
        item(5) == Py_None ? std::nullopt : std::optional(migration_uuid(item(5))),
        migration_optional_text(item(6)),
        migration_optional_text(item(7)),
        migration_optional_text(item(8)),
        migration_optional_text(item(9)),
        migration_optional_text(item(10)),
    };
}

c::ConceptDescriptor migration_concept(PyObject *object) {
    return {
        migration_uuid(core_item(object, 0)),
        model_text(core_item(object, 1)),
        migration_vector(core_item(object, 2), [](auto *id) { return migration_uuid(id); }),
        migration_vector(core_item(object, 3), migration_property),
        migration_optional_text(core_item(object, 4)),
    };
}

c::PythonMigrationScript migration_script(PyObject *object) {
    return {
        model_text(core_item(object, 0)),
        model_text(core_item(object, 1)),
        model_text(core_item(object, 2)),
        migration_digest(core_item(object, 3)),
    };
}

PyObject *migration_script(const c::PythonMigrationScript &script) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "source", model_text(script.source));
    core_field(result.get(), "class_name", model_text(script.class_name));
    core_field(result.get(), "runtime_manifest", model_text(script.runtime_manifest));
    core_field(result.get(), "source_digest", migration_digest(script.source_digest));
    return result.release();
}

c::MigrationProposal migration_proposal(PyObject *object) {
    const auto item = [object](Py_ssize_t index) { return core_item(object, index); };
    const auto uuid = [](auto *entry) { return migration_uuid(entry); };
    const auto retention = model_text(item(7));
    if (retention != "retain_existing" && retention != "require_repair") {
        throw c::ValueError(c::ValueFault::invalid_migration);
    }
    return {
        migration_uuid(item(0)), model_text(item(1)),
        migration_vector(item(2), migration_concept),
        item(3) == Py_None ? std::nullopt : std::optional(migration_script(item(3))),
        migration_vector(item(4), uuid), migration_vector(item(5), uuid),
        migration_vector(item(6), uuid),
        retention == "retain_existing" ? c::ValidatorRetention::retain_existing
                                        : c::ValidatorRetention::require_repair,
    };
}

PyObject *migration_proposal(const c::MigrationProposal &proposal) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    const auto uuid = [](const c::Uuid &id) { return model_text(id.text()); };
    core_field(result.get(), "subject_concept", uuid(proposal.subject_concept));
    core_field(result.get(), "name", model_text(proposal.name));
    core_field(result.get(), "target_graph", core_descriptors(proposal.target_graph));
    core_field(result.get(), "script",
               proposal.script ? migration_script(*proposal.script) : Py_NewRef(Py_None));
    core_field(result.get(), "depends_on", core_list(proposal.depends_on, uuid));
    core_field(result.get(), "input_definitions", core_list(proposal.input_definitions, uuid));
    core_field(result.get(), "output_definitions", core_list(proposal.output_definitions, uuid));
    core_field(result.get(), "validator_policy",
               PyUnicode_FromString(proposal.validator_policy == c::ValidatorRetention::retain_existing
                                        ? "retain_existing" : "require_repair"));
    return result.release();
}

PyObject *migration_snapshot(const c::MigrationSchemaSnapshot &snapshot) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "id", model_text(snapshot.id.text()));
    core_field(result.get(), "subject_concept", model_text(snapshot.subject_concept.text()));
    core_field(result.get(), "anchor", core_version(snapshot.anchor));
    core_field(result.get(), "graph", core_descriptors(snapshot.graph));
    core_field(result.get(), "digest", migration_digest(snapshot.digest));
    return result.release();
}

PyObject *migration_view(const c::ViewIdentity &view) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "version", core_version(view.version));
    core_field(result.get(), "transaction_uuid", migration_uuid(view.transaction_uuid));
    core_field(
        result.get(), "revision",
        PyLong_FromUnsignedLongLong(c::NumericCodec::to_external(view.revision)));
    return result.release();
}

const char *migration_mode(c::MigrationMode mode) {
    switch (mode) {
    case c::MigrationMode::live:
        return "live";
    case c::MigrationMode::assessment:
        return "assessment";
    case c::MigrationMode::historical:
        return "historical";
    }
    throw c::ValueError(c::ValueFault::invalid_migration);
}

PyObject *migration_invocation(const c::MigrationInvocation &invocation) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "migration", model_text(invocation.migration.text()));
    core_field(result.get(), "database_uuid", model_text(invocation.database_uuid.text()));
    core_field(result.get(), "handle", model_text(invocation.handle.text()));
    core_field(result.get(), "record", model_text(invocation.record.text()));
    core_field(result.get(), "actual_concept", model_text(invocation.actual_concept.text()));
    core_field(result.get(), "source_capture", migration_view(invocation.source_capture));
    core_field(result.get(), "source_schema", migration_snapshot(invocation.source_schema));
    core_field(result.get(), "target_schema", migration_snapshot(invocation.target_schema));
    core_field(result.get(), "script", migration_script(invocation.script));
    core_field(result.get(), "mode", PyUnicode_FromString(migration_mode(invocation.mode)));
    core_field(result.get(), "transaction", migration_uuid(invocation.transaction));
    return result.release();
}

const char *migration_outcome(c::MigrationOutcome outcome) {
    switch (outcome) {
    case c::MigrationOutcome::passes_unchanged:
        return "passes_unchanged";
    case c::MigrationOutcome::passes_after_conversion:
        return "passes_after_conversion";
    case c::MigrationOutcome::repair_required:
        return "repair_required";
    case c::MigrationOutcome::conversion_failed:
        return "conversion_failed";
    case c::MigrationOutcome::unreadable:
        return "unreadable";
    }
    throw c::ValueError(c::ValueFault::invalid_migration);
}

PyObject *migration_report(const c::MigrationReportRow &row) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "database_uuid", model_text(row.database_uuid.text()));
    core_field(result.get(), "handle", model_text(row.handle.text()));
    core_field(result.get(), "handle_label", model_text(row.handle_label));
    core_field(result.get(), "version", core_version(row.version));
    core_field(result.get(), "record", migration_uuid(row.record));
    core_field(result.get(), "actual_concept", migration_uuid(row.actual_concept));
    core_field(result.get(), "definition", migration_uuid(row.definition));
    core_field(result.get(), "property", model_text(row.property));
    PyOwner key(row.key ? model_key(*row.key) : Py_NewRef(Py_None));
    if (!key.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "key", row.key ? PyTuple_Pack(1, key.get()) : Py_NewRef(Py_None));
    core_field(result.get(), "migration", migration_uuid(row.migration));
    core_field(result.get(), "step", migration_uuid(row.step));
    core_field(result.get(), "outcome", PyUnicode_FromString(migration_outcome(row.outcome)));
    core_field(result.get(), "reason", model_text(row.reason));
    core_field(result.get(), "blocks_publication", PyBool_FromLong(row.blocks_publication));
    return result.release();
}

PyObject *migration_versions(const c::MigrationVersions &versions) {
    return core_list(versions, [](const auto &entry) {
        PyOwner id(model_text(entry.first.text()));
        PyOwner version(core_version(entry.second));
        if (!id.get() || !version.get()) {
            throw PythonFailure{};
        }
        return PyTuple_Pack(2, id.get(), version.get());
    });
}

PyObject *migration_transaction(const std::optional<c::TransactionInfo> &info) {
    if (!info) {
        Py_RETURN_NONE;
    }
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "attempt", model_text(info->attempt.text()));
    core_field(result.get(), "origin",
               PyUnicode_FromString(info->origin == c::TransactionOrigin::explicit_user
                                        ? "explicit_user" : "migration_read"));
    core_field(result.get(), "base", core_version(info->base));
    core_field(result.get(), "logical_revision",
               PyLong_FromUnsignedLongLong(c::NumericCodec::to_external(info->logical_revision)));
    core_field(result.get(), "rollback_only", PyBool_FromLong(info->rollback_only));
    return result.release();
}

template <class Value> struct BoundMigration {
    std::uint64_t connection;
    std::shared_ptr<NativePayload<Value>> payload;
};

template <class Value> void destroy_migration(PyObject *capsule) {
    auto *bound = static_cast<BoundMigration<Value> *>(
        PyCapsule_GetPointer(capsule, PyCapsule_GetName(capsule)));
    if (!bound) {
        PyErr_Clear();
        return;
    }
    ReleasedGil released;
    delete bound;
}

template <class Value> PyObject *wrap_migration(Connection &owner, const Value &value,
                                                const char *tag) {
    auto bound = std::make_unique<BoundMigration<Value>>(
        BoundMigration<Value>{owner.identity, native_payload(owner, value)});
    auto *capsule = PyCapsule_New(bound.get(), tag, destroy_migration<Value>);
    if (capsule) {
        static_cast<void>(bound.release());
    }
    return capsule;
}

template <class Value> BoundMigration<Value> &bound_migration(Connection &owner, PyObject *capsule,
                                                               const char *tag) {
    if (!PyCapsule_IsValid(capsule, tag)) {
        throw c::StateError(c::StateFault::migration_token_stale);
    }
    auto *bound = static_cast<BoundMigration<Value> *>(PyCapsule_GetPointer(capsule, tag));
    if (!bound) {
        throw PythonFailure{};
    }
    if (bound->connection != owner.identity) {
        throw c::StateError(c::StateFault::migration_token_stale);
    }
    return *bound;
}

template <class Capture, class Operation>
auto model_run_migration(Connection &owner, Capture capture, Operation operation) {
    ReleasedGil released;
    const auto pinned = [&] {
        std::lock_guard held(owner.mutex);
        if (!owner.storage) {
            throw c::StateError(c::StateFault::closed_handle);
        }
        return capture();
    }();
    // Only the handle and capture pins outlive close. The connection can
    // destroy Storage and abandon its writers while a callback is parked.
    return operation(pinned);
}

void require_open_connection(Connection &owner) {
    std::lock_guard held(owner.mutex);
    if (!owner.storage) {
        throw c::StateError(c::StateFault::closed_handle);
    }
}

PyObject *migration_prepared(Connection &owner, const c::PreparedMigration &prepared,
                             const c::Uuid &receiver) {
    const auto &versions = prepared.versions();
    const auto anchor = std::find_if(versions.begin(), versions.end(), [&](const auto &entry) {
        return entry.first == receiver;
    });
    if (anchor == versions.end()) {
        throw c::StateError(c::StateFault::migration_capture_changed);
    }
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "proposal", migration_proposal(prepared.proposal()));
    core_field(result.get(), "target_anchor", core_version(anchor->second));
    core_field(result.get(), "proposal_digest", migration_digest(prepared.proposal_digest()));
    core_field(result.get(), "topology_digest", migration_digest(prepared.topology_digest()));
    core_field(result.get(), "versions", migration_versions(versions));
    core_field(result.get(), "capsule", wrap_migration(owner, prepared, prepared_migration_tag));
    return result.release();
}

PyObject *migration_assessment(Connection &owner, const c::MigrationAssessment &assessment) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "proposal_digest", migration_digest(assessment.proposal_digest()));
    core_field(result.get(), "topology_digest", migration_digest(assessment.topology_digest()));
    core_field(result.get(), "runtime_digest", assessment.runtime_digest()
                                                   ? migration_digest(*assessment.runtime_digest())
                                                   : Py_NewRef(Py_None));
    core_field(result.get(), "read_set_digest", migration_digest(assessment.read_set_digest()));
    core_field(result.get(), "versions", migration_versions(assessment.versions()));
    core_field(result.get(), "complete", PyBool_FromLong(assessment.complete()));
    core_field(result.get(), "eligible", PyBool_FromLong(assessment.eligible()));
    core_field(result.get(), "counts", core_list(assessment.counts(), [](const auto &entry) {
                   return Py_BuildValue("(sK)", migration_outcome(entry.first),
                                        static_cast<unsigned long long>(entry.second));
               }));
    core_field(result.get(), "blocking_count",
               PyLong_FromUnsignedLongLong(assessment.blocking_count()));
    core_field(result.get(), "capsule",
               wrap_migration(owner, assessment, migration_assessment_tag));
    return result.release();
}

// Endpoint and capture teardown can release their runner while the GIL is
// dropped. Callback exceptions also cross that native scope before translation.
using MigrationPyObject = std::shared_ptr<PyObject>;

MigrationPyObject own_migration_python(PyObject *owned) {
    PyOwner transfer(owned);
    auto reference = std::make_unique<DeferredPythonDecref>();
    reference->object = transfer.release();
    return MigrationPyObject(owned, [decref = reference.release()](PyObject *object) {
        std::unique_ptr<DeferredPythonDecref> pending(decref);
        if (auto *call = ModelCallbackCall::locked()) {
            call->defer_decref(std::move(pending));
        } else {
            const c::MigrationCallbackScope callback;
            const AcquiredGil gil;
            Py_DECREF(object);
        }
    });
}

template <class Error> struct MigrationRunnerException final : Error, MigrationPythonException {
    template <class Fault> MigrationRunnerException(Fault fault, MigrationPyObject exception)
        : Error(fault), MigrationPythonException{std::move(exception)} {}
};

MigrationPyObject migration_get_exception() {
    if (!PyErr_Occurred()) {
        PyErr_SetString(PyExc_SystemError, "migration callback returned with no result");
    }
    return own_migration_python(PyErr_GetRaisedException());
}

struct MigrationAssignmentFailure {
    MigrationPyObject python;
    std::exception_ptr native;
};

using MigrationAssignmentFailures = std::vector<MigrationAssignmentFailure>;

const MigrationAssignmentFailure *escaping_assignment(
    PyObject *error, const MigrationAssignmentFailures &assignments) {
    const auto find = [&](PyObject *identity) -> const MigrationAssignmentFailure * {
        for (const auto &assignment : assignments) {
            if (assignment.python.get() == identity) {
                return &assignment;
            }
        }
        return nullptr;
    };
    if (auto original = find(error)) {
        return original;
    }
    if (assignments.empty()) {
        return nullptr;
    }
    PyOwner cause(PyException_GetCause(error));
    auto original = find(cause.get());
    if (!original) {
        return nullptr;
    }
    // The stored-source runner wraps its escaping error explicitly. An
    // implicit __context__ or a new ordinary error is a different failure.
    PyOwner core_package(PyImport_ImportModule("gyldan_core"));
    PyOwner failure_type(core_package.get()
                             ? PyObject_GetAttrString(core_package.get(), "MigrationFailed")
                             : nullptr);
    if (!failure_type.get()) {
        PyErr_Clear();
        return nullptr;
    }
    return reinterpret_cast<PyObject *>(Py_TYPE(error)) == failure_type.get()
               ? original : nullptr;
}

[[noreturn]] void migration_runner_exception(const MigrationAssignmentFailures &assignments = {}) {
    const bool reportable = PyErr_ExceptionMatches(PyExc_Exception) != 0 &&
                            PyErr_ExceptionMatches(PyExc_MemoryError) == 0;
    auto error = migration_get_exception();
    if (!reportable) {
        throw MigrationPythonException{std::move(error)};
    }
    if (const auto original = escaping_assignment(error.get(), assignments)) {
        try {
            std::rethrow_exception(original->native);
        } catch (const c::MigrationAssignmentError &assignment) {
            throw c::MigrationAssignmentError(
                assignment, assignment.slot(), assignment.definition(), assignment.report_reason(),
                std::make_exception_ptr(MigrationPythonException{original->python}));
        }
    }
    PyOwner reason(PyObject_GetAttrString(error.get(), "reason"));
    const char *name = reason.get() && PyUnicode_Check(reason.get()) ?
                           PyUnicode_AsUTF8AndSize(reason.get(), nullptr) : nullptr;
    if (!name) {
        PyErr_Clear();
        throw MigrationRunnerException<c::ValueError>(c::ValueFault::migration_failed,
                                                       std::move(error));
    }
    using State = c::StateFault;
    constexpr std::pair<std::string_view, State> state_faults[] = {
        {"migration_runner_unavailable", State::migration_runner_unavailable},
        {"migration_runtime_mismatch", State::migration_runtime_mismatch},
        {"migration_dependency_changed", State::migration_dependency_changed},
        {"migration_capture_changed", State::migration_capture_changed},
        {"migration_context_ended", State::migration_context_ended},
        {"migration_transaction_control", State::migration_transaction_control},
    };
    for (const auto &[text, fault] : state_faults) {
        if (text == name) {
            throw MigrationRunnerException<c::StateError>(fault, std::move(error));
        }
    }
    using Value = c::ValueFault;
    constexpr std::pair<std::string_view, Value> value_faults[] = {
        {"invalid_migration", Value::invalid_migration},
        {"invalid_migration_result", Value::invalid_migration_result},
        {"migration_cycle", Value::migration_cycle},
        {"migration_conflict", Value::migration_conflict},
        {"migration_dependency_missing", Value::migration_dependency_missing},
        {"value_too_large", Value::value_too_large},
        {"validator_failed", Value::validator_failed},
        {"wrong_reference_target", Value::wrong_reference_target},
        {"wrong_key_kind", Value::wrong_key_kind},
        {"wrong_value_kind", Value::wrong_value_kind},
    };
    for (const auto &[text, fault] : value_faults) {
        if (text == name) {
            throw MigrationRunnerException<c::ValueError>(fault, std::move(error));
        }
    }
    throw MigrationRunnerException<c::ValueError>(Value::migration_failed, std::move(error));
}

const char *migration_failure_phase(c::MigrationFailurePhase phase) {
    switch (phase) {
    case c::MigrationFailurePhase::load:
        return "load";
    case c::MigrationFailurePhase::copy:
        return "copy";
    case c::MigrationFailurePhase::execute:
        return "execute";
    case c::MigrationFailurePhase::validate:
        return "validate";
    case c::MigrationFailurePhase::attach:
        return "attach";
    }
    throw c::ValueError(c::ValueFault::invalid_migration);
}

PyObject *migration_failure_cause(const std::exception_ptr &cause) {
    if (!cause) {
        return nullptr;
    }
    try {
        std::rethrow_exception(cause);
    } catch (...) {
        translate();
        return PyErr_GetRaisedException();
    }
}

bool migration_failure_coordinate(PyObject *error, const char *name, PyObject *coordinate) {
    PyOwner existing(PyObject_GetAttrString(error, name));
    if (!existing.get()) {
        throw PythonFailure{};
    }
    const auto same = PyObject_RichCompareBool(existing.get(), coordinate, Py_EQ);
    if (same < 0) {
        throw PythonFailure{};
    }
    return same != 0;
}

void translate_migration_failure(const c::MigrationFailure &error) noexcept {
    try {
        const auto &detail = error.detail();
        PyOwner package(PyImport_ImportModule("gyldan_core"));
        if (!package.get()) {
            throw PythonFailure{};
        }
        PyOwner kind(PyObject_GetAttrString(package.get(), "MigrationFailed"));
        PyOwner migration(model_text(detail.migration.text()));
        PyOwner handle(model_text(detail.handle.text()));
        PyOwner record(migration_uuid(detail.record));
        if (!kind.get() || !migration.get() || !handle.get() || !record.get()) {
            throw PythonFailure{};
        }
        PyOwner cause(migration_failure_cause(error.cause()));
        if (cause.get() && reinterpret_cast<PyObject *>(Py_TYPE(cause.get())) == kind.get()) {
            // Stored Python already knows the load/execute distinction and
            // owns the original Python cause. Keep that exact exception when
            // Engine has no more specific failure location.
            if (detail.phase == c::MigrationFailurePhase::execute && detail.property.empty() &&
                !detail.key &&
                migration_failure_coordinate(cause.get(), "migration_uuid", migration.get()) &&
                migration_failure_coordinate(cause.get(), "handle_uuid", handle.get()) &&
                migration_failure_coordinate(cause.get(), "record_uuid", record.get())) {
                PyErr_SetRaisedException(cause.release());
                return;
            }
            if (auto *original = PyException_GetCause(cause.get())) {
                cause = PyOwner(original);
            }
        }
        PyOwner args(PyTuple_Pack(3, migration.get(), handle.get(), record.get()));
        PyOwner kwargs(PyDict_New());
        if (!args.get() || !kwargs.get()) {
            throw PythonFailure{};
        }
        core_field(kwargs.get(), "phase", PyUnicode_FromString(migration_failure_phase(detail.phase)));
        core_field(kwargs.get(), "reason", model_text(detail.reason));
        if (!detail.property.empty()) {
            core_field(kwargs.get(), "property", model_text(detail.property));
        }
        if (detail.key) {
            PyOwner key_type(PyObject_GetAttrString(package.get(), "QueryKey"));
            PyOwner key(model_key(*detail.key));
            if (!key_type.get() || !key.get()) {
                throw PythonFailure{};
            }
            core_field(kwargs.get(), "key",
                       PyObject_CallFunctionObjArgs(key_type.get(), key.get(),
                                                    static_cast<PyObject *>(nullptr)));
        }
        PyOwner failure(PyObject_Call(kind.get(), args.get(), kwargs.get()));
        if (!failure.get()) {
            throw PythonFailure{};
        }
        if (cause.get()) {
            PyException_SetCause(failure.get(), cause.release());
        }
        PyErr_SetRaisedException(failure.release());
    } catch (const PythonFailure &) {
        // The C API left the allocation or construction error active.
    } catch (...) {
        translate();
    }
}

struct MigrationProxyScope {
    const std::thread::id thread = std::this_thread::get_id();
    bool active = true;
    std::vector<std::shared_ptr<const c::MigrationRecordReader>> references;
    MigrationAssignmentFailures assignments;

    void check() const {
        if (!active || thread != std::this_thread::get_id()) {
            throw c::StateError(c::StateFault::migration_context_ended);
        }
    }
};

struct MigrationProxyInvocation {
    const std::shared_ptr<MigrationProxyScope> scope = std::make_shared<MigrationProxyScope>();

    ~MigrationProxyInvocation() {
        scope->active = false;
        scope->references.clear();
        scope->assignments.clear();
    }
};

struct MigrationProxy {
    std::shared_ptr<MigrationProxyScope> scope;
    const c::MigrationRecordReader &reader;
    c::MigrationRecordTarget *target;
};

void destroy_migration_record(PyObject *capsule) {
    auto *proxy = static_cast<MigrationProxy *>(PyCapsule_GetPointer(capsule, migration_record_tag));
    if (!proxy) {
        PyErr_Clear();
        return;
    }
    delete proxy;
}

PyObject *wrap_migration_record(const std::shared_ptr<MigrationProxyScope> &scope,
                                const c::MigrationRecordReader &reader,
                                c::MigrationRecordTarget *target = nullptr) {
    auto proxy = std::make_unique<MigrationProxy>(MigrationProxy{scope, reader, target});
    auto *capsule = PyCapsule_New(proxy.get(), migration_record_tag, destroy_migration_record);
    if (capsule) {
        static_cast<void>(proxy.release());
    }
    return capsule;
}

PyObject *migration_record_call(PyObject *, PyObject *arguments) {
    PyObject *capsule = nullptr;
    PyObject *args = nullptr;
    const char *operation = nullptr;
    if (!PyArg_ParseTuple(arguments, "OsO!", &capsule, &operation, &PyTuple_Type, &args)) {
        return nullptr;
    }
    auto *proxy = static_cast<MigrationProxy *>(PyCapsule_GetPointer(capsule, migration_record_tag));
    if (!proxy) {
        return nullptr;
    }
    try {
        proxy->scope->check();
        const std::string_view op(operation);
        const auto item = [&](Py_ssize_t index) { return core_item(args, index); };
        if (op == "uuid") {
            return model_text(proxy->reader.record_id().text());
        }
        if (op == "concept_uuid") {
            return model_text(proxy->reader.concept_id().text());
        }
        if (op == "schema") {
            return migration_snapshot(proxy->reader.schema());
        }
        if (op == "reference") {
            auto reader = proxy->reader.reference(migration_uuid(item(0)));
            if (!reader) {
                throw c::KeyError(c::KeyFault::unknown_instance);
            }
            proxy->scope->references.push_back(reader);
            return wrap_migration_record(proxy->scope, *reader);
        }
        const auto property = model_text(item(0));
        if (op == "get") {
            return core_optional(proxy->reader.try_get(property, model_key(item(1))));
        }
        if (op == "keys") {
            return core_list(proxy->reader.keys(property), [](const auto &key) {
                return model_key(key);
            });
        }
        if (op == "ordered_map_keys") {
            return core_list(proxy->reader.ordered_map_keys(property), [](const auto &key) {
                return model_key(key);
            });
        }
        if (op == "set_map_replacement_member" && proxy->target) {
            proxy->target->set_map_replacement_member(property, model_key(item(1)), core_value(item(2)));
            Py_RETURN_NONE;
        }
        if ((op == "set" || op == "remove") && proxy->target) {
            const auto key = model_key(item(1));
            if (op == "set") {
                proxy->target->set(property, key, core_value(item(2)));
            } else {
                proxy->target->remove(property, key);
            }
            Py_RETURN_NONE;
        }
        throw c::ValueError(c::ValueFault::invalid_migration_result);
    } catch (const MigrationPythonException &error) {
        error.restore();
        return nullptr;
    } catch (const c::MigrationAssignmentError &) {
        const auto original = std::current_exception();
        translate();
        try {
            auto raised = migration_get_exception();
            proxy->scope->assignments.push_back({raised, original});
            PyErr_SetRaisedException(Py_NewRef(raised.get()));
        } catch (const std::bad_alloc &) {
            PyErr_NoMemory();
        }
        return nullptr;
    } catch (const PythonFailure &) {
        return nullptr;
    } catch (...) {
        translate();
        return nullptr;
    }
}

class PythonMigrationRunner final : public c::MigrationRunner {
    const MigrationPyObject runner_;

  public:
    explicit PythonMigrationRunner(PyObject *runner)
        : runner_(own_migration_python(Py_NewRef(runner))) {}

    std::string runtime_manifest() const override {
        const c::MigrationCallbackScope callback;
        ModelCallbackPause pause;
        auto manifest = [&] {
            const AcquiredGil gil;
            try {
                PyOwner result(PyObject_CallMethod(runner_.get(), "runtime_manifest", nullptr));
                if (!result.get()) {
                    throw PythonFailure{};
                }
                if (!PyUnicode_CheckExact(result.get())) {
                    throw c::StateError(c::StateFault::migration_runtime_mismatch);
                }
                try {
                    return model_text(result.get());
                } catch (const PythonFailure &) {
                    if (PyErr_ExceptionMatches(PyExc_UnicodeError)) {
                        PyErr_Clear();
                        throw c::StateError(c::StateFault::migration_runtime_mismatch);
                    }
                    throw;
                }
            } catch (const PythonFailure &) {
                migration_runner_exception();
            }
        }();
        pause.resume();
        return manifest;
    }

    void invoke(const c::MigrationInvocation &invocation, const c::MigrationRecordReader &source,
                c::MigrationRecordTarget &target) override {
        const c::MigrationCallbackScope callback;
        ModelCallbackPause pause;
        {
            const AcquiredGil gil;
            const MigrationProxyInvocation proxies;
            try {
                PyOwner wire(migration_invocation(invocation));
                PyOwner old_record(wrap_migration_record(proxies.scope, source));
                PyOwner new_record(wrap_migration_record(proxies.scope, target, &target));
                if (!old_record.get() || !new_record.get()) {
                    throw PythonFailure{};
                }
                PyOwner result(PyObject_CallMethod(runner_.get(), "invoke", "OOO", wire.get(),
                                                   old_record.get(), new_record.get()));
                if (!result.get()) {
                    throw PythonFailure{};
                }
            } catch (const PythonFailure &) {
                migration_runner_exception(proxies.scope->assignments);
            }
        }
        pause.resume();
    }
};

bool deliver_migration_report(PyObject *sink, const c::MigrationReportRow &row) {
    const c::MigrationCallbackScope callback;
    const AcquiredGil gil;
    try {
        PyOwner record(migration_report(row));
        PyOwner result(PyObject_CallFunctionObjArgs(sink, record.get(),
                                                    static_cast<PyObject *>(nullptr)));
        if (!result.get()) {
            throw PythonFailure{};
        }
        const auto continues = PyObject_IsTrue(result.get());
        if (continues < 0) {
            throw PythonFailure{};
        }
        return continues != 0;
    } catch (const PythonFailure &) {
        throw MigrationPythonException{migration_get_exception()};
    }
}
