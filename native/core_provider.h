// Included after model_bridge.h. This boundary owns wire conversion; Engine owns the model.
constexpr const char *core_cursor_tag = "gyldan.shared.core.cursor.v1";
constexpr const char *core_history_tag = "gyldan.shared.core.history.v1";
constexpr const char *core_typed_create_tag = "gyldan.shared.core.typed-create.v1";

PyObject *core_item(PyObject *sequence, Py_ssize_t index) {
    if (!PyTuple_Check(sequence) || index >= PyTuple_Size(sequence)) {
        throw std::invalid_argument("missing Core wire argument");
    }
    return PyTuple_GetItem(sequence, index);
}

c::ChangeNumber core_change(PyObject *object) {
    const auto number = PyLong_AsUnsignedLongLong(object);
    if (PyErr_Occurred()) {
        throw PythonFailure{};
    }
    return c::NumericCodec::from_external<c::ChangeNumber>(number);
}

c::RevisionNumber core_revision(PyObject *object) {
    const auto number = PyLong_AsUnsignedLongLong(object);
    if (PyErr_Occurred()) {
        throw PythonFailure{};
    }
    return c::NumericCodec::from_external<c::RevisionNumber>(number);
}

c::LayerChange core_layer(PyObject *object) {
    return {c::Uuid::parse(model_text(core_item(object, 0))), core_change(core_item(object, 1))};
}

PyObject *core_layer(const c::LayerChange &layer) {
    return Py_BuildValue(
        "(sK)", layer.handle.text().c_str(),
        static_cast<unsigned long long>(c::NumericCodec::to_external(layer.change)));
}

c::Version core_version(PyObject *object) {
    return c::Version::from_bytes(model_bytes(object));
}

PyObject *core_version(const c::Version &version) {
    return model_bytes(version.bytes());
}

c::Value core_value(PyObject *object) {
    const auto type = model_text(core_item(object, 0));
    auto *payload = core_item(object, 1);
    if (type == "string") {
        return c::Value::string(model_text(payload));
    }
    if (type == "bytes" && PyBytes_Check(payload)) {
        return c::Value::bytes(model_bytes(payload));
    }
    if (type == "boolean") {
        if (!PyBool_Check(payload)) {
            throw c::ValueError(c::ValueFault::wrong_value_kind);
        }
        return c::Value::boolean(payload == Py_True);
    }
    if (type == "number") {
        if (PyLong_Check(payload) && !PyBool_Check(payload)) {
            const auto number = PyLong_AsLongLong(payload);
            if (PyErr_Occurred()) {
                throw PythonFailure{};
            }
            return c::Value::integer(c::NumericCodec::integer(number));
        }
        if (PyFloat_Check(payload)) {
            return c::Value::real(PyFloat_AsDouble(payload));
        }
        throw c::ValueError(c::ValueFault::wrong_value_kind);
    }
    if (type == "bigint") {
        return c::Value::bigint(model_integer(payload));
    }
    if (type == "null" && payload == Py_None) {
        return c::Value::null();
    }
    if (type == "concept_instance") {
        return payload == Py_None ? c::Value::null_reference()
                                  : c::Value::reference(c::Uuid::parse(model_text(payload)));
    }
    throw c::ValueError(c::ValueFault::wrong_value_kind);
}

PyObject *core_value_payload(const c::Value &value) {
    PyOwner payload(nullptr);
    switch (value.kind()) {
    case c::ValueKind::null: {
        payload = PyOwner(Py_NewRef(Py_None));
        break;
    }
    case c::ValueKind::text: {
        payload = PyOwner(model_text(value.as_string()));
        break;
    }
    case c::ValueKind::bytes: {
        payload = PyOwner(model_bytes(value.as_bytes()));
        break;
    }
    case c::ValueKind::integer: {
        payload = PyOwner(PyLong_FromLongLong(c::NumericCodec::to_external(value.as_integer())));
        break;
    }
    case c::ValueKind::real: {
        payload = PyOwner(PyFloat_FromDouble(value.as_real()));
        break;
    }
    case c::ValueKind::boolean: {
        payload = PyOwner(PyBool_FromLong(value.as_boolean()));
        break;
    }
    case c::ValueKind::bigint: {
        payload = PyOwner(model_integer(value.as_bigint()));
        break;
    }
    case c::ValueKind::reference: {
        payload = PyOwner(value.is_null_reference() ? Py_NewRef(Py_None)
                                                    : model_text(value.as_reference()->text()));
        break;
    }
    }
    if (!payload.get()) {
        throw PythonFailure{};
    }
    return payload.release();
}

PyObject *core_value(const c::Value &value) {
    PyOwner payload(core_value_payload(value));
    return Py_BuildValue("(sO)", std::string(c::type_name(value.type())).c_str(), payload.get());
}

PyObject *core_optional(const std::optional<c::Value> &value) {
    return value ? core_value(*value) : Py_NewRef(Py_None);
}

void core_field(PyObject *dict, const char *name, PyObject *value) {
    PyOwner owned(value);
    if (!value || PyDict_SetItemString(dict, name, value) < 0) {
        throw PythonFailure{};
    }
}

PyObject *core_property_reading(const c::PropertyReading &reading) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "value", core_optional(reading.value));
    core_field(result.get(), "required",
               PyBool_FromLong(reading.required == c::Required::required));
    core_field(result.get(), "default", core_optional(reading.default_value));
    core_field(result.get(), "definition",
               reading.definition ? model_text(reading.definition->text()) : Py_NewRef(Py_None));
    return result.release();
}

PyObject *core_optional_text(const std::optional<std::string> &text) {
    return text ? model_text(*text) : Py_NewRef(Py_None);
}

PyObject *core_definition(const c::PropertyDefinition &definition) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "identity", model_text(definition.definition.text()));
    core_field(result.get(), "name", model_text(definition.name));
    core_field(result.get(), "type", model_text(std::string(c::type_name(definition.type))));
    core_field(result.get(), "required",
               PyBool_FromLong(definition.required == c::Required::required));
    core_field(result.get(), "default", core_optional(definition.default_value));
    core_field(result.get(), "target_concept",
               definition.target_concept ? model_text(definition.target_concept->text())
                                         : Py_NewRef(Py_None));
    core_field(result.get(), "python_name", core_optional_text(definition.python_name));
    core_field(result.get(), "shape", core_optional_text(definition.shape));
    core_field(result.get(), "element_type", core_optional_text(definition.element_type));
    core_field(result.get(), "value_type", core_optional_text(definition.value_type));
    core_field(result.get(), "validator", core_optional_text(definition.validator));
    return result.release();
}

template <class Range, class Convert> PyObject *core_list(const Range &range, Convert convert) {
    PyOwner result(PyList_New(0));
    if (!result.get()) {
        throw PythonFailure{};
    }
    for (const auto &item : range) {
        PyOwner value(convert(item));
        if (!value.get() || PyList_Append(result.get(), value.get()) < 0) {
            throw PythonFailure{};
        }
    }
    return result.release();
}

struct CoreDefinitionEdit {
    std::string_view property;
    std::optional<c::Value> value;
};

// The existing Handle API stages one edit at a time. Validate each planned
// edit against the same preceding edits without changing the pending view.
struct CoreDefinitionPreview {
    const c::Handle &handle;
    c::Uuid definition;
    std::span<const CoreDefinitionEdit> edits;

    c::Uuid concept_of(c::Uuid id) const {
        return handle.concept_of(id);
    }

    std::optional<c::Value> try_get(c::Uuid id, std::string_view property,
                                    const c::Key &key) const {
        if (id == definition && key.is_none()) {
            for (auto edit = edits.rbegin(); edit != edits.rend(); ++edit) {
                if (edit->property == property) {
                    return edit->value;
                }
            }
        }
        return handle.try_get(id, property, key);
    }

    std::vector<c::Key> keys(c::Uuid id, std::string_view property) const {
        return handle.keys(id, property);
    }
};

bool core_has_pending_writer(const c::Handle &handle) {
    // A rollback-only attempt can report open while reading its committed base.
    return handle.pinning() == c::Pinning::live &&
           handle.in_transaction() == c::InTransaction::open &&
           handle.view_identity().transaction_uuid.has_value();
}

void core_redefine_property(c::Handle &handle, const c::PropertyDefinition &existing,
                            c::PropertyType type, bool required,
                            const std::optional<c::Value> &default_value,
                            const std::optional<std::string> &validator) {
    // The name rule is mandatory. Raw writes may have stored equivalent JSON
    // with different formatting, which can be updated in place.
    const bool preserve_builtin_validator = existing.definition == c::builtins::name_id &&
                                            validator && *validator == c::builtins::name_validator;
    std::vector<CoreDefinitionEdit> edits;
    if (existing.default_value) {
        edits.push_back({"default", std::nullopt});
    }
    if (existing.validator && !preserve_builtin_validator) {
        edits.push_back({"validator", std::nullopt});
    }
    edits.push_back({"property_type", c::Value::string(std::string(c::type_name(type)))});
    edits.push_back({"required", c::Value::boolean(required)});
    if (default_value) {
        edits.push_back({"default", *default_value});
    }
    if (validator && (!preserve_builtin_validator || existing.validator != validator)) {
        edits.push_back({"validator", c::Value::string(*validator)});
    }
    const auto key = c::Key::none();
    // Engine supplies the refusal for unwritable states before any edit can stage.
    if (core_has_pending_writer(handle)) {
        const std::span<const CoreDefinitionEdit> plan(edits);
        for (std::size_t index = 0; index < plan.size(); ++index) {
            const auto &edit = plan[index];
            if (edit.value) {
                gyldan::engine::schema::validate_slot(
                    CoreDefinitionPreview{handle, existing.definition, plan.first(index)},
                    existing.definition, edit.property, key, *edit.value);
            } else {
                gyldan::engine::schema::validate_removal(
                    CoreDefinitionPreview{handle, existing.definition, plan.first(index + 1)},
                    {existing.definition, std::string(edit.property), key});
            }
        }
    }
    for (const auto &edit : edits) {
        if (edit.value) {
            handle.set(existing.definition, edit.property, key, *edit.value);
        } else {
            handle.remove(existing.definition, edit.property);
        }
    }
}

