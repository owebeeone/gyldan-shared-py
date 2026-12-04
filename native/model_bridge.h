// Included inside module.cpp's private namespace, after the connection helpers.
namespace c = gyldan::core;
constexpr const char *handle_tag = "gyldan.shared.handle.v1";

struct BoundHandle {
    Connection *owner;
    std::shared_ptr<NativePayload<c::Handle>> payload;
    PyObject *database = nullptr;

    ~BoundHandle() {
        {
            ReleasedGil released;
            payload.reset();
        }
        Py_XDECREF(database);
    }
};

struct PythonFailure {};

#include "integer_boundary.h"

std::string model_text(PyObject *object) {
    Py_ssize_t size = 0;
    const auto *text = PyUnicode_AsUTF8AndSize(object, &size);
    if (!text) {
        throw PythonFailure{};
    }
    return std::string(text, static_cast<std::size_t>(size));
}

PyObject *model_text(const std::string &text) {
    return PyUnicode_DecodeUTF8(text.data(), static_cast<Py_ssize_t>(text.size()), "strict");
}

gyldan::base::Bytes model_bytes(PyObject *object) {
    char *data = nullptr;
    Py_ssize_t size = 0;
    if (PyBytes_AsStringAndSize(object, &data, &size) < 0) {
        throw PythonFailure{};
    }
    const auto *first = reinterpret_cast<const std::uint8_t *>(data);
    return {first, first + size};
}

PyObject *model_bytes(gyldan::base::ByteView bytes) {
    return PyBytes_FromStringAndSize(reinterpret_cast<const char *>(bytes.data()),
                                     static_cast<Py_ssize_t>(bytes.size()));
}

c::Value model_value(PyObject *object) {
    if (object == Py_None) {
        return c::Value::null();
    }
    if (PyBool_Check(object)) {
        return c::Value::boolean(object == Py_True);
    }
    if (PyUnicode_Check(object)) {
        return c::Value::string(model_text(object));
    }
    if (PyBytes_Check(object)) {
        return c::Value::bytes(model_bytes(object));
    }
    if (PyLong_Check(object)) {
        const auto number = PyLong_AsLongLong(object);
        if (PyErr_Occurred()) {
            throw PythonFailure{};
        }
        return c::Value::integer(c::NumericCodec::integer(number));
    }
    if (PyFloat_Check(object)) {
        return c::Value::real(PyFloat_AsDouble(object));
    }
    if (PyDict_Check(object) && PyDict_Size(object) == 1) {
        if (auto *ref = PyDict_GetItemString(object, "$ref")) {
            return ref == Py_None ? c::Value::null_reference()
                                  : c::Value::reference(c::Uuid::parse(model_text(ref)));
        }
        if (auto *big = PyDict_GetItemString(object, "$bigint")) {
            return c::Value::bigint(c::BigInt::parse(model_text(big)));
        }
    }
    throw std::invalid_argument("expected a scalar, {$ref: UUID/null}, or {$bigint: decimal text}");
}

PyObject *model_value(const c::Value &value) {
    switch (value.kind()) {
    case c::ValueKind::null:
        return Py_NewRef(Py_None);
    case c::ValueKind::text:
        return model_text(value.as_string());
    case c::ValueKind::bytes:
        return model_bytes(value.as_bytes());
    case c::ValueKind::integer:
        return PyLong_FromLongLong(c::NumericCodec::to_external(value.as_integer()));
    case c::ValueKind::real:
        return PyFloat_FromDouble(value.as_real());
    case c::ValueKind::boolean:
        return PyBool_FromLong(value.as_boolean());
    case c::ValueKind::bigint:
        return Py_BuildValue("{ss}", "$bigint", value.as_bigint().to_string().c_str());
    case c::ValueKind::reference:
        if (value.is_null_reference()) {
            return Py_BuildValue("{sO}", "$ref", Py_None);
        }
        return Py_BuildValue("{ss}", "$ref", value.as_reference()->text().c_str());
    }
    throw std::invalid_argument("unknown value kind");
}

c::Key model_key(PyObject *object) {
    if (object == Py_None) {
        return c::Key::none();
    }
    if (PyUnicode_Check(object)) {
        return c::Key::text(model_text(object));
    }
    if (PyBool_Check(object)) {
        return c::Key::flag(object == Py_True);
    }
    if (PyLong_Check(object)) {
        return c::Key::integer(model_integer(object));
    }
    if (PyFloat_Check(object)) {
        return c::Key::real(PyFloat_AsDouble(object));
    }
    throw std::invalid_argument("unsupported property key");
}