PyObject *core_descriptors(const std::vector<c::ConceptDescriptor> &descriptors) {
    return core_list(descriptors, [](const c::ConceptDescriptor &descriptor) {
        PyOwner result(PyDict_New());
        if (!result.get()) {
            throw PythonFailure{};
        }
        core_field(result.get(), "identity", model_text(descriptor.concept_id.text()));
        core_field(result.get(), "name", model_text(descriptor.name));
        core_field(result.get(), "parents", core_list(descriptor.extends, [](const auto &id) {
                       return model_text(id.text());
                   }));
        core_field(result.get(), "properties", core_list(descriptor.properties, core_definition));
        core_field(result.get(), "python_name", core_optional_text(descriptor.python_name));
        return result.release();
    });
}

struct CoreMetadata {
    c::Uuid instance;
    c::Uuid concept_id;
    c::ViewIdentity matching;
    c::ViewIdentity schema;
    std::vector<c::ConceptDescriptor> descriptors;
    c::SchemaAvailability available;
    bool migration_aware;
};

CoreMetadata core_capture(const c::QueryResult &row) {
    return {row.instance_uuid(),          row.concept_uuid(),        row.metadata().matching_view(),
            row.metadata().schema_view(), row.metadata().concepts(), row.schema_availability(),
            row.migration_aware()};
}

std::vector<c::ConceptDescriptor> core_schema(const c::Handle &handle, const c::Uuid &concept_id);

class CoreDescribeGuard final : public c::ViewGuard {
    c::Handle handle_;

  public:
    explicit CoreDescribeGuard(c::Handle handle) : handle_(std::move(handle)) {}

    void check() const override {
        static_cast<void>(handle_.view_identity());
    }
};

bool core_migration_aware(const c::Handle &schema, c::Uuid concept_id) {
    constexpr std::string_view head = "migration_head";
    if (!schema.property_definition(c::builtins::concept_id, head)) {
        return false;
    }
    std::set<c::Uuid> seen;
    std::vector<c::Uuid> ancestors{concept_id};
    while (!ancestors.empty()) {
        const auto id = ancestors.back();
        ancestors.pop_back();
        if (!seen.insert(id).second) {
            continue;
        }
        const auto transition = schema.try_get(id, head);
        if (transition && transition->is_reference() && !transition->is_null_reference()) {
            return true;
        }
        for (const auto &key : schema.keys(id, "extends")) {
            const auto parent = schema.try_get(id, "extends", key);
            if (parent && parent->is_reference() && !parent->is_null_reference()) {
                ancestors.push_back(*parent->as_reference());
            }
        }
    }
    return false;
}

CoreMetadata core_describe(const c::Handle &handle, const c::Uuid &instance) {
    // The caller supplies one captured snapshot. Describe its known UUID directly;
    // an all-instances cursor would enumerate the whole concept on every lookup.
    const auto concept_id = handle.concept_of(instance);
    const auto schema = c::detail::ReadCapture::schema(handle, concept_id);
    auto available = c::SchemaAvailability::available;
    try {
        static_cast<void>(schema.concept_of(concept_id));
    } catch (const c::KeyError &error) {
        if (error.reason() != c::KeyFault::unknown_instance &&
            error.reason() != c::KeyFault::unknown_concept) {
            throw;
        }
        available = c::SchemaAvailability::absent;
    }
    const auto aware = available == c::SchemaAvailability::available &&
                       core_migration_aware(schema, concept_id);
    auto descriptors = available == c::SchemaAvailability::available
                           ? core_schema(schema, concept_id)
                           : std::vector<c::ConceptDescriptor>{};
    // Keep Core's descriptor-graph and schema-availability checks shared with
    // query results, while retaining the captured owner through validation.
    auto metadata = std::make_shared<const c::QueryMetadata>(
        handle.view_identity(), schema.view_identity(), std::move(descriptors),
        std::make_shared<CoreDescribeGuard>(handle));
    return core_capture(
        c::QueryResult(instance, concept_id, available, std::move(metadata), aware));
}

PyObject *core_metadata(const CoreMetadata &metadata, bool shared_capture = false) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "instance_id", model_text(metadata.instance.text()));
    core_field(result.get(), "concept_id", model_text(metadata.concept_id.text()));
    core_field(result.get(), "version", core_version(metadata.matching.version));
    core_field(result.get(), "schema_version", core_version(metadata.schema.version));
    core_field(result.get(), "pending_revision",
               metadata.matching.pending_revision
                   ? model_text(metadata.matching.pending_revision->text())
                   : Py_NewRef(Py_None));
    core_field(result.get(), "transaction_uuid",
               metadata.matching.transaction_uuid
                   ? model_text(metadata.matching.transaction_uuid->text())
                   : Py_NewRef(Py_None));
    core_field(
        result.get(), "revision",
        PyLong_FromUnsignedLongLong(c::NumericCodec::to_external(metadata.matching.revision)));
    core_field(result.get(), "descriptors", core_descriptors(metadata.descriptors));
    core_field(result.get(), "class_available",
               PyBool_FromLong(metadata.available == c::SchemaAvailability::available));
    core_field(result.get(), "migration_aware", PyBool_FromLong(metadata.migration_aware));
    core_field(result.get(), "staged_schema",
               PyBool_FromLong(metadata.schema.transaction_uuid.has_value()));
    if (shared_capture) {
        core_field(result.get(), "shared_capture", Py_NewRef(Py_True));
    }
    return result.release();
}

enum class CoreReadingMode { transient, live, live_read_only, live_callback };

CoreReadingMode core_reading_mode(const c::Handle &receiver, c::SnapshotState state,
                                  bool read_only) {
    if (state == c::SnapshotState::committed || receiver.pinning() == c::Pinning::fixed) {
        return CoreReadingMode::transient;
    }
    if (c::in_migration_callback()) {
        return CoreReadingMode::live_callback;
    }
    return read_only ? CoreReadingMode::live_read_only : CoreReadingMode::live;
}

PyObject *core_token(const c::ViewIdentity &view, CoreReadingMode mode) {
    PyOwner version(core_version(view.version));
    PyOwner pending(view.transaction_uuid ? model_text(view.transaction_uuid->text())
                                          : Py_NewRef(Py_None));
    if (!version.get() || !pending.get()) {
        throw PythonFailure{};
    }
    return Py_BuildValue(
        "(OOKi)", version.get(), pending.get(),
        static_cast<unsigned long long>(c::NumericCodec::to_external(view.revision)),
        static_cast<int>(mode));
}

std::vector<c::ConceptDescriptor> core_schema(const c::Handle &handle, const c::Uuid &concept_id) {
    std::vector<c::ConceptDescriptor> result;
    std::set<c::Uuid> seen;
    std::vector<c::Uuid> pending{concept_id};
    while (!pending.empty()) {
        const auto id = pending.back();
        pending.pop_back();
        if (!seen.insert(id).second) {
            continue;
        }
        c::ConceptDescriptor descriptor{
            id, handle.concept_name(id), {}, handle.all_property_definitions(id)};
        for (const auto &key : handle.keys(id, "extends")) {
            const auto parent = handle.try_get(id, "extends", key);
            if (parent && parent->is_reference() && !parent->is_null_reference()) {
                descriptor.extends.push_back(*parent->as_reference());
            }
        }
        if (const auto name = handle.try_get(id, "python_name")) {
            if (name->is_string()) {
                descriptor.python_name = name->as_string();
            }
        }
        // Reverse pushes preserve the parent-first depth-first descriptor order.
        for (auto property = descriptor.properties.rbegin();
             property != descriptor.properties.rend(); ++property) {
            if (property->target_concept) {
                pending.push_back(*property->target_concept);
            }
        }
        pending.insert(pending.end(), descriptor.extends.rbegin(), descriptor.extends.rend());
        result.push_back(std::move(descriptor));
    }
    return result;
}

c::Condition core_condition(PyObject *object) {
    const auto kind = model_text(core_item(object, 0));
    if (kind != "leaf") {
        PyOwner sequence(
            PySequence_Fast(core_item(object, 1), "condition parts must be a sequence"));
        if (!sequence.get()) {
            throw PythonFailure{};
        }
        std::vector<c::Condition> parts;
        for (Py_ssize_t index = 0; index < fast_sequence_size(sequence.get()); ++index) {
            parts.push_back(core_condition(fast_sequence_item(sequence.get(), index)));
        }
        if (kind == "all_of") {
            return c::Conditions::all_of(std::move(parts));
        }
        if (kind == "any_of") {
            return c::Conditions::any_of(std::move(parts));
        }
        if (kind == "negation" && parts.size() == 1) {
            return c::Conditions::negation(std::move(parts.front()));
        }
        throw c::ValueError(c::ValueFault::invalid_condition);
    }
    const auto property = model_text(core_item(object, 1));
    const auto look_kind = model_text(core_item(object, 2));
    auto look = c::Conditions::single_value();
    if (look_kind == "entry") {
        look = c::Conditions::entry(model_key(core_item(object, 3)));
    } else if (look_kind == "any_entry") {
        look = c::Conditions::any_entry();
    } else if (look_kind != "single_value") {
        throw c::ValueError(c::ValueFault::invalid_condition);
    }
    auto *test = core_item(object, 4);
    const auto test_kind = model_text(core_item(test, 0));
    if (test_kind == "exists") {
        return c::Conditions::leaf(property, std::move(look), c::Conditions::exists());
    }
    if (test_kind == "equals") {
        return c::Conditions::leaf(property, std::move(look),
                                   c::Conditions::equals(core_value(core_item(test, 1))));
    }
    if (test_kind == "substring") {
        return c::Conditions::leaf(property, std::move(look),
                                   c::Conditions::substring(core_value(core_item(test, 1))));
    }
    if (test_kind == "one_of") {
        PyOwner sequence(PySequence_Fast(core_item(test, 1), "one_of values must be a sequence"));
        if (!sequence.get()) {
            throw PythonFailure{};
        }
        std::vector<c::Value> values;
        for (Py_ssize_t index = 0; index < fast_sequence_size(sequence.get()); ++index) {
            values.push_back(core_value(fast_sequence_item(sequence.get(), index)));
        }
        return c::Conditions::leaf(property, std::move(look),
                                   c::Conditions::one_of(std::move(values)));
    }
    if (test_kind == "in_range") {
        const auto bound = [](PyObject *object) -> std::optional<c::Bound> {
            if (object == Py_None) {
                return std::nullopt;
            }
            auto value = core_value(core_item(object, 0));
            return core_item(object, 1) == Py_True ? c::Conditions::inclusive(std::move(value))
                                                   : c::Conditions::exclusive(std::move(value));
        };
        return c::Conditions::leaf(
            property, std::move(look),
            c::Conditions::in_range(bound(core_item(test, 1)), bound(core_item(test, 2))));
    }
    throw c::ValueError(c::ValueFault::invalid_condition);
}