PyObject *model_key(const c::Key &key) {
    switch (key.kind()) {
    case c::KeyKind::none:
        return Py_NewRef(Py_None);
    case c::KeyKind::text:
        return model_text(key.as_text());
    case c::KeyKind::boolean:
        return PyBool_FromLong(key.as_flag());
    case c::KeyKind::real:
        return PyFloat_FromDouble(key.as_real());
    case c::KeyKind::integer: {
        return model_integer(key.as_integer());
    }
    }
    throw std::invalid_argument("unknown key kind");
}

template <class Function> auto model_run(Connection &owner, Function &&action) {
    ReleasedGil released;
    std::lock_guard held(owner.mutex);
    if (!owner.storage) {
        throw c::StateError(c::StateFault::closed_handle);
    }
    return action();
}

struct DeferredPythonDecref {
    PyObject *object;
    std::unique_ptr<DeferredPythonDecref> next;
};

class ModelCallbackCall {
    inline static thread_local ModelCallbackCall *current_ = nullptr;
    ModelCallbackCall *const prior_;
    std::unique_ptr<DeferredPythonDecref> deferred_;

  public:
    Connection &owner;
    std::unique_lock<std::mutex> &held;

    ModelCallbackCall(Connection &connection, std::unique_lock<std::mutex> &lock)
        : prior_(std::exchange(current_, this)), owner(connection), held(lock) {}

    ModelCallbackCall(const ModelCallbackCall &) = delete;
    ModelCallbackCall &operator=(const ModelCallbackCall &) = delete;

    ~ModelCallbackCall() {
        current_ = prior_;
        if (held.owns_lock()) {
            held.unlock();
        }
        if (deferred_) {
            const c::MigrationCallbackScope callback;
            const AcquiredGil gil;
            while (deferred_) {
                auto reference = std::move(deferred_);
                deferred_ = std::move(reference->next);
                Py_DECREF(reference->object);
            }
        }
    }

    static ModelCallbackCall *locked() {
        return current_ && current_->held.owns_lock() ? current_ : nullptr;
    }

    void defer_decref(std::unique_ptr<DeferredPythonDecref> reference) noexcept {
        reference->next = std::move(deferred_);
        deferred_ = std::move(reference);
    }

    void restore_lock() {
        held.lock();
        owner.storage_released.wait(held, [&] { return !owner.releasing_storage; });
    }
};

// Native work retains normal connection serialization. User Python can read
// the same or another connection while this operation is parked. If close
// ran, finish its writer withdrawal before unwinding the parked operation.
class ModelCallbackPause {
    ModelCallbackCall *call_ = ModelCallbackCall::locked();

  public:
    ModelCallbackPause() {
        if (call_) {
            call_->held.unlock();
        }
    }
    ModelCallbackPause(const ModelCallbackPause &) = delete;
    ModelCallbackPause &operator=(const ModelCallbackPause &) = delete;

    ~ModelCallbackPause() {
        if (call_) {
            call_->restore_lock();
        }
    }

    void resume() {
        if (auto *call = std::exchange(call_, nullptr)) {
            call->restore_lock();
            if (!call->owner.storage) {
                throw c::StateError(c::StateFault::closed_handle);
            }
        }
    }
};

template <class Capture, class Operation>
auto model_run_with_callbacks(Connection &owner, Capture capture, Operation operation) {
    ReleasedGil released;
    // The captured provider must be destroyed after the mutex is unlocked.
    std::optional<std::remove_cvref_t<decltype(capture())>> pinned;
    std::unique_lock held(owner.mutex);
    if (!owner.storage) {
        throw c::StateError(c::StateFault::closed_handle);
    }
    pinned.emplace(capture());
    ModelCallbackCall callback(owner, held);
    return operation(*pinned);
}

void destroy_handle(PyObject *capsule) {
    auto *handle = static_cast<BoundHandle *>(PyCapsule_GetPointer(capsule, handle_tag));
    if (!handle) {
        PyErr_Clear();
        return;
    }
    delete handle;
}

PyObject *wrap_handle(Connection &owner, c::Handle handle, PyObject *database = nullptr) {
    auto owned = std::unique_ptr<BoundHandle>(
        new BoundHandle{&owner, native_payload(owner, std::move(handle)), Py_XNewRef(database)});
    auto *result = PyCapsule_New(owned.get(), handle_tag, destroy_handle);
    if (result) {
        static_cast<void>(owned.release());
    }
    return result;
}

struct ModelRecord {
    std::string concept_name;
    std::vector<c::InitialProperty> fields;
};

ModelRecord read_model_record(const c::Handle &handle, const c::Uuid &instance) {
    const auto view = c::detail::ReadCapture::from(handle);
    const auto concept_id = view.concept_of(instance);
    ModelRecord record{view.concept_name(concept_id), {}};
    for (const auto &definition : view.all_property_definitions(concept_id)) {
        if (auto scalar = view.try_get(instance, definition.name)) {
            record.fields.push_back({definition.name, c::Key::none(), std::move(*scalar)});
        }
        for (const auto &key : view.keys(instance, definition.name)) {
            if (key.is_none()) {
                continue;
            }
            if (auto value = view.try_get(instance, definition.name, key)) {
                record.fields.push_back({definition.name, key, std::move(*value)});
            }
        }
    }
    return record;
}

template <class RenderValue>
PyObject *render_model_record(const ModelRecord &record, RenderValue render_value) {
    PyOwner fields(PyList_New(0));
    if (!fields.get()) {
        return nullptr;
    }
    for (const auto &field : record.fields) {
        PyOwner key(model_key(field.key));
        PyOwner value(render_value(field.value));
        if (!key.get() || !value.get()) {
            return nullptr;
        }
        PyOwner row(Py_BuildValue("(sOO)", field.property.c_str(), key.get(), value.get()));
        if (!row.get() || PyList_Append(fields.get(), row.get()) < 0) {
            return nullptr;
        }
    }
    return Py_BuildValue("(sO)", record.concept_name.c_str(), fields.get());
}

PyObject *model_get_handle(PyObject *, PyObject *args) {
    PyObject *database = nullptr;
    const char *name = nullptr;
    if (!PyArg_ParseTuple(args, "Os", &database, &name)) {
        return nullptr;
    }
    auto *owner = connection(database);
    if (!owner) {
        return nullptr;
    }
    try {
        return wrap_handle(
            *owner, model_run(*owner, [&] { return owner->storage->get_handle(name); }), database);
    } catch (...) {
        translate();
        return nullptr;
    }
}