struct CoreCompactRow {
    c::Uuid instance;
    c::Uuid concept_id;
    bool available;
    bool migration_aware;
};

struct CoreCursorRow {
    std::variant<CoreMetadata, CoreCompactRow> metadata;
    bool shared_capture = false;
};

struct CoreCursorState {
    c::InstanceCursor cursor;
    // Retain the first row to keep its exact metadata identity alive. The
    // connection retires this state along with the cursor.
    std::optional<c::QueryResult> shared_capture;
    bool advancing = false;

    std::optional<CoreCursorRow> next(bool share_metadata, bool have_common) {
        if (advancing) {
            throw c::StateError(c::StateFault::invalid_cursor);
        }
        const struct AdvanceGuard {
            bool &advancing;
            explicit AdvanceGuard(bool &value) : advancing(value) { advancing = true; }
            ~AdvanceGuard() { advancing = false; }
        } advance(advancing);
        const auto row = cursor.next();
        if (!row) {
            return std::nullopt;
        }
        if (!share_metadata) {
            return CoreCursorRow{core_capture(*row)};
        }
        if (!shared_capture) {
            shared_capture = row;
        }
        const bool shared = &row->metadata() == &shared_capture->metadata();
        if (shared && have_common) {
            return CoreCursorRow{CoreCompactRow{
                row->instance_uuid(), row->concept_uuid(),
                row->schema_availability() == c::SchemaAvailability::available,
                row->migration_aware()}};
        }
        return CoreCursorRow{core_capture(*row), shared};
    }
};

struct CoreCursor {
    Connection *owner;
    std::shared_ptr<NativePayload<std::shared_ptr<CoreCursorState>>> payload;
    PyObject *database;

    ~CoreCursor() {
        {
            ReleasedGil released;
            payload.reset();
        }
        Py_DECREF(database);
    }
};

struct CoreHistory {
    Connection *owner;
    std::shared_ptr<NativePayload<c::HistorySnapshot>> payload;
    PyObject *database;

    ~CoreHistory() {
        {
            ReleasedGil released;
            payload.reset();
        }
        Py_DECREF(database);
    }
};

void core_destroy_cursor(PyObject *capsule) {
    auto *value = static_cast<CoreCursor *>(PyCapsule_GetPointer(capsule, core_cursor_tag));
    if (!value) {
        PyErr_Clear();
        return;
    }
    delete value;
}

void core_destroy_history(PyObject *capsule) {
    auto *value = static_cast<CoreHistory *>(PyCapsule_GetPointer(capsule, core_history_tag));
    if (!value) {
        PyErr_Clear();
        return;
    }
    delete value;
}

PyObject *core_wrap_cursor(Connection &owner, c::InstanceCursor value, PyObject *database) {
    auto owned = std::unique_ptr<CoreCursor>(new CoreCursor{
        &owner, native_payload(owner, std::make_shared<CoreCursorState>(
                                          CoreCursorState{std::move(value), std::nullopt})),
        Py_NewRef(database)});
    auto *result = PyCapsule_New(owned.get(), core_cursor_tag, core_destroy_cursor);
    if (result) {
        static_cast<void>(owned.release());
    }
    return result;
}

PyObject *core_wrap_history(Connection &owner, c::HistorySnapshot value, PyObject *database) {
    auto owned = std::unique_ptr<CoreHistory>(
        new CoreHistory{&owner, native_payload(owner, std::move(value)), Py_NewRef(database)});
    auto *result = PyCapsule_New(owned.get(), core_history_tag, core_destroy_history);
    if (result) {
        static_cast<void>(owned.release());
    }
    return result;
}

c::PropertyRef core_property_ref(PyObject *object) {
    return {c::Uuid::parse(model_text(core_item(object, 0))), model_text(core_item(object, 1)),
            model_key(core_item(object, 2))};
}

PyObject *core_property_ref(const c::PropertyRef &property) {
    PyOwner name(model_text(property.property));
    PyOwner key(model_key(property.key));
    if (!name.get() || !key.get()) {
        throw PythonFailure{};
    }
    return Py_BuildValue("(sOO)", property.instance.text().c_str(), name.get(), key.get());
}

std::vector<c::PropertyRef> core_selection(PyObject *object) {
    PyOwner sequence(PySequence_Fast(object, "selection must be a sequence"));
    if (!sequence.get()) {
        throw PythonFailure{};
    }
    std::vector<c::PropertyRef> result;
    for (Py_ssize_t index = 0; index < fast_sequence_size(sequence.get()); ++index) {
        result.push_back(core_property_ref(fast_sequence_item(sequence.get(), index)));
    }
    return result;
}

c::Handle core_history_source(const c::Handle &receiver, const std::optional<c::Uuid> &selected) {
    return selected ? receiver.ancestor(*selected) : receiver;
}

PyObject *core_get_handle(PyObject *, PyObject *arguments) {
    PyObject *database = nullptr;
    PyObject *label = nullptr;
    int in_callback = 0;
    if (!PyArg_ParseTuple(arguments, "OOp", &database, &label, &in_callback)) {
        return nullptr;
    }
    auto *owner = connection(database);
    if (!owner) {
        return nullptr;
    }
    try {
        std::optional<c::MigrationCallbackScope> callback;
        if (in_callback) {
            callback.emplace();
        }
        const auto name = model_text(label);
        return wrap_handle(
            *owner, model_run(*owner, [&] { return owner->storage->get_handle(name); }), database);
    } catch (const PythonFailure &) {
        return nullptr;
    } catch (...) {
        translate();
        return nullptr;
    }
}

#include "graph_bridge.h"
#include "migration_bridge.h"

bool core_mutates_handle(std::string_view operation) {
    constexpr std::string_view mutations[] = {
        "begin", "commit", "rollback", "close_handle", "create_instance", "set", "remove",
        "create_typed_instance",
        "define_property", "use_property", "set_store", "create_handle", "merge_to_parent",
        "set_migration_runner", "install_migrations", "ensure_migrated", "stage_schema_change",
        "run_migrations", "delete_handle",
    };
    return std::find(std::begin(mutations), std::end(mutations), operation) != std::end(mutations);
}

c::QueryOrder core_query_order(PyObject *terms) {
    if (!PyTuple_Check(terms)) {
        throw c::ValueError(c::ValueFault::invalid_query_order);
    }
    c::QueryOrder order;
    order.reserve(static_cast<std::size_t>(PyTuple_Size(terms)));
    for (Py_ssize_t index = 0; index < PyTuple_Size(terms); ++index) {
        auto *term = core_item(terms, index);
        auto *descending = core_item(term, 1);
        auto *missing_first = core_item(term, 2);
        if (!PyBool_Check(descending) || !PyBool_Check(missing_first)) {
            throw c::ValueError(c::ValueFault::invalid_query_order);
        }
        order.push_back({model_text(core_item(term, 0)),
                         descending == Py_True ? c::SortDirection::descending
                                               : c::SortDirection::ascending,
                         missing_first == Py_True ? c::MissingPlacement::first
                                                  : c::MissingPlacement::last});
    }
    return order;
}

struct CommittedReadRequiresSerialization {};

struct CommittedReadRequiresFixedView : std::invalid_argument {
    CommittedReadRequiresFixedView()
        : std::invalid_argument("committed read requires a fixed committed handle") {}
};

class CommittedReadLease {
    Connection &owner_;
    std::optional<c::Handle> snapshot_;

  public:
    CommittedReadLease(Connection &owner, const BoundHandle &bound) : owner_(owner) {
        std::lock_guard held(owner_.mutex);
        if (!owner_.storage || owner_.releasing_storage) {
            throw c::StateError(c::StateFault::closed_handle);
        }
        const auto &snapshot = bound.payload->get();
        if (snapshot.pinning() != c::Pinning::fixed) {
            throw CommittedReadRequiresFixedView{};
        }
        const auto view = snapshot.view_identity();
        if (view.pending_revision || view.transaction_uuid) {
            throw CommittedReadRequiresFixedView{};
        }
        snapshot_.emplace(snapshot);
        ++owner_.committed_reads;
    }

    CommittedReadLease(const CommittedReadLease &) = delete;
    CommittedReadLease &operator=(const CommittedReadLease &) = delete;

    ~CommittedReadLease() {
        snapshot_.reset();
        std::lock_guard held(owner_.mutex);
        if (--owner_.committed_reads == 0) {
            owner_.committed_reads_drained.notify_all();
        }
    }

    const c::Handle &snapshot() const { return *snapshot_; }
};

bool core_callback_free(const c::Handle &snapshot) {
    // The Engine may materialize any visible migration during a normal read.
    // Inspect the vocabulary identity without materializing a record.
    try {
        (void)snapshot.concept_of(gyldan::engine::migration::migration_concept);
    } catch (const c::KeyError &error) {
        if (error.reason() == c::KeyFault::unknown_instance) {
            return true;
        }
        throw;
    }
    return false;
}

void core_require_callback_free(const c::Handle &snapshot) {
    if (!core_callback_free(snapshot)) {
        throw CommittedReadRequiresSerialization{};
    }
}

struct CoreTypedCreateProof {
    std::weak_ptr<NativePayload<c::Handle>> handle;
    c::Uuid concept_id;
    c::TransactionInfo expected;
    bool usable = true;
};

struct CoreTypedCreatePlan {
    std::unique_ptr<CoreTypedCreateProof> proof;
    std::vector<c::ConceptDescriptor> descriptors;
};

void core_destroy_typed_create(PyObject *capsule) {
    auto *proof =
        static_cast<CoreTypedCreateProof *>(PyCapsule_GetPointer(capsule, core_typed_create_tag));
    delete proof;
}

std::optional<CoreTypedCreatePlan> core_prepare_typed_create(BoundHandle &bound,
                                                            const c::Uuid &concept_id,
                                                            const c::Uuid &attempt) {
    const auto &handle = bound.payload->get();
    auto info = handle.transaction_info();
    if (!info || info->attempt != attempt || info->rollback_only ||
        info->origin != c::TransactionOrigin::explicit_user ||
        info->logical_revision != c::RevisionNumber::initial() ||
        concept_id == c::builtins::concept_id || concept_id == c::builtins::property_id ||
        !core_callback_free(handle)) {
        return std::nullopt;
    }
    const auto schema = c::detail::ReadCapture::schema(handle, concept_id);
    const auto schema_view = schema.view_identity();
    if (schema_view.version != info->base || schema_view.transaction_uuid ||
        schema_view.pending_revision) {
        return std::nullopt;
    }
    try {
        if (schema.concept_of(concept_id) != c::builtins::concept_id) {
            return std::nullopt;
        }
    } catch (const c::KeyError &error) {
        if (error.reason() == c::KeyFault::unknown_instance ||
            error.reason() == c::KeyFault::unknown_concept) {
            return std::nullopt;
        }
        throw;
    }
    auto descriptors = core_schema(schema, concept_id);
    return CoreTypedCreatePlan{
        std::make_unique<CoreTypedCreateProof>(
            CoreTypedCreateProof{bound.payload, concept_id, std::move(*info)}),
        std::move(descriptors)};
}

std::vector<c::InitialProperty> core_initial_properties(PyObject *object) {
    PyOwner sequence(PySequence_Fast(object, "initial properties must be a sequence"));
    if (!sequence.get()) {
        throw PythonFailure{};
    }
    std::vector<c::InitialProperty> initial;
    const auto count = fast_sequence_size(sequence.get());
    initial.reserve(static_cast<std::size_t>(count));
    for (Py_ssize_t index = 0; index < count; ++index) {
        auto *row = fast_sequence_item(sequence.get(), index);
        initial.push_back({model_text(core_item(row, 0)), model_key(core_item(row, 1)),
                           core_value(core_item(row, 2))});
    }
    return initial;
}

bool core_matches_typed_attempt(const c::TransactionInfo &expected,
                                const std::optional<c::TransactionInfo> &found) {
    return found && !found->rollback_only && found->origin == expected.origin &&
           found->attempt == expected.attempt && found->base == expected.base;
}

struct CoreCreatedInstance {
    c::Uuid identity;
    std::optional<c::RevisionNumber> revision;
};

std::optional<CoreCreatedInstance> core_create_typed_instance(
    BoundHandle &bound, CoreTypedCreateProof &proof, c::RevisionNumber revision,
    const std::vector<c::InitialProperty> &initial) {
    if (proof.handle.lock() != bound.payload || !proof.usable ||
        proof.expected.logical_revision != revision ||
        !std::ranges::all_of(initial, [](const c::InitialProperty &property) {
            return property.key.is_none() && !property.value.is_reference();
        })) {
        return std::nullopt;
    }
    auto &handle = bound.payload->get();
    const auto before = handle.transaction_info();
    if (!core_matches_typed_attempt(proof.expected, before) ||
        before->logical_revision != revision) {
        proof.usable = false;
        return std::nullopt;
    }

    // The proof starts at the empty attempt with migration vocabulary absent.
    // Each accepted continuation adds one ordinary scalar record. Other
    // logical mutations, including through an alias, invalidate the revision.
    // Validation and create run together under the connection mutex.
    proof.usable = false;
    const auto identity = handle.create_instance(proof.concept_id, "", initial);
    const auto after = handle.transaction_info();
    using Number = c::NumericCodec;
    if (!core_matches_typed_attempt(proof.expected, after) || after->logical_revision < revision ||
        Number::to_external(after->logical_revision) - Number::to_external(revision) !=
            1 + initial.size()) {
        // A missing wrapper receipt does not undo the already staged record.
        return CoreCreatedInstance{identity, std::nullopt};
    }
    proof.expected.logical_revision = after->logical_revision;
    proof.usable = true;
    return CoreCreatedInstance{identity, after->logical_revision};
}

struct CoreCommittedPage {
    using Row = std::pair<c::Uuid, std::vector<std::optional<c::Value>>>;
    std::vector<Row> rows;
    std::optional<c::Uuid> next_after;
};

CoreCommittedPage core_read_committed_page(
    const c::Handle &snapshot, const c::Uuid &concept_id, const c::Condition &condition,
    c::QueryOrder order, const std::vector<std::string> &fields,
    const std::optional<c::Uuid> &after, std::size_t limit, bool descending_identity) {
    core_require_callback_free(snapshot);
    // Engine breaks ties by ascending UUID. Inverting all terms (including
    // missing placement) lets us reverse its scan order, including UUID ties.
    if (descending_identity) {
        for (auto &term : order) {
            term.direction = term.direction == c::SortDirection::ascending
                                 ? c::SortDirection::descending : c::SortDirection::ascending;
            term.missing = term.missing == c::MissingPlacement::first
                               ? c::MissingPlacement::last : c::MissingPlacement::first;
        }
    }
    auto cursor = snapshot.find(concept_id, condition, std::move(order));
    std::deque<c::Uuid> page;
    bool anchor_found = !after;
    while (const auto row = cursor.next()) {
        const auto identity = row->instance_uuid();
        if (after && identity == *after) {
            anchor_found = true;
            if (descending_identity) {
                break;
            }
            continue;
        }
        if (descending_identity || anchor_found) {
            page.push_back(identity);
            if (page.size() == limit + 1 && !descending_identity) {
                break;
            }
            if (page.size() > limit + 1) {
                page.pop_front();
            }
        }
    }
    if (!anchor_found) {
        throw std::invalid_argument("The committed read cursor is no longer visible");
    }
    if (descending_identity) {
        std::reverse(page.begin(), page.end());
    }
    CoreCommittedPage result;
    if (page.size() > limit) {
        page.pop_back();
        result.next_after = page.back();
    }
    result.rows.reserve(page.size());
    // The lease fixes the schema for this page. Derived concepts may have
    // different defaults, but every row of one concept shares a projection.
    std::map<c::Uuid, std::vector<std::optional<c::Value>>> defaults;
    for (const auto &identity : page) {
        const auto actual = snapshot.concept_of(identity);
        auto [entry, inserted] = defaults.try_emplace(actual);
        if (inserted) {
            entry->second.reserve(fields.size());
            for (const auto &field : fields) {
                const auto definition = snapshot.property_definition(actual, field);
                if (!definition) {
                    throw c::KeyError(c::KeyFault::unknown_property);
                }
                if (definition->shape && *definition->shape != "scalar") {
                    throw std::invalid_argument("committed read projection requires scalar fields");
                }
                entry->second.push_back(definition->default_value);
            }
        }
        std::vector<std::optional<c::Value>> values;
        values.reserve(fields.size());
        for (const auto &field : fields) {
            auto value = snapshot.try_get(identity, field);
            values.push_back(value ? std::move(value) : entry->second[values.size()]);
        }
        result.rows.emplace_back(identity, std::move(values));
    }
    return result;
}

PyObject *core_committed_page(const CoreCommittedPage &page, const std::vector<std::string> &fields) {
    PyOwner result(PyDict_New());
    if (!result.get()) {
        throw PythonFailure{};
    }
    core_field(result.get(), "rows", core_list(page.rows, [&](const auto &row) {
        const auto &[identity, values] = row;
        PyOwner projected(PyDict_New());
        if (!projected.get()) {
            throw PythonFailure{};
        }
        for (std::size_t i = 0; i != fields.size(); ++i) {
            PyOwner name(model_text(fields[i]));
            PyOwner value(values[i] ? core_value_payload(*values[i]) : Py_NewRef(Py_None));
            if (!name.get() || PyDict_SetItem(projected.get(), name.get(), value.get()) < 0) {
                throw PythonFailure{};
            }
        }
        return Py_BuildValue("(sO)", identity.text().c_str(), projected.get());
    }));
    core_field(result.get(), "next_after",
               page.next_after ? model_text(page.next_after->text()) : Py_NewRef(Py_None));
    return result.release();
}