// A narrow Core bridge. All storage/model work stays in the existing C++ Engine.
PyObject *model_call(PyObject *, PyObject *args) {
    PyObject *database = nullptr;
    PyObject *capsule = nullptr;
    PyObject *arguments = nullptr;
    const char *operation = nullptr;
    int in_callback = 0;
    if (!PyArg_ParseTuple(args, "OOsO!p", &database, &capsule, &operation, &PyTuple_Type,
                          &arguments, &in_callback)) {
        return nullptr;
    }
    auto *owner = connection(database);
    auto *bound = static_cast<BoundHandle *>(PyCapsule_GetPointer(capsule, handle_tag));
    if (!owner || !bound) {
        return nullptr;
    }
    if (bound->owner != owner) {
        PyErr_SetString(PyExc_ValueError, "handle belongs to another session");
        return nullptr;
    }
    const auto handle = [&]() -> c::Handle & { return bound->payload->get(); };
    try {
        std::optional<c::MigrationCallbackScope> callback;
        if (in_callback) {
            callback.emplace();
        }
        const auto item = [&](Py_ssize_t index) {
            if (index >= PyTuple_Size(arguments)) {
                throw std::invalid_argument("missing model argument");
            }
            return PyTuple_GetItem(arguments, index);
        };
        const auto text = [&](Py_ssize_t index) { return model_text(item(index)); };
        const auto id = [&](Py_ssize_t index) { return c::Uuid::parse(text(index)); };
        const std::string_view op(operation);
        if (op == "begin" || op == "commit" || op == "rollback" ||
            op == "acknowledge_staging_failure" || op == "create" || op == "set" || op == "remove") {
            c::require_outside_migration_callback();
        }
        if (op == "version") {
            const auto view = model_run(*owner, [&] { return handle().version(); });
            PyOwner result(PyList_New(0));
            if (!result.get()) {
                return nullptr;
            }
            for (const auto &layer : view.layers()) {
                PyOwner row(Py_BuildValue(
                    "(sK)", layer.handle.text().c_str(),
                    static_cast<unsigned long long>(c::NumericCodec::to_external(layer.change))));
                if (!row.get() || PyList_Append(result.get(), row.get()) < 0) {
                    return nullptr;
                }
            }
            return result.release();
        }
        if (op == "at") {
            const auto change = PyLong_AsUnsignedLongLong(item(0));
            if (PyErr_Occurred()) {
                throw PythonFailure{};
            }
            return wrap_handle(
                *owner,
                model_run(*owner,
                          [&] {
                              return handle().at(
                                  c::NumericCodec::from_external<c::ChangeNumber>(change));
                          }),
                database);
        }
        if (op == "previous") {
            const auto before = PyLong_AsUnsignedLongLong(item(0));
            if (PyErr_Occurred()) {
                throw PythonFailure{};
            }
            const auto value = model_run(*owner, [&] {
                return handle().previous_transaction(
                    c::NumericCodec::from_external<c::ChangeNumber>(before));
            });
            if (!value) {
                Py_RETURN_NONE;
            }
            return PyLong_FromUnsignedLongLong(c::NumericCodec::to_external(value->change));
        }
        if (op == "begin" || op == "rollback" || op == "commit") {
            const auto change = model_run(*owner, [&]() -> std::uint64_t {
                if (op == "begin") {
                    handle().start_transaction();
                    return 0;
                }
                if (op == "rollback") {
                    handle().rollback();
                    return 0;
                }
                return c::NumericCodec::to_external(handle().commit());
            });
            if (op == "commit") {
                return PyLong_FromUnsignedLongLong(change);
            }
            Py_RETURN_NONE;
        }
        if (op == "acknowledge_staging_failure") {
            const auto handle_id = id(0);
            const auto attempt = id(1);
            // Check and acknowledge under the same connection lock. An intervening
            // rollback and begin must not let cleanup cancel a different attempt.
            model_run(*owner, [&] {
                auto &receiver = handle();
                const auto info = receiver.transaction_info();
                if (!info || !info->rollback_only || info->attempt != attempt ||
                    info->base.layers().front().handle != handle_id) {
                    return;
                }
                try {
                    receiver.rollback();
                } catch (const s::JournalError &error) {
                    // Acknowledgement reports the original staging failure again.
                    if (error.phase() != s::JournalErrorPhase::staging ||
                        error.result().failure != s::JournalFailure::io ||
                        !error.known_noncommit() || error.handle_uuid() != handle_id ||
                        error.attempt_uuid() != attempt) {
                        throw;
                    }
                }
            });
            Py_RETURN_NONE;
        }
        if (op == "find_concept") {
            const auto name = text(0);
            return model_text(
                model_run(*owner, [&] { return handle().find_concept(name).text(); }));
        }
        if (op == "create") {
            const auto concept_id = id(0);
            const auto name = text(1);
            PyObject *initial = item(2);
            if (!PyList_Check(initial)) {
                throw std::invalid_argument("initial properties must be a list");
            }
            std::vector<c::InitialProperty> values;
            for (Py_ssize_t i = 0; i < PyList_Size(initial); ++i) {
                auto *row = PyList_GetItem(initial, i);
                if (!PyTuple_Check(row) || PyTuple_Size(row) != 3) {
                    throw std::invalid_argument("invalid initial property");
                }
                values.push_back({model_text(PyTuple_GetItem(row, 0)),
                                  model_key(PyTuple_GetItem(row, 1)),
                                  model_value(PyTuple_GetItem(row, 2))});
            }
            return model_text(model_run(
                *owner, [&] { return handle().create_instance(concept_id, name, values).text(); }));
        }
        if (op == "set" || op == "remove") {
            const auto instance = id(0);
            const auto property = text(1);
            const auto key = model_key(item(2));
            if (op == "set") {
                const auto value = model_value(item(3));
                model_run_with_callbacks(
                    *owner, [&] { return handle(); },
                    [&](auto &pinned) { pinned.set(instance, property, key, value); });
            } else {
                model_run_with_callbacks(
                    *owner, [&] { return handle(); },
                    [&](auto &pinned) { pinned.remove(instance, property, key); });
            }
            Py_RETURN_NONE;
        }
        if (op == "instances") {
            const auto concept_id = id(0);
            const auto rows = model_run_with_callbacks(
                *owner, handle, [&](const auto &pinned) {
                    std::vector<std::string> result;
                    auto cursor = pinned.instances_of(concept_id);
                    while (const auto next = cursor.next()) {
                        result.push_back(next->instance_uuid().text());
                    }
                    return result;
                });
            PyOwner result(PyList_New(0));
            if (!result.get()) {
                return nullptr;
            }
            for (const auto &row : rows) {
                PyOwner value(model_text(row));
                if (!value.get() || PyList_Append(result.get(), value.get()) < 0) {
                    return nullptr;
                }
            }
            return result.release();
        }
        if (op == "read") {
            const auto instance = id(0);
            const auto record = model_run_with_callbacks(
                *owner, [&] { return handle(); },
                [&](const auto &pinned) { return read_model_record(pinned, instance); });
            return render_model_record(record, [](const auto &value) { return model_value(value); });
        }
        throw std::invalid_argument("unknown model operation");
    } catch (const PythonFailure &) {
        return nullptr;
    } catch (...) {
        translate();
        return nullptr;
    }
}