PyObject *core_call(PyObject *, PyObject *arguments) {
    PyObject *database = nullptr;
    PyObject *capsule = nullptr;
    PyObject *args = nullptr;
    const char *operation = nullptr;
    int in_callback = 0;
    if (!PyArg_ParseTuple(arguments, "OOsO!p", &database, &capsule, &operation, &PyTuple_Type,
                          &args, &in_callback)) {
        return nullptr;
    }
    auto *owner = connection(database);
    if (!owner) {
        return nullptr;
    }
    try {
        std::optional<c::MigrationCallbackScope> callback;
        if (in_callback) {
            callback.emplace();
        }
        const std::string_view op(operation);
        if (core_mutates_handle(op)) {
            c::require_outside_migration_callback();
        }
        const auto item = [&](Py_ssize_t index) { return core_item(args, index); };
        const auto text = [&](Py_ssize_t index) { return model_text(item(index)); };
        const auto id = [&](Py_ssize_t index) { return c::Uuid::parse(text(index)); };
        if (op == "database_identity") {
            model_run(*owner, [] {});
            return PyLong_FromUnsignedLongLong(owner->identity);
        }
        if (op == "is_read_only") {
            model_run(*owner, [] {});
            return PyBool_FromLong(owner->read_only);
        }
        if (op == "handle_relationships") {
            const auto rows = model_run(*owner, [&] { return owner->storage->handle_relationships(); });
            return core_list(rows, [](const auto &row) {
                PyOwner parents(core_list(row.parents, [](const auto &parent) {
                    return model_text(parent.text());
                }));
                return Py_BuildValue("(sO)", row.id.text().c_str(), parents.get());
            });
        }
        const auto state_name = [](s::HandleState state) {
            switch (state) {
            case s::HandleState::active:
                return "active";
            case s::HandleState::waiting:
                return "waiting";
            case s::HandleState::deleted:
                return "deleted";
            case s::HandleState::unknown:
                break;
            }
            return "unknown";
        };
        if (op == "delete_handle") {
            const auto target = id(0);
            const auto result =
                model_run(*owner, [&] { return owner->storage->delete_handle(target); });
            return Py_BuildValue("(ss)", result.operation.text().c_str(),
                                 state_name(result.state));
        }
        if (op == "handle_state") {
            const auto target = id(0);
            return PyUnicode_FromString(state_name(
                model_run(*owner, [&] { return owner->storage->handle_state(target); })));
        }
        if (op == "pending_deletions") {
            const auto rows =
                model_run(*owner, [&] { return owner->storage->pending_deletions(); });
            return core_list(rows, [](const auto &row) {
                return Py_BuildValue("(ss)", row.first.text().c_str(), row.second.text().c_str());
            });
        }
        if (op == "unused_handles") {
            const auto rows = model_run(*owner, [&] { return owner->storage->unused_handles(); });
            return core_list(rows, [](const auto &row) { return model_text(row.text()); });
        }
        if (op == "transaction_outcome") {
            const auto handle_id = id(0);
            const auto attempt = id(1);
            const auto outcome = model_run(
                *owner, [&] { return owner->storage->transaction_outcome(handle_id, attempt); });
            const auto status = outcome.status() == c::TransactionStatus::committed ? "committed"
                                : outcome.status() == c::TransactionStatus::not_committed
                                    ? "not_committed"
                                    : "unknown";
            PyOwner change(outcome.change() ? PyLong_FromUnsignedLongLong(
                                                  c::NumericCodec::to_external(*outcome.change()))
                                            : Py_NewRef(Py_None));
            if (!change.get()) {
                return nullptr;
            }
            return Py_BuildValue("(sO)", status, change.get());
        }
        auto *bound = static_cast<BoundHandle *>(PyCapsule_GetPointer(capsule, handle_tag));
        if (!bound) {
            return nullptr;
        }
        if (bound->owner != owner) {
            throw std::invalid_argument("handle belongs to another native session");
        }
        const auto handle = [&]() -> c::Handle & { return bound->payload->get(); };
        const auto run_callback_handle = [&](auto call) {
            return model_run_with_callbacks(*owner, handle, std::move(call));
        };
        if (op == "transaction_info") {
            return migration_transaction(
                model_run(*owner, [&] { return handle().transaction_info(); }));
        }
        if (op == "install_migrations") {
            model_run(*owner, [&] { handle().install_migrations(); });
            Py_RETURN_NONE;
        }
        if (op == "ensure_migrated") {
            const auto instance = id(0);
            return PyBool_FromLong(run_callback_handle(
                [&](auto &pinned) { return pinned.ensure_migrated(instance); }));
        }
        if (op == "run_migrations") {
            const auto concept_id = id(0);
            return PyLong_FromSize_t(run_callback_handle(
                [&](auto &pinned) { return pinned.run_migrations(concept_id); }));
        }
        if (op == "set_migration_runner") {
            std::shared_ptr<c::MigrationRunner> runner;
            if (item(0) != Py_None) {
                runner = std::make_shared<PythonMigrationRunner>(item(0));
            }
            model_run_migration(
                *owner, [&] { return handle(); }, [&](c::Handle endpoint) {
                    endpoint.set_migration_runner(std::move(runner));
                });
            Py_RETURN_NONE;
        }
        if (op == "prepare_schema_change") {
            const auto proposal = migration_proposal(item(0));
            const auto [prepared, receiver] = model_run_migration(
                *owner, [&] { return handle(); }, [&](const c::Handle &endpoint) {
                    return std::pair(endpoint.prepare_schema_change(proposal), endpoint.uuid());
                });
            return migration_prepared(*owner, prepared, receiver);
        }
        if (op == "check_migrations") {
            const auto &prepared =
                bound_migration<c::PreparedMigration>(*owner, item(0), prepared_migration_tag);
            auto *report = item(1);
            if (report != Py_None && !PyCallable_Check(report)) {
                throw c::ValueError(c::ValueFault::invalid_migration);
            }
            const c::MigrationReportSink sink = [owner, report](const auto &row) {
                require_open_connection(*owner);
                const auto keep_going = report == Py_None || deliver_migration_report(report, row);
                require_open_connection(*owner);
                return keep_going;
            };
            const auto assessment = model_run_migration(
                *owner, [&] { return std::pair(handle(), prepared.payload->get()); },
                [&](const auto &input) { return input.first.check_migrations(input.second, sink); });
            return migration_assessment(*owner, assessment);
        }
        if (op == "stage_schema_change") {
            const auto attempt = id(0);
            const auto &prepared =
                bound_migration<c::PreparedMigration>(*owner, item(1), prepared_migration_tag);
            const auto &assessment =
                bound_migration<c::MigrationAssessment>(*owner, item(2), migration_assessment_tag);
            model_run_with_callbacks(
                *owner,
                [&] { return std::tuple(handle(), prepared.payload->get(), assessment.payload->get()); },
                [&](auto &pinned) {
                    auto &[endpoint, change, token] = pinned;
                    endpoint.stage_schema_change(attempt, change, token);
                });
            Py_RETURN_NONE;
        }
        if (op == "get_id") {
            return model_text(model_run(*owner, [&] { return handle().uuid().text(); }));
        }
        if (op == "get_version") {
            return core_version(model_run(*owner, [&] { return handle().version(); }));
        }
        if (op == "in_transaction") {
            return PyBool_FromLong(model_run(
                *owner, [&] { return handle().in_transaction() == c::InTransaction::open; }));
        }
        if (op == "is_fixed") {
            return PyBool_FromLong(
                model_run(*owner, [&] { return handle().pinning() == c::Pinning::fixed; }));
        }
        if (op == "is_closed") {
            return PyBool_FromLong(
                model_run(*owner, [&] { return handle().closure() == c::ClosureState::closed; }));
        }
        if (op == "at") {
            if (PyLong_Check(item(0))) {
                const auto change = core_change(item(0));
                return wrap_handle(*owner, model_run(*owner, [&] { return handle().at(change); }),
                                   database);
            }
            const auto version = core_version(item(0));
            return wrap_handle(*owner, model_run(*owner, [&] { return handle().at(version); }),
                               database);
        }
        if (op == "snapshot") {
            const auto state =
                item(0) == Py_True ? c::SnapshotState::committed : c::SnapshotState::visible;
            return wrap_handle(*owner, model_run(*owner, [&] { return handle().snapshot(state); }),
                               database);
        }
        if (op == "begin" || op == "rollback" || op == "close_handle") {
            model_run(*owner, [&] {
                if (op == "begin") {
                    handle().start_transaction();
                } else if (op == "rollback") {
                    handle().rollback();
                } else {
                    if (handle().closure() != c::ClosureState::closed) {
                        handle().close();
                    }
                }
            });
            Py_RETURN_NONE;
        }
        if (op == "commit") {
            const auto change = run_callback_handle([](auto &endpoint) { return endpoint.commit(); });
            return PyLong_FromUnsignedLongLong(c::NumericCodec::to_external(change));
        }
        if (op == "find_concept") {
            const auto name = text(0);
            const auto found = model_run(*owner, [&] { return handle().try_find_concept(name); });
            return found ? model_text(found->text()) : Py_NewRef(Py_None);
        }
        if (op == "concept_of" || op == "concept_name") {
            const auto identity = id(0);
            return model_text(model_run(*owner, [&] {
                return op == "concept_of" ? handle().concept_of(identity).text()
                                          : handle().concept_name(identity);
            }));
        }
        if (op == "get_instance") {
            const auto instance = id(0);
            run_callback_handle([&](const auto &pinned) {
                c::detail::ReadCapture::materialize(pinned, instance);
            });
            Py_RETURN_NONE;
        }
        if (op == "concept_is_a") {
            const auto concept_id = id(0);
            const auto ancestor = id(1);
            return PyBool_FromLong(
                model_run(*owner, [&] { return handle().concept_is_a(concept_id, ancestor); }));
        }
        if (op == "prepare_typed_create") {
            if (c::in_migration_callback()) {
                Py_RETURN_NONE;
            }
            const auto concept_id = id(0);
            const auto attempt = id(1);
            auto plan = model_run(*owner, [&] {
                return core_prepare_typed_create(*bound, concept_id, attempt);
            });
            if (!plan) {
                Py_RETURN_NONE;
            }
            PyOwner token(PyCapsule_New(plan->proof.get(), core_typed_create_tag,
                                        core_destroy_typed_create));
            if (!token.get()) {
                return nullptr;
            }
            const auto *proof = plan->proof.release();
            PyOwner version(core_version(proof->expected.base));
            PyOwner descriptors(core_descriptors(plan->descriptors));
            if (!version.get() || !descriptors.get()) {
                return nullptr;
            }
            return Py_BuildValue("(OOO)", token.get(), version.get(), descriptors.get());
        }
        if (op == "create_typed_instance") {
            auto *proof = static_cast<CoreTypedCreateProof *>(
                PyCapsule_GetPointer(item(0), core_typed_create_tag));
            if (!proof) {
                return nullptr;
            }
            const auto revision = core_revision(item(1));
            const auto initial = core_initial_properties(item(2));
            const auto result = model_run(*owner, [&] {
                return core_create_typed_instance(*bound, *proof, revision, initial);
            });
            if (!result) {
                Py_RETURN_NONE;
            }
            PyOwner identity(model_text(result->identity.text()));
            PyOwner written_revision(result->revision
                                         ? PyLong_FromUnsignedLongLong(
                                               c::NumericCodec::to_external(*result->revision))
                                         : Py_NewRef(Py_None));
            if (!identity.get() || !written_revision.get()) {
                return nullptr;
            }
            return Py_BuildValue("(OO)", identity.get(), written_revision.get());
        }
        if (op == "create_instance") {
            const auto concept_id = id(0);
            const auto name = text(1);
            const auto initial = core_initial_properties(item(2));
            return model_text(model_run(*owner, [&] {
                return handle().create_instance(concept_id, name, initial).text();
            }));
        }
        if (op == "try_get" || op == "set" || op == "move_map_entry" || op == "remove") {
            const auto instance = id(0);
            const auto property = text(1);
            const auto key = model_key(item(2));
            if (op == "try_get") {
                return core_optional(run_callback_handle(
                    [&](const auto &pinned) { return pinned.try_get(instance, property, key); }));
            }
            if (op == "set") {
                const auto value = core_value(item(3));
                run_callback_handle(
                    [&](auto &pinned) { pinned.set(instance, property, key, value); });
            } else if (op == "move_map_entry") {
                const auto value = core_value(item(3));
                run_callback_handle(
                    [&](auto &pinned) { pinned.move_map_entry(instance, property, key, value); });
            } else {
                run_callback_handle(
                    [&](auto &pinned) { pinned.remove(instance, property, key); });
            }
            Py_RETURN_NONE;
        }
        if (op == "keys") {
            const auto instance = id(0);
            const auto property = text(1);
            return core_list(run_callback_handle(
                                 [&](const auto &pinned) { return pinned.keys(instance, property); }),
                             [](const auto &key) { return model_key(key); });
        }
        if (op == "definitions") {
            const auto concept_id = id(0);
            const auto own = item(1) == Py_True;
            return core_list(
                model_run(*owner,
                          [&] {
                              return own ? handle().own_property_definitions(concept_id)
                                         : handle().all_property_definitions(concept_id);
                          }),
                core_definition);
        }
        if (op == "property_definition") {
            const auto concept_id = id(0);
            const auto property = text(1);
            const auto definition = model_run(
                *owner, [&] { return handle().property_definition(concept_id, property); });
            return definition ? core_definition(*definition) : Py_NewRef(Py_None);
        }
        if (op == "instance_reading") {
            const auto instance = id(0);
            const auto property = text(1);
            return core_property_reading(run_callback_handle(
                [&](const auto &pinned) { return pinned.reading(instance, property); }));
        }
        if (op == "define_property") {
            const auto concept_id = id(0);
            const auto name = text(1);
            const auto type = c::parse_type(text(2));
            const auto required = item(3) == Py_True;
            const auto default_value =
                item(4) == Py_None ? std::nullopt : std::optional(core_value(item(4)));
            const auto validator =
                item(5) == Py_None ? std::nullopt : std::optional(text(5));
            const auto property_id = model_run(*owner, [&] {
                for (const auto &existing : handle().own_property_definitions(concept_id)) {
                    if (existing.name == name) {
                        core_redefine_property(handle(), existing, type, required, default_value,
                                               validator);
                        return existing.definition;
                    }
                }
                std::vector<c::InitialProperty> initial{
                    {"property_type", c::Key::none(),
                     c::Value::string(std::string(c::type_name(type)))},
                    {"required", c::Key::none(), c::Value::boolean(required)}};
                if (default_value) {
                    initial.push_back({"default", c::Key::none(), *default_value});
                }
                if (validator) {
                    initial.push_back({"validator", c::Key::none(), c::Value::string(*validator)});
                }
                return handle().create_property_definition(concept_id, name, initial);
            });
            return model_text(property_id.text());
        }
        if (op == "use_property") {
            const auto concept_id = id(0);
            const auto property_id = id(1);
            model_run(*owner, [&] {
                auto &target = handle();
                if (!core_has_pending_writer(target)) {
                    // Engine checks write admission before rejecting an empty property name.
                    // This call cannot stage an edit.
                    target.remove(concept_id, "");
                }
                if (target.concept_of(concept_id) != c::builtins::concept_id) {
                    throw c::ValueError(c::ValueFault::wrong_value_kind);
                }
                try {
                    if (target.concept_of(property_id) != c::builtins::property_id) {
                        throw c::ValueError(c::ValueFault::wrong_reference_target);
                    }
                } catch (const c::KeyError &error) {
                    if (error.reason() != c::KeyFault::unknown_instance) {
                        throw;
                    }
                    throw c::ValueError(c::ValueFault::wrong_reference_target);
                }
                const auto name = target.try_get(property_id, "name");
                const auto type = target.try_get(property_id, "property_type");
                const auto required = target.try_get(property_id, "required");
                if (!name || !name->is_string() || name->as_string().empty() || !type ||
                    !type->is_string() || !required || !required->is_boolean()) {
                    throw c::ValueError(c::ValueFault::wrong_value_kind);
                }
                static_cast<void>(c::parse_type(type->as_string()));
                target.set(concept_id, "properties", c::Key::text(name->as_string()),
                           c::Value::reference(property_id));
            });
            Py_RETURN_NONE;
        }
        if (op == "try_get_store" || op == "set_store") {
            const auto property = text(0);
            const auto key = model_key(item(1));
            if (op == "try_get_store") {
                return core_optional(
                    model_run(*owner, [&] { return handle().try_get_store(property, key); }));
            }
            const auto value = core_value(item(2));
            model_run(*owner, [&] { handle().set_store(property, key, value); });
            Py_RETURN_NONE;
        }
        if (op == "instances_of" || op == "find") {
            const auto concept_id = id(0);
            if (op == "instances_of") {
                return core_wrap_cursor(
                    *owner, run_callback_handle(
                                [&](const auto &pinned) { return pinned.instances_of(concept_id); }),
                    database);
            }
            const auto condition = core_condition(item(1));
            auto order = core_query_order(item(2));
            return core_wrap_cursor(
                *owner, run_callback_handle(
                            [&](const auto &pinned) {
                                return pinned.find(concept_id, condition, std::move(order));
                            }),
                database);
        }
        if (op == "begin_fixed_read_scope") {
            if (c::in_migration_callback()) {
                Py_RETURN_NONE;
            }
            std::optional<c::ViewIdentity> view;
            try {
                ReleasedGil released;
                const CommittedReadLease lease(*owner, *bound);
                core_require_callback_free(lease.snapshot());
                view = lease.snapshot().view_identity();
            } catch (const CommittedReadRequiresFixedView &) {
                Py_RETURN_NONE;
            } catch (const CommittedReadRequiresSerialization &) {
                Py_RETURN_NONE;
            }
            return core_token(*view, CoreReadingMode::transient);
        }
        if (op == "read_committed_page") {
            c::require_outside_migration_callback();
            const auto concept_id = id(0);
            const auto condition = core_condition(item(1));
            auto order = core_query_order(item(2));
            auto *field_names = item(3);
            if (!PyTuple_Check(field_names)) {
                throw std::invalid_argument("committed read fields must be a tuple");
            }
            std::vector<std::string> fields;
            fields.reserve(static_cast<std::size_t>(PyTuple_Size(field_names)));
            for (Py_ssize_t index = 0; index < PyTuple_Size(field_names); ++index) {
                fields.push_back(model_text(core_item(field_names, index)));
                c::require_property_name(fields.back());
            }
            const auto after = item(4) == Py_None ? std::nullopt : std::optional(id(4));
            const auto limit = PyLong_AsSize_t(item(5));
            if (PyErr_Occurred()) {
                throw PythonFailure{};
            }
            auto *descending = item(6);
            const bool descending_identity = descending == Py_True;
            if (limit == 0 || limit > 50 || !PyBool_Check(descending) ||
                (descending_identity && order.empty())) {
                throw std::invalid_argument("invalid committed read options");
            }
            CoreCommittedPage page;
            {
                ReleasedGil released;
                const CommittedReadLease lease(*owner, *bound);
                page = core_read_committed_page(lease.snapshot(), concept_id, condition,
                                                std::move(order), fields, after, limit,
                                                descending_identity);
            }
            return core_committed_page(page, fields);
        }
        if (op == "graph_track" || op == "graph_advance") {
            const auto selection = graph_selection(item(0));
            const auto parameters = graph_parameters(item(1));
            const auto database_id = model_run(*owner, [&] { return handle().database_uuid(); });
            if (op == "graph_track") {
                return graph_tracked(database_id, run_callback_handle([&](const auto &pinned) {
                    return g::evaluate_tracked(pinned, selection, parameters);
                }));
            }
            const auto &state = graph_state(item(2), database_id);
            return graph_advance(database_id, run_callback_handle([&](const auto &pinned) {
                return g::advance(pinned, selection, parameters, state.tracked);
            }));
        }
        if (op == "cursor_next") {
            auto *cursor =
                static_cast<CoreCursor *>(PyCapsule_GetPointer(item(0), core_cursor_tag));
            if (!cursor) {
                return nullptr;
            }
            if (cursor->owner != owner) {
                throw std::invalid_argument("cursor belongs to another native session");
            }
            const bool share_metadata = PyTuple_Size(args) > 1;
            const bool have_common = share_metadata && item(1) == Py_True;
            const auto row = model_run_with_callbacks(
                *owner, [&] { return cursor->payload->get(); },
                [&](const auto &pinned) { return pinned->next(share_metadata, have_common); });
            if (!row) {
                Py_RETURN_NONE;
            }
            if (const auto *compact = std::get_if<CoreCompactRow>(&row->metadata)) {
                return Py_BuildValue("(ssOO)", compact->instance.text().c_str(),
                                     compact->concept_id.text().c_str(),
                                     compact->available ? Py_True : Py_False,
                                     compact->migration_aware ? Py_True : Py_False);
            }
            return core_metadata(std::get<CoreMetadata>(row->metadata), row->shared_capture);
        }
        if (op == "read_record") {
            const auto instance = id(0);
            const auto record = run_callback_handle(
                [&](const auto &pinned) { return read_model_record(pinned, instance); });
            return render_model_record(record, [](const auto &value) { return core_value(value); });
        }
        if (op == "describe_instance") {
            const auto instance = id(0);
            return core_metadata(model_run(*owner, [&] {
                return core_describe(c::detail::ReadCapture::from(handle()), instance);
            }));
        }
        if (op == "schema") {
            const auto concept_id = id(0);
            const auto captured = model_run(*owner, [&] {
                const auto visible = c::detail::ReadCapture::from(handle());
                const auto schema = c::detail::ReadCapture::schema(visible, concept_id);
                static_cast<void>(schema.concept_of(concept_id));
                return std::pair{schema.version(), core_schema(schema, concept_id)};
            });
            PyOwner result(PyDict_New());
            if (!result.get()) {
                throw PythonFailure{};
            }
            core_field(result.get(), "version", core_version(captured.first));
            core_field(result.get(), "descriptors", core_descriptors(captured.second));
            return result.release();
        }
        if (op == "reading") {
            const auto instance = id(0);
            const auto property = text(1);
            const auto key = model_key(item(2));
            auto *cached = item(3);
            const auto entries = item(4) == Py_True;
            const auto state =
                item(5) == Py_True ? c::SnapshotState::committed : c::SnapshotState::visible;
            const auto ordered = item(6) == Py_True;
            struct Capture {
                c::Handle snapshot;
                c::ViewIdentity identity;
                CoreReadingMode mode;
            };
            const auto captured = model_run(*owner, [&] {
                const auto &receiver = handle();
                const auto mode = core_reading_mode(receiver, state, owner->read_only);
                auto snapshot = c::detail::ReadCapture::from(receiver, state);
                const auto identity = snapshot.view_identity();
                return Capture{std::move(snapshot), identity, mode};
            });
            PyOwner token(core_token(captured.identity, captured.mode));
            if (!token.get()) {
                throw PythonFailure{};
            }
            if (cached != Py_None) {
                const auto equal = PyObject_RichCompareBool(cached, token.get(), Py_EQ);
                if (equal < 0) {
                    throw PythonFailure{};
                }
                if (equal != 0) {
                    Py_RETURN_NONE;
                }
            }
            const auto metadata =
                model_run(*owner, [&] { return core_describe(captured.snapshot, instance); });

            struct Reading {
                c::PropertyDefinition definition;
                std::optional<c::Value> value;
                std::vector<std::pair<c::Key, c::Value>> entries;
                std::optional<CoreMetadata> reference;
                std::vector<std::pair<c::Key, CoreMetadata>> references;
                bool cacheable = true;
            };

            const auto reading = model_run_with_callbacks(
                *owner, [&] { return captured.snapshot; }, [&](const auto &snapshot) {
                    const auto definition =
                        snapshot.property_definition(snapshot.concept_of(instance), property);
                    if (!definition) {
                        throw c::KeyError(c::KeyFault::unknown_property);
                    }
                    Reading result{
                        *definition, snapshot.try_get(instance, property, key), {}, {}, {}};
                    const auto describe_reference =
                        [&](const c::Value &value) -> std::optional<CoreMetadata> {
                        if (value.is_reference() && !value.is_null_reference()) {
                            return core_describe(snapshot, *value.as_reference());
                        }
                        return std::nullopt;
                    };
                    if (result.value) {
                        result.reference = describe_reference(*result.value);
                    } else if (definition->default_value) {
                        result.reference = describe_reference(*definition->default_value);
                    }
                    if (entries) {
                        const auto keys = ordered ? snapshot.ordered_map_keys(instance, property)
                                                  : snapshot.keys(instance, property);
                        for (const auto &entry_key : keys) {
                            if (entry_key.is_none()) {
                                continue;
                            }
                            if (const auto value = snapshot.try_get(instance, property, entry_key)) {
                                result.entries.emplace_back(entry_key, *value);
                                if (const auto reference = describe_reference(*value)) {
                                    result.references.emplace_back(entry_key, *reference);
                                }
                            }
                        }
                    }
                    // An idle capture can recur after rolling back a conversion it opened.
                    if (captured.mode == CoreReadingMode::live && metadata.migration_aware &&
                        !captured.identity.transaction_uuid) {
                        result.cacheable = !handle().transaction_info();
                    }
                    return result;
                });
            PyOwner result(PyDict_New());
            if (!result.get()) {
                throw PythonFailure{};
            }
            core_field(result.get(), "metadata", core_metadata(metadata));
            core_field(result.get(), "definition", core_definition(reading.definition));
            core_field(result.get(), "value", core_optional(reading.value));
            core_field(result.get(), "token", reading.cacheable ? token.release() : Py_NewRef(Py_None));
            // An ordinary fixed scalar read can later be reused without a materialization.
            const auto &definition = reading.definition;
            if (state == c::SnapshotState::visible &&
                captured.mode == CoreReadingMode::transient && reading.cacheable &&
                !captured.identity.pending_revision && !captured.identity.transaction_uuid &&
                !metadata.migration_aware && !c::in_migration_callback() &&
                key.is_none() && !entries && !ordered &&
                (!definition.shape || *definition.shape == "scalar") &&
                definition.type != c::PropertyType::concept_instance &&
                definition.type != c::PropertyType::unknown && !definition.target_concept &&
                (!definition.default_value || !definition.default_value->is_reference()) &&
                (!reading.value || !reading.value->is_reference())) {
                core_field(result.get(), "fixed_read", Py_NewRef(Py_True));
            }
            core_field(result.get(), "reference",
                       reading.reference ? core_metadata(*reading.reference) : Py_NewRef(Py_None));
            core_field(result.get(), "entries",
                       entries ? core_list(reading.entries,
                                           [](const auto &entry) {
                                               PyOwner key_object(model_key(entry.first));
                                               PyOwner value(core_value(entry.second));
                                               return Py_BuildValue("(OO)", key_object.get(),
                                                                    value.get());
                                           })
                               : Py_NewRef(Py_None));
            core_field(result.get(), "references",
                       entries ? core_list(reading.references,
                                           [](const auto &entry) {
                                               PyOwner key_object(model_key(entry.first));
                                               PyOwner metadata(core_metadata(entry.second));
                                               return Py_BuildValue("(OO)", key_object.get(),
                                                                    metadata.get());
                                           })
                               : PyList_New(0));
            return result.release();
        }
        if (op == "audit_structure") {
            PyOwner requested(PySequence_Fast(item(0), "scope must be a sequence of handle IDs"));
            if (!requested.get()) {
                throw PythonFailure{};
            }
            std::vector<c::Uuid> scope;
            for (Py_ssize_t i = 0; i < fast_sequence_size(requested.get()); ++i) {
                scope.push_back(c::Uuid::parse(model_text(fast_sequence_item(requested.get(), i))));
            }
            const auto audit =
                model_run(*owner, [&] { return owner->storage->audit_structural_bindings(scope); });
            const auto identity = [](const c::Uuid &id) { return model_text(id.text()); };
            PyOwner result(PyDict_New());
            core_field(result.get(), "scope", core_list(audit.scope, identity));
            core_field(result.get(), "missing", core_list(audit.missing, identity));
            core_field(result.get(), "complete", PyBool_FromLong(audit.missing.empty()));
            core_field(result.get(), "captures", core_list(audit.captures, [](const auto &version) {
                           return model_text(version.to_text());
                       }));
            core_field(result.get(), "conflicts",
                       core_list(audit.conflicts, [&](const auto &conflict) {
                           PyOwner row(PyDict_New());
                           core_field(row.get(), "receiver", identity(conflict.receiver));
                           core_field(row.get(), "ancestor", identity(conflict.ancestor));
                           core_field(row.get(), "concept_id", identity(conflict.concept_id));
                           core_field(row.get(), "property", model_text(conflict.property));
                           core_field(row.get(), "receiver_definition",
                                      identity(conflict.receiver_definition));
                           core_field(row.get(), "ancestor_definition",
                                      identity(conflict.ancestor_definition));
                           return row.release();
                       }));
            return result.release();
        }
        if (op == "ancestor") {
            if (PyUnicode_Check(item(0))) {
                const auto selected = id(0);
                return wrap_handle(*owner,
                                   model_run(*owner, [&] { return handle().ancestor(selected); }),
                                   database);
            }
            PyOwner sequence(PySequence_Fast(item(0), "branch path must be a sequence"));
            if (!sequence.get()) {
                throw PythonFailure{};
            }
            std::vector<c::Uuid> path;
            for (Py_ssize_t i = 0; i < fast_sequence_size(sequence.get()); ++i) {
                path.push_back(c::Uuid::parse(model_text(fast_sequence_item(sequence.get(), i))));
            }
            return wrap_handle(*owner, model_run(*owner, [&] { return handle().ancestor(path); }),
                               database);
        }
        if (op == "get_parent_ids") {
            const auto version = model_run(*owner, [&] { return handle().version(); });
            return core_list(version.graph().nodes.back().links, [&](const auto &link) {
                return model_text(
                    version.layer(static_cast<std::size_t>(link.target)).handle.text());
            });
        }
        if (op == "create_handle") {
            PyOwner links(PySequence_Fast(item(0), "links must be a sequence"));
            if (!links.get()) {
                throw PythonFailure{};
            }
            std::vector<std::pair<BoundHandle *, c::HandleMode>> requested;
            for (Py_ssize_t i = 0; i < fast_sequence_size(links.get()); ++i) {
                auto *row = fast_sequence_item(links.get(), i);
                auto *parent =
                    static_cast<BoundHandle *>(PyCapsule_GetPointer(core_item(row, 0), handle_tag));
                if (!parent) {
                    throw PythonFailure{};
                }
                if (parent->owner != owner) {
                    reason_error("NotAcceptable", "foreign_parent");
                    return nullptr;
                }
                const auto mode = model_text(core_item(row, 1));
                if (mode != "overlay" && mode != "cow") {
                    reason_error("NotAcceptable", "invalid_mode");
                    return nullptr;
                }
                requested.emplace_back(parent, mode == "overlay" ? c::HandleMode::overlay
                                                                 : c::HandleMode::cow);
            }
            const gyldan::base::TreeLayout layout{PyLong_AsUnsignedLongLong(item(1)),
                                                  PyLong_AsUnsignedLongLong(item(2))};
            if (PyErr_Occurred()) {
                throw PythonFailure{};
            }
            return wrap_handle(
                *owner,
                model_run(*owner,
                          [&] {
                              std::vector<std::pair<c::Handle, c::HandleMode>> parents;
                              for (const auto &[bound_parent, mode] : requested) {
                                  parents.emplace_back(bound_parent->payload->get(), mode);
                              }
                              return handle().create_handle(parents, layout);
                          }),
                database);
        }
        if (op == "child_by_id") {
            const auto child = id(0);
            return wrap_handle(
                *owner, model_run(*owner, [&] { return handle().child_by_id(child); }), database);
        }
        if (op == "children") {
            return core_list(
                model_run(*owner, [&] { return handle().children(); }),
                [&](const auto &child) { return wrap_handle(*owner, child, database); });
        }
        if (op == "merge_to_parent") {
            std::optional<c::Handle> destination;
            if (item(1) != Py_None) {
                auto *bound_parent =
                    static_cast<BoundHandle *>(PyCapsule_GetPointer(item(1), handle_tag));
                if (!bound_parent) {
                    throw PythonFailure{};
                }
                if (bound_parent->owner != owner) {
                    reason_error("NotAcceptable", "foreign_parent");
                    return nullptr;
                }
                destination = model_run(*owner, [&] { return bound_parent->payload->get(); });
            }
            const auto all = item(0) == Py_None;
            const auto selection = all ? std::vector<c::PropertyRef>{} : core_selection(item(0));
            const auto change = run_callback_handle([&](auto &pinned) {
                if (destination) {
                    return all ? pinned.merge_all_to_parent(*destination)
                               : pinned.merge_to_parent(selection, *destination);
                }
                return all ? pinned.merge_all_to_parent() : pinned.merge_to_parent(selection);
            });
            return PyLong_FromUnsignedLongLong(c::NumericCodec::to_external(change));
        }
        if (op == "last_change") {
            const auto instance = id(0);
            return core_layer(model_run(*owner, [&] { return handle().last_change(instance); }));
        }
        if (op == "change_before") {
            const auto instance = id(0);
            const auto before = core_layer(item(1));
            const auto change =
                model_run(*owner, [&] { return handle().change_before(instance, before); });
            return change ? core_layer(*change) : Py_NewRef(Py_None);
        }
        if (op == "previous_transaction" || op == "next_transaction") {
            const auto coordinate = core_change(item(0));
            const auto change = model_run(*owner, [&] {
                return op == "previous_transaction" ? handle().previous_transaction(coordinate)
                                                    : handle().next_transaction(coordinate);
            });
            return change ? core_layer(*change) : Py_NewRef(Py_None);
        }
        if (op == "changes_touching") {
            const auto selection = core_selection(item(0));
            return core_list(
                model_run(*owner, [&] { return handle().changes_touching(selection); }),
                [](const auto &change) { return core_layer(change); });
        }
        if (op == "last_property_change") {
            const auto property = core_property_ref(item(0));
            const auto selected = item(1) != Py_None ? std::optional(id(1)) : std::nullopt;
            const auto change = model_run(*owner, [&]() -> std::optional<c::LayerChange> {
                const auto source = core_history_source(handle(), selected);
                const auto layer = source.uuid();
                auto cursor = source.property_history(property);
                if (auto entry = cursor.current()) {
                    do {
                        if (entry->source.handle == layer) {
                            return entry->source;
                        }
                        if (!cursor.previous()) {
                            break;
                        }
                        entry = cursor.current();
                    } while (entry);
                }
                return std::nullopt;
            });
            return change ? core_layer(*change) : Py_NewRef(Py_None);
        }
        if (op == "iterator_for") {
            const auto selection = core_selection(item(0));
            const auto selected = item(1) != Py_None ? std::optional(id(1)) : std::nullopt;
            const auto snapshots = model_run(*owner, [&] {
                const auto source = core_history_source(handle(), selected);
                const auto layer = source.uuid();
                auto changes = source.changes_touching(selection);
                std::ranges::sort(changes, {}, &c::LayerChange::change);
                std::vector<c::Handle> result;
                std::optional<c::LayerChange> previous;
                for (const auto &change : changes) {
                    if (change.handle == layer && (!previous || *previous != change)) {
                        result.push_back(source.at(change.change));
                        previous = change;
                    }
                }
                return result;
            });
            return core_list(snapshots, [&](const auto &snapshot) {
                return wrap_handle(*owner, snapshot, database);
            });
        }
        if (op == "changed_properties") {
            const auto coordinate = core_layer(item(0));
            return core_list(
                model_run(*owner, [&] { return handle().changed_properties(coordinate); }),
                [](const auto &property) { return core_property_ref(property); });
        }
        if (op == "created_instances") {
            const auto coordinate = core_layer(item(0));
            return core_list(
                model_run(*owner, [&] { return handle().created_instances(coordinate); }),
                [](const auto &instance) { return model_text(instance.text()); });
        }
        if (op == "history" || op == "property_history") {
            const auto instance = op == "history" ? id(0) : core_property_ref(item(0)).instance;
            const auto property =
                op == "property_history" ? std::optional(core_property_ref(item(0))) : std::nullopt;
            const auto selected =
                PyTuple_Size(args) > 1 && item(1) != Py_None ? std::optional(id(1)) : std::nullopt;

            struct CapturedHistory {
                c::HistoryEntry entry;
                c::Handle handle;
            };

            const auto rows = model_run(*owner, [&] {
                const auto source = core_history_source(handle(), selected);
                const auto layer = source.uuid();
                auto cursor = property ? source.property_history(*property)
                                       : source.instance_history(instance);
                std::vector<CapturedHistory> result;
                const auto capture = [&](const c::HistoryEntry &entry) {
                    return CapturedHistory{
                        entry, source.ancestor(entry.source.handle).at(entry.source.change)};
                };
                if (auto entry = cursor.current()) {
                    if (entry->source.handle == layer) {
                        result.push_back(capture(*entry));
                    }
                    while (cursor.previous()) {
                        entry = cursor.current();
                        if (entry->source.handle == layer) {
                            result.push_back(capture(*entry));
                        }
                    }
                }
                std::ranges::reverse(result);
                return result;
            });
            return core_list(rows, [&](const auto &row) {
                PyOwner coordinate(core_layer(row.entry.source));
                PyOwner snapshot(core_wrap_history(*owner, row.entry.state, database));
                PyOwner captured_handle(wrap_handle(*owner, row.handle, database));
                const auto concept_id =
                    model_run(*owner, [&] { return row.entry.state.concept_uuid(); });
                return Py_BuildValue("(OOsO)", coordinate.get(), snapshot.get(),
                                     concept_id.text().c_str(), captured_handle.get());
            });
        }
        if (op == "history_get" || op == "history_keys" || op == "history_reading") {
            auto *snapshot =
                static_cast<CoreHistory *>(PyCapsule_GetPointer(item(0), core_history_tag));
            if (!snapshot) {
                return nullptr;
            }
            if (snapshot->owner != owner) {
                throw std::invalid_argument("history belongs to another native session");
            }
            const auto property = text(1);
            if (op == "history_reading") {
                const auto reading =
                    model_run(*owner, [&] { return snapshot->payload->get().reading(property); });
                return core_property_reading(reading);
            }
            if (op == "history_keys") {
                return core_list(
                    model_run(*owner, [&] { return snapshot->payload->get().keys(property); }),
                    [](const auto &key) { return model_key(key); });
            }
            const auto key = model_key(item(2));
            return core_optional(
                model_run(*owner, [&] { return snapshot->payload->get().try_get(property, key); }));
        }
        throw std::invalid_argument("unknown Core provider operation");
    } catch (const PythonFailure &) {
        return nullptr;
    } catch (const CommittedReadRequiresSerialization &) {
        reason_error("NotAllowed", "committed_read_requires_serialization");
        return nullptr;
    } catch (...) {
        translate();
        return nullptr;
    }
}
