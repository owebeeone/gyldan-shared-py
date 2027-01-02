#include "python_api.h"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <filesystem>
#include <iterator>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <span>
#include <string>
#include <thread>
#include <tuple>
#include <type_traits>
#include <utility>
#include <variant>
#include <vector>
#include <gyldan/core/graph.h>
#include <gyldan/core/migration.h>
#include <gyldan/engine/migration.h>
#include <gyldan/engine/schema.h>
#include <gyldan/fsmon/directory_watch.h>
#include <gyldan/shared/shared.h>
#if defined(_WIN32)
#include <process.h>
#else
#include <unistd.h>
#endif

namespace {
namespace s = gyldan::shared;
namespace f = gyldan::files;
namespace l = gyldan::log;
constexpr const char *connection_tag = "gyldan.shared.logging.connection.v1";
constexpr const char *control_tag = "gyldan.shared.logging.control.v1";

class ReleasedGil {
    PyThreadState *state_ = PyEval_SaveThread();

  public:
    ~ReleasedGil() {
        PyEval_RestoreThread(state_);
    }

    ReleasedGil(const ReleasedGil &) = delete;
    ReleasedGil &operator=(const ReleasedGil &) = delete;
    ReleasedGil() = default;
};

class AcquiredGil {
    const PyGILState_STATE state_ = PyGILState_Ensure();

  public:
    AcquiredGil() = default;
    AcquiredGil(const AcquiredGil &) = delete;
    AcquiredGil &operator=(const AcquiredGil &) = delete;
    ~AcquiredGil() {
        PyGILState_Release(state_);
    }
};

class PyOwner {
    PyObject *value_;

  public:
    explicit PyOwner(PyObject *value) : value_(value) {}

    ~PyOwner() {
        Py_XDECREF(value_);
    }

    PyOwner(const PyOwner &) = delete;
    PyOwner &operator=(const PyOwner &) = delete;

    PyOwner(PyOwner &&other) noexcept : value_(other.release()) {}

    PyOwner &operator=(PyOwner &&other) noexcept {
        if (this != &other) {
            Py_XDECREF(value_);
            value_ = other.release();
        }
        return *this;
    }

    PyObject *get() const noexcept {
        return value_;
    }

    PyObject *release() noexcept {
        return std::exchange(value_, nullptr);
    }
};

// Python errors need to cross a native call with the GIL dropped, retaining
// their traceback and any original converter cause.
struct MigrationPythonException {
    std::shared_ptr<PyObject> error;

    void restore() const {
        PyErr_SetRaisedException(Py_NewRef(error.get()));
    }
};

std::filesystem::path path_of(const char *text) {
    std::u8string utf8;
    for (const auto byte : std::string_view(text)) {
        utf8.push_back(static_cast<char8_t>(byte));
    }
    return std::filesystem::path(utf8);
}

PyObject *path_object(const std::filesystem::path &path) {
    const auto text = path.u8string();
    return PyUnicode_DecodeUTF8(reinterpret_cast<const char *>(text.data()),
                                static_cast<Py_ssize_t>(text.size()), "strict");
}

l::Level level_of(const char *name) {
    for (const auto level : {l::Level::trace, l::Level::debug, l::Level::info, l::Level::warning,
                             l::Level::error, l::Level::critical, l::Level::off}) {
        if (l::name(level) == name) {
            return level;
        }
    }
    throw std::invalid_argument("unknown logging level");
}

void reason_error(const char *kind, const char *reason, const char *message = nullptr) noexcept {
    PyObject *package = PyImport_ImportModule("gyldan_core");
    if (!package) {
        return;
    }
    PyObject *type = PyObject_GetAttrString(package, kind);
    Py_DECREF(package);
    if (!type) {
        return;
    }
    if (message) {
        PyOwner error(PyObject_CallFunction(type, "ss", reason, message));
        if (error.get()) {
            PyErr_SetObject(type, error.get());
        }
    } else {
        PyErr_SetString(type, reason);
    }
    Py_DECREF(type);
}

const char *refusal_name(s::Refusal reason) noexcept {
    switch (reason) {
    case s::Refusal::no_database:
        return "no_database";
    case s::Refusal::several_databases:
        return "multiple_databases";
    case s::Refusal::busy:
        return "busy";
    case s::Refusal::rebuilding:
        return "rebuilding";
    case s::Refusal::journal_missing:
        return "journal_missing";
    case s::Refusal::journal_damaged:
        return "journal_damaged";
    case s::Refusal::journal_invalid:
        return "journal_invalid";
    case s::Refusal::journal_mismatch:
        return "journal_mismatch";
    case s::Refusal::not_trusted:
        return "not_trusted";
    case s::Refusal::files_replaced:
        return "files_replaced";
    case s::Refusal::duplicate_file:
        return "duplicate_file";
    case s::Refusal::second_name:
        return "second_name";
    case s::Refusal::role_conflict:
        return "role_conflict";
    case s::Refusal::lineage_mismatch:
        return "lineage_mismatch";
    case s::Refusal::lineage_cycle:
        return "lineage_cycle";
    case s::Refusal::journal_upgrade_required:
        return "journal_upgrade_required";
    case s::Refusal::journal_decode_limit:
        return "journal_decode_limit";
    case s::Refusal::unsupported_format:
        return "unsupported_format";
    case s::Refusal::handle_deleted:
        return "handle_deleted";
    case s::Refusal::handle_has_children:
        return "handle_has_children";
    case s::Refusal::main_handle:
        return "main_handle";
    case s::Refusal::boot_unknown:
        return "boot_unknown";
    }
    return "native_database_refused";
}

const char *operation_name(f::IoFault operation) noexcept {
    switch (operation) {
    case f::IoFault::open_file:
        return "open_file";
    case f::IoFault::length:
        return "length";
    case f::IoFault::read:
        return "read";
    case f::IoFault::append:
        return "append";
    case f::IoFault::write_at:
        return "write_at";
    case f::IoFault::sync_file:
        return "sync_file";
    case f::IoFault::truncate:
        return "truncate";
    case f::IoFault::allocate:
        return "allocate";
    case f::IoFault::physical:
        return "physical";
    case f::IoFault::name_count:
        return "name_count";
    case f::IoFault::make_file_read_only:
        return "make_file_read_only";
    case f::IoFault::open_folder:
        return "open_folder";
    case f::IoFault::list:
        return "list";
    case f::IoFault::create_temporary:
        return "create_temporary";
    case f::IoFault::publish_name:
        return "publish_name";
    case f::IoFault::replace_name:
        return "replace_name";
    case f::IoFault::sync_folder:
        return "sync_folder";
    case f::IoFault::remove:
        return "remove";
    case f::IoFault::restore_file_guard:
        return "restore_file_guard";
    case f::IoFault::make_folder:
        return "make_folder";
    case f::IoFault::map:
        return "map";
    case f::IoFault::reserve:
        return "reserve";
    case f::IoFault::protect_mapping:
        return "protect_mapping";
    case f::IoFault::sync_mapping:
        return "sync_mapping";
    case f::IoFault::acquire_lock:
        return "acquire_lock";
    case f::IoFault::downgrade_lock:
        return "downgrade_lock";
    case f::IoFault::boot:
        return "boot";
    case f::IoFault::entropy:
        return "entropy";
    case f::IoFault::process_tracking:
        return "process_tracking";
    }
    return "native_io";
}

void translate() noexcept;
void translate_migration_failure(const gyldan::core::MigrationFailure &error) noexcept;

void expose_cleanup(PyObject *primary, const std::exception_ptr &failure) noexcept {
    if (!failure) {
        return;
    }
    try {
        std::rethrow_exception(failure);
    } catch (...) {
        translate();
    }

    PyObject *type = nullptr;
    PyObject *cleanup = nullptr;
    PyObject *traceback = nullptr;
    PyErr_Fetch(&type, &cleanup, &traceback);
    PyErr_NormalizeException(&type, &cleanup, &traceback);
    if (cleanup) {
        if (PyObject_SetAttrString(primary, "cleanup_error", cleanup) < 0) {
            PyErr_Clear();
        }
        PyObject *note = PyUnicode_FromFormat("Cleanup also failed: %S", cleanup);
        if (note) {
            PyObject *added = PyObject_CallMethod(primary, "add_note", "O", note);
            Py_XDECREF(added);
            Py_DECREF(note);
        }
    }
    // Secondary diagnostics must never replace the original journal failure.
    PyErr_Clear();
    Py_XDECREF(type);
    Py_XDECREF(cleanup);
    Py_XDECREF(traceback);
}

void translate_journal(const s::JournalError &error) noexcept {
    if (error.result().cause) {
        try {
            std::rethrow_exception(error.result().cause);
        } catch (...) {
            translate();
        }
    } else {
        PyErr_SetString(PyExc_OSError, error.what());
    }

    PyObject *cause_type = nullptr;
    PyObject *cause = nullptr;
    PyObject *traceback = nullptr;
    PyErr_Fetch(&cause_type, &cause, &traceback);
    PyErr_NormalizeException(&cause_type, &cause, &traceback);
    if (!cause_type || !cause) {
        Py_XDECREF(cause_type);
        Py_XDECREF(cause);
        Py_XDECREF(traceback);
        return;
    }
    expose_cleanup(cause, error.result().cleanup);

    const auto staging = error.phase() == s::JournalErrorPhase::staging &&
                         error.known_noncommit() && error.result().failure == s::JournalFailure::io;
    const auto unknown = error.result().durability == s::Durability::unknown;
    if ((staging || unknown) && error.handle_uuid() && error.attempt_uuid()) {
        PyObject *package = PyImport_ImportModule("gyldan_core");
        PyObject *type = package ? PyObject_GetAttrString(package, staging ? "StagingIOError"
                                                                           : "CommitOutcomeUnknown")
                                 : nullptr;
        Py_XDECREF(package);
        PyObject *wrapped = nullptr;
        if (type) {
            if (staging) {
                wrapped =
                    PyObject_CallFunction(type, "Oss", cause, error.handle_uuid()->text().c_str(),
                                          error.attempt_uuid()->text().c_str());
            } else {
                wrapped = PyObject_CallFunction(type, "sss", "outcome_unknown",
                                                error.handle_uuid()->text().c_str(),
                                                error.attempt_uuid()->text().c_str());
                if (wrapped) {
                    PyException_SetCause(wrapped, Py_NewRef(cause));
                }
            }
        }
        if (wrapped) {
            for (const auto *name :
                 {"operation", "unsupported_capability", "native_category", "cleanup_error"}) {
                PyObject *attribute = PyObject_GetAttrString(cause, name);
                if (attribute) {
                    if (PyObject_SetAttrString(wrapped, name, attribute) < 0) {
                        PyErr_Clear();
                    }
                    Py_DECREF(attribute);
                } else {
                    PyErr_Clear();
                }
            }
            PyErr_SetObject(type, wrapped);
            Py_DECREF(wrapped);
        }
        Py_XDECREF(type);
        Py_DECREF(cause_type);
        Py_DECREF(cause);
        Py_XDECREF(traceback);
        return;
    }
    PyObject *phase =
        PyUnicode_FromString(error.phase() == s::JournalErrorPhase::staging ? "staging" : "commit");
    PyObject *known_noncommit = PyBool_FromLong(error.known_noncommit());
    if (phase && known_noncommit && PyObject_SetAttrString(cause, "phase", phase) == 0 &&
        PyObject_SetAttrString(cause, "known_noncommit", known_noncommit) == 0) {
        PyErr_SetObject(cause_type, cause);
    }
    Py_XDECREF(phase);
    Py_XDECREF(known_noncommit);
    Py_DECREF(cause_type);
    Py_DECREF(cause);
    Py_XDECREF(traceback);
}

void translate() noexcept {
    try {
        throw;
    } catch (const MigrationPythonException &error) {
        error.restore();
    } catch (const gyldan::core::MigrationFailure &error) {
        translate_migration_failure(error);
    } catch (const s::JournalError &error) {
        translate_journal(error);
    } catch (const gyldan::core::CommitOutcomeUnknown &error) {
        PyObject *package = PyImport_ImportModule("gyldan_core");
        if (!package) {
            return;
        }
        PyObject *type = PyObject_GetAttrString(package, "CommitOutcomeUnknown");
        Py_DECREF(package);
        if (!type) {
            return;
        }
        PyObject *value =
            PyObject_CallFunction(type, "sss", "outcome_unknown", error.handle().text().c_str(),
                                  error.transaction().text().c_str());
        if (value) {
            PyErr_SetObject(type, value);
            Py_DECREF(value);
        }
        Py_DECREF(type);
    } catch (const gyldan::core::KeyError &error) {
        const char *reason = "missing_value";
        switch (error.reason()) {
        case gyldan::core::KeyFault::unknown_instance: {
            reason = "unknown_instance";
            break;
        }
        case gyldan::core::KeyFault::unknown_concept: {
            reason = "unknown_concept";
            break;
        }
        case gyldan::core::KeyFault::unknown_property: {
            reason = "unknown_property";
            break;
        }
        case gyldan::core::KeyFault::unknown_branch:
            reason = "unknown_branch";
            break;
        case gyldan::core::KeyFault::ambiguous_branch:
            reason = "ambiguous_branch";
            break;
        case gyldan::core::KeyFault::unknown_change: {
            reason = "unknown_change";
            break;
        }
        case gyldan::core::KeyFault::missing_value: {
            break;
        }
        }
        reason_error("NotThere", reason);
    } catch (const gyldan::core::WriterBusy &error) {
        reason_error("WriterBusy", "writer_busy", error.unit().text().c_str());
    } catch (const gyldan::core::StateError &error) {
        std::string reason(error.what());
        std::replace(reason.begin(), reason.end(), ' ', '_');
        if (error.reason() == gyldan::core::StateFault::forked_session) {
            reason = "forked_session";
        }
        if (error.reason() == gyldan::core::StateFault::invalid_cursor) {
            reason = "invalid_cursor";
        }
        if (error.reason() == gyldan::core::StateFault::missing_metadata) {
            reason = "missing_metadata";
        }
        if (error.reason() == gyldan::core::StateFault::stale_after_io_failure) {
            reason = "stale_after_io_failure";
        }
        switch (error.reason()) {
        case gyldan::core::StateFault::migration_requires_write:
            reason = "migration_requires_write";
            break;
        case gyldan::core::StateFault::migration_capture_changed:
            reason = "migration_capture_changed";
            break;
        case gyldan::core::StateFault::migration_transaction_control:
            reason = "migration_transaction_control";
            break;
        case gyldan::core::StateFault::immutable_migration_metadata:
            reason = "immutable_migration_metadata";
            break;
        case gyldan::core::StateFault::migration_token_stale:
            reason = "migration_token_stale";
            break;
        case gyldan::core::StateFault::migration_scan_incomplete:
            reason = "migration_scan_incomplete";
            break;
        default:
            break;
        }
        const char *kind = "NotAllowed";
        if (error.reason() == gyldan::core::StateFault::writer_busy) {
            kind = "WriterBusy";
        } else if (error.reason() == gyldan::core::StateFault::schema_changed) {
            kind = "SchemaChanged";
        }
        reason_error(kind, reason.c_str());
    } catch (const f::IoError &error) {
        PyObject *path = error.subject().path() ? path_object(error.subject().path()->get())
                                                : Py_NewRef(Py_None);
        if (!path) {
            return;
        }
        PyObject *value =
            PyObject_CallFunction(PyExc_OSError, "isO", error.code().value(), error.what(), path);
        Py_DECREF(path);
        if (value) {
            PyObject *operation = PyUnicode_FromString(operation_name(error.fault()));
            PyObject *unsupported =
                PyBool_FromLong(error.code() == std::errc::operation_not_supported);
            PyObject *category = PyUnicode_FromString(error.code().category().name());
            bool creation_context_set = true;
            if (const auto *late = dynamic_cast<const s::CreationSyncError *>(&error)) {
                auto *database = PyUnicode_FromString(late->database().uuid().text().c_str());
                creation_context_set =
                    database &&
                    PyObject_SetAttrString(value, "published_database_id", database) == 0;
                Py_XDECREF(database);
            }
            if (operation && unsupported && category && creation_context_set &&
                PyObject_SetAttrString(value, "operation", operation) == 0 &&
                PyObject_SetAttrString(value, "unsupported_capability", unsupported) == 0 &&
                PyObject_SetAttrString(value, "native_category", category) == 0) {
                PyErr_SetObject(PyExc_OSError, value);
            }
            Py_XDECREF(operation);
            Py_XDECREF(unsupported);
            Py_XDECREF(category);
            Py_DECREF(value);
        }
    } catch (const gyldan::core::ValueError &error) {
        std::string reason(error.what());
        std::replace(reason.begin(), reason.end(), ' ', '_');
        switch (error.reason()) {
        case gyldan::core::ValueFault::invalid_segment_size: {
            reason = "invalid_segment_size";
            break;
        }
        case gyldan::core::ValueFault::invalid_tree_layout: {
            reason = "invalid_tree_layout";
            break;
        }
        case gyldan::core::ValueFault::invalid_version: {
            reason = "invalid_version";
            break;
        }
        case gyldan::core::ValueFault::inheritance_cycle: {
            reason = "concept_cycle";
            break;
        }
        case gyldan::core::ValueFault::no_entry_key: {
            reason = "no_entry_key";
            break;
        }
        case gyldan::core::ValueFault::nan_condition_value: {
            reason = "nan_condition_value";
            break;
        }
        case gyldan::core::ValueFault::unordered_condition_range: {
            reason = "unordered_condition_range";
            break;
        }
        case gyldan::core::ValueFault::mixed_condition_bounds: {
            reason = "mixed_condition_bounds";
            break;
        }
        case gyldan::core::ValueFault::value_too_large: {
            reason = "value_too_large";
            break;
        }
        case gyldan::core::ValueFault::invalid_validator: {
            reason = "invalid_validator";
            break;
        }
        case gyldan::core::ValueFault::unsupported_validator: {
            reason = "unsupported_validator";
            break;
        }
        case gyldan::core::ValueFault::validator_failed: {
            reason = "validator_failed";
            break;
        }
        case gyldan::core::ValueFault::migration_vocabulary_conflict: {
            reason = "migration_vocabulary_conflict";
            break;
        }
        case gyldan::core::ValueFault::migration_cycle: {
            reason = "migration_cycle";
            break;
        }
        case gyldan::core::ValueFault::migration_conflict: {
            const char *message = error.what();
            reason_error("NotAcceptable", "migration_conflict",
                         std::string_view(message) == gyldan::core::detail::describe(error.reason())
                             ? nullptr
                             : message);
            return;
        }
        default: {
            break;
        }
        }
        reason_error("NotAcceptable", reason.c_str());
    } catch (const s::DatabaseRefused &error) {
        const bool explain = error.reason() == s::Refusal::journal_upgrade_required ||
                             error.reason() == s::Refusal::journal_decode_limit ||
                             error.reason() == s::Refusal::handle_has_children;
        reason_error("DatabaseRefused", refusal_name(error.reason()), explain ? error.what() : nullptr);
    } catch (const std::invalid_argument &error) {
        PyErr_SetString(PyExc_ValueError, error.what());
    } catch (const std::bad_alloc &) {
        PyErr_NoMemory();
    } catch (const std::exception &error) {
        PyErr_SetString(PyExc_RuntimeError, error.what());
    } catch (...) {
        PyErr_SetString(PyExc_RuntimeError, "unknown native logging failure");
    }
}

struct Control {
    std::shared_ptr<s::DatabaseLogging> logging;
    std::mutex mutex;
    bool stopped = false;

    explicit Control(std::shared_ptr<s::DatabaseLogging> owner) : logging(std::move(owner)) {}

    void check() const {
        if (stopped) {
            throw std::runtime_error("native database logging is closed");
        }
    }

    void shutdown() {
        std::lock_guard held(mutex);
        if (!stopped) {
            GYLDAN_LOG_INFO(logging->logger("shared"), "logging.shutdown");
            logging->disable();
            stopped = true;
        }
    }

    ~Control() {
        try {
            shutdown();
        } catch (...) {
        }
    }
};

using ControlOwner = std::shared_ptr<Control>;

class NativeResource {
  public:
    virtual ~NativeResource() = default;
    virtual void release() noexcept = 0;
};

template <class Value> class NativePayload final : public NativeResource {
    std::optional<Value> value_;

  public:
    explicit NativePayload(Value value) : value_(std::move(value)) {}

    Value &get() {
        if (!value_) {
            throw gyldan::core::StateError(gyldan::core::StateFault::closed_handle);
        }
        return *value_;
    }

    void release() noexcept override {
        value_.reset();
    }
};

struct Connection {
    std::unique_ptr<s::Storage> storage;
    ControlOwner control;
    std::string database;
    const std::vector<s::CreationWarning> creation_warnings;
    const s::ByteCount transaction_memory_bytes;
    bool read_only = false;
    const std::uint64_t identity;
    std::mutex mutex;
    std::condition_variable storage_released;
    std::condition_variable committed_reads_drained;
    bool releasing_storage = false;
    std::size_t committed_reads = 0;
    std::vector<std::weak_ptr<NativeResource>> resources;

    explicit Connection(s::OpenedDatabase opened, bool read_only_access = false)
        : storage(std::move(opened.storage)),
          control(std::make_shared<Control>(storage->logging_owner())),
          database(opened.database.uuid().text()),
          creation_warnings(std::move(opened.creation_warnings)),
          transaction_memory_bytes(storage->transaction_memory_bytes()),
          read_only(read_only_access), identity(next_identity()) {}

    static std::uint64_t next_identity() {
        static std::atomic<std::uint64_t> next{1};
        return next.fetch_add(1);
    }

    void close() {
        std::unique_ptr<s::Storage> retiring_storage;
        std::vector<std::weak_ptr<NativeResource>> retiring_resources;
        {
            std::unique_lock held(mutex);
            if (!storage || releasing_storage) {
                storage_released.wait(held, [&] { return !releasing_storage; });
                return;
            }
            control->shutdown();
            releasing_storage = true;
            committed_reads_drained.wait(held, [&] { return committed_reads == 0; });
            retiring_storage = std::move(storage);
            retiring_resources.swap(resources);
        }
        retiring_storage.reset();
        {
            std::lock_guard held(mutex);
            releasing_storage = false;
        }
        storage_released.notify_all();
        // Releasing a migration runner may call Python finalizers. Existing
        // payload operations see closed storage before this teardown begins.
        for (const auto &resource : retiring_resources) {
            if (const auto retained = resource.lock()) {
                retained->release();
            }
        }
    }

    ~Connection() {
        try {
            close();
        } catch (...) {
        }
    }
};

template <class Value>
std::shared_ptr<NativePayload<Value>> native_payload(Connection &owner, Value value) {
    ReleasedGil released;
    auto resource = std::make_shared<NativePayload<Value>>(std::move(value));
    std::lock_guard held(owner.mutex);
    if (!owner.storage) {
        throw gyldan::core::StateError(gyldan::core::StateFault::closed_handle);
    }
    std::erase_if(owner.resources, [](const auto &existing) { return existing.expired(); });
    owner.resources.emplace_back(resource);
    return resource;
}

Connection *connection(PyObject *capsule) {
    return static_cast<Connection *>(PyCapsule_GetPointer(capsule, connection_tag));
}

Control *control(PyObject *capsule) {
    auto *value = static_cast<ControlOwner *>(PyCapsule_GetPointer(capsule, control_tag));
    return value ? value->get() : nullptr;
}

void destroy_connection(PyObject *capsule) {
    auto *value = connection(capsule);
    if (!value) {
        PyErr_Clear();
        return;
    }
    ReleasedGil released;
    delete value;
}

void destroy_control(PyObject *capsule) {
    auto *value = static_cast<ControlOwner *>(PyCapsule_GetPointer(capsule, control_tag));
    if (!value) {
        PyErr_Clear();
        return;
    }
    ReleasedGil released;
    delete value;
}

std::optional<gyldan::base::TreeLayout> read_tree_layout(PyObject *object) {
    const PyOwner bplus(PyObject_GetAttrString(object, "bplus_node_size"));
    if (!bplus.get()) {
        return {};
    }
    const PyOwner radix(PyObject_GetAttrString(object, "radix_node_size"));
    if (!radix.get()) {
        return {};
    }
    const auto bplus_size = PyLong_AsUnsignedLongLong(bplus.get());
    const auto radix_size = PyLong_AsUnsignedLongLong(radix.get());
    if (PyErr_Occurred()) {
        return {};
    }
    return gyldan::base::TreeLayout{.bplus_node_size = bplus_size, .radix_node_size = radix_size};
}

bool read_transaction_memory(PyObject *object, s::ByteCount &limit) {
    if (object == Py_None) {
        return true;
    }
    if (!PyLong_Check(object) || PyBool_Check(object)) {
        PyErr_SetString(PyExc_TypeError, "transaction_memory_bytes must be a nonnegative integer");
        return false;
    }
    const auto count = PyLong_AsUnsignedLongLong(object);
    if (PyErr_Occurred()) {
        return false;
    }
    limit = s::ByteCount::bytes(count);
    return true;
}

bool read_pending_limit(PyObject *object, const char *name, std::size_t &limit) {
    if (object == Py_None) {
        return true;
    }
    if (!PyLong_Check(object) || PyBool_Check(object)) {
        PyErr_Format(PyExc_TypeError, "%s must be a positive integer", name);
        return false;
    }
    const auto count = PyLong_AsSize_t(object);
    if (PyErr_Occurred()) {
        return false;
    }
    if (!count) {
        PyErr_Format(PyExc_ValueError, "%s must be a positive integer", name);
        return false;
    }
    limit = count;
    return true;
}

bool read_decode_limit(PyObject *object, const char *name, std::uint64_t &limit) {
    if (object == Py_None) {
        return true;
    }
    if (!PyLong_Check(object) || PyBool_Check(object)) {
        PyErr_Format(PyExc_TypeError, "%s must be a positive integer", name);
        return false;
    }
    const auto count = PyLong_AsUnsignedLongLong(object);
    if (PyErr_Occurred()) {
        return false;
    }
    if (!count) {
        PyErr_Format(PyExc_ValueError, "%s must be a positive integer", name);
        return false;
    }
    limit = count;
    return true;
}

PyObject *open_database(PyObject *, PyObject *args) {
    const char *path = nullptr;
    const char *database_id = nullptr;
    const char *name = nullptr;
    const char *journal = nullptr;
    const char *level = nullptr;
    const char *directory = nullptr;
    int read_only = 0;
    int in_callback = 0;
    PyObject *default_layout = nullptr;
    PyObject *layouts = nullptr;
    PyObject *decode_items = Py_None;
    PyObject *segment_size = Py_None;
    PyObject *pending_transactions = Py_None;
    PyObject *pending_record_bytes = Py_None;
    PyObject *transaction_memory = Py_None;
    PyObject *decode_record_bytes = Py_None;
    PyObject *decode_string_bytes = Py_None;
    if (!PyArg_ParseTuple(args, "szzzpzzpOO!|OOOOOOO", &path, &database_id, &name, &journal,
                          &read_only, &level, &directory, &in_callback, &default_layout,
                          &PyDict_Type, &layouts, &decode_items, &segment_size,
                          &pending_transactions, &pending_record_bytes, &decode_record_bytes,
                          &decode_string_bytes, &transaction_memory)) {
        return nullptr;
    }
    try {
        std::optional<gyldan::core::MigrationCallbackScope> callback;
        if (in_callback) {
            callback.emplace();
        }
        if (!read_only) {
            gyldan::core::require_outside_migration_callback();
        }
        s::Options options{};
        if (!read_transaction_memory(transaction_memory, options.transaction_memory_bytes) ||
            !read_pending_limit(pending_transactions, "max_pending_transactions",
                                options.journal_pending_limits.transactions) ||
            !read_pending_limit(pending_record_bytes, "max_pending_record_bytes",
                                options.journal_pending_limits.record_bytes)) {
            return nullptr;
        }
        if (segment_size != Py_None) {
            if (!PyLong_Check(segment_size) || PyBool_Check(segment_size)) {
                PyErr_SetString(PyExc_ValueError, "segment_size must be a positive byte count");
                return nullptr;
            }
            const auto count = PyLong_AsUnsignedLongLong(segment_size);
            if (PyErr_Occurred()) {
                return nullptr;
            }
            if (!count || read_only) {
                throw gyldan::core::ValueError(gyldan::core::ValueFault::invalid_segment_size);
            }
            options.segment_size = s::ByteCount::bytes(count);
        }
        auto &decode_limits = options.replay_decode_limits;
        auto items = gyldan::core::NumericCodec::to_external(decode_limits.elements);
        auto record_bytes = gyldan::base::NumberAccess::raw(decode_limits.record_bytes);
        auto string_bytes = gyldan::base::NumberAccess::raw(decode_limits.string_bytes);
        if (!read_decode_limit(decode_items, "max_decode_items", items) ||
            !read_decode_limit(decode_record_bytes, "max_decode_record_bytes", record_bytes) ||
            !read_decode_limit(decode_string_bytes, "max_decode_string_bytes", string_bytes)) {
            return nullptr;
        }
        decode_limits.elements =
            gyldan::core::NumericCodec::from_external<gyldan::core::ElementLimit>(items);
        decode_limits.record_bytes = s::ByteCount::bytes(record_bytes);
        decode_limits.string_bytes = s::ByteCount::bytes(string_bytes);
        if (default_layout != Py_None) {
            options.default_tree_layout = read_tree_layout(default_layout);
            if (!options.default_tree_layout) {
                return nullptr;
            }
        }
        Py_ssize_t position = 0;
        PyObject *key = nullptr;
        PyObject *layout = nullptr;
        while (PyDict_Next(layouts, &position, &key, &layout)) {
            const auto *unit = PyUnicode_AsUTF8AndSize(key, nullptr);
            if (!unit) {
                return nullptr;
            }
            const auto value = read_tree_layout(layout);
            if (!value) {
                return nullptr;
            }
            options.replay_tree_layouts.emplace(s::UnitId::from_uuid(s::Uuid::parse(unit)), *value);
        }
        std::unique_ptr<Connection> result;
        {
            ReleasedGil released;
            auto selector = s::DatabaseSelector::only_database();
            if (database_id) {
                selector = s::DatabaseSelector::by_id(
                    s::DatabaseId::from_uuid(s::Uuid::parse(database_id)));
            }
            if (name) {
                selector = s::DatabaseSelector::by_stem(s::DatabaseStem::from_text(name));
            }
            if (journal) {
                selector = s::DatabaseSelector::by_root_journal(
                    f::FileName::from_native(path_of(journal)));
            }
            s::Sources<s::DiskTraits> sources;
            if (level) {
                sources.logging = s::LoggingSettings{level_of(level), {}};
                if (directory) {
                    sources.logging->directory = f::FolderPath::from_native(path_of(directory));
                }
            }
            f::DiskFolders folders;
            result = std::make_unique<Connection>(
                s::Database<>::open(folders, f::FolderPath::from_native(path_of(path)),
                                    std::move(selector),
                                    read_only ? s::Access::read_only : s::Access::read_write,
                                    std::move(options),
                                    std::move(sources)),
                read_only != 0);
        }
        auto *capsule = PyCapsule_New(result.get(), connection_tag, destroy_connection);
        if (capsule) {
            static_cast<void>(result.release());
        }
        return capsule;
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *create_database(PyObject *, PyObject *args) {
    const char *path = nullptr;
    const char *stem = nullptr;
    const char *level = nullptr;
    const char *directory = nullptr;
    unsigned long long capacity = 0;
    unsigned long long bplus_node_size = 0;
    unsigned long long radix_node_size = 0;
    int best_effort = 0;
    PyObject *pending_transactions = Py_None;
    PyObject *pending_record_bytes = Py_None;
    PyObject *transaction_memory = Py_None;
    if (!PyArg_ParseTuple(args, "sszzKpKK|OOO", &path, &stem, &level, &directory, &capacity,
                          &best_effort, &bplus_node_size, &radix_node_size, &pending_transactions,
                          &pending_record_bytes, &transaction_memory)) {
        return nullptr;
    }
    try {
        gyldan::core::require_outside_migration_callback();
        s::Options options{};
        if (!read_transaction_memory(transaction_memory, options.transaction_memory_bytes) ||
            !read_pending_limit(pending_transactions, "max_pending_transactions",
                                options.journal_pending_limits.transactions) ||
            !read_pending_limit(pending_record_bytes, "max_pending_record_bytes",
                                options.journal_pending_limits.record_bytes)) {
            return nullptr;
        }
        std::unique_ptr<Connection> result;
        {
            ReleasedGil released;
            s::Sources<s::DiskTraits> sources;
            if (level) {
                sources.logging = s::LoggingSettings{level_of(level), {}};
                if (directory) {
                    sources.logging->directory = f::FolderPath::from_native(path_of(directory));
                }
            }
            options.tree_layout = {bplus_node_size, radix_node_size};
            if (best_effort) {
                options.directory_durability = s::DirectoryCreationPolicy::allow_best_effort;
            }
            if (capacity != 0) {
                options.segment_size = s::ByteCount::bytes(capacity);
            }
            f::DiskFolders folders;
            result = std::make_unique<Connection>(s::Database<>::create(
                folders, f::FolderPath::from_native(path_of(path)),
                s::DatabaseStem::from_text(stem), options, std::move(sources)));
        }
        auto *capsule = PyCapsule_New(result.get(), connection_tag, destroy_connection);
        if (capsule) {
            static_cast<void>(result.release());
        }
        return capsule;
    } catch (...) {
        translate();
        return nullptr;
    }
}

const char *problem_name(gyldan::catalog::ProblemKind kind) noexcept {
    switch (kind) {
    case gyldan::catalog::ProblemKind::damaged_header:
        return "damaged_header";
    case gyldan::catalog::ProblemKind::unknown_kind:
        return "unknown_kind";
    case gyldan::catalog::ProblemKind::unknown_major:
        return "unknown_major";
    case gyldan::catalog::ProblemKind::unknown_role:
        return "unknown_role";
    case gyldan::catalog::ProblemKind::invalid_role:
        return "invalid_role";
    case gyldan::catalog::ProblemKind::kind_metadata_damaged:
        return "kind_metadata_damaged";
    case gyldan::catalog::ProblemKind::kind_metadata_unsupported:
        return "kind_metadata_unsupported";
    case gyldan::catalog::ProblemKind::missing_kind_reader:
        return "missing_kind_reader";
    case gyldan::catalog::ProblemKind::duplicate_file_id:
        return "duplicate_file_id";
    case gyldan::catalog::ProblemKind::missing_parent_handle:
        return "missing_parent_handle";
    case gyldan::catalog::ProblemKind::foreign_parent_handle:
        return "foreign_parent_handle";
    case gyldan::catalog::ProblemKind::parent_list_conflict:
        return "parent_list_conflict";
    case gyldan::catalog::ProblemKind::repeated_parent:
        return "repeated_parent";
    case gyldan::catalog::ProblemKind::self_parent:
        return "self_parent";
    case gyldan::catalog::ProblemKind::parent_cycle:
        return "parent_cycle";
    case gyldan::catalog::ProblemKind::missing_root_journal:
        return "missing_root_journal";
    case gyldan::catalog::ProblemKind::role_conflict:
        return "role_conflict";
    case gyldan::catalog::ProblemKind::role_owner_mismatch:
        return "role_owner_mismatch";
    case gyldan::catalog::ProblemKind::coordinate_conflict:
        return "coordinate_conflict";
    case gyldan::catalog::ProblemKind::name_mismatch:
        return "name_mismatch";
    case gyldan::catalog::ProblemKind::invalid_database_stem:
        return "invalid_database_stem";
    case gyldan::catalog::ProblemKind::second_name_on_written_file:
        return "second_name_on_written_file";
    }
    return "unknown_catalog_problem";
}

PyObject *databases(PyObject *, PyObject *path_arg) {
    const char *path = PyUnicode_AsUTF8AndSize(path_arg, nullptr);
    if (!path) {
        return nullptr;
    }
    try {
        std::vector<gyldan::catalog::DatabaseInfo> inventory;
        {
            ReleasedGil released;
            inventory = s::list(path_of(path));
        }
        PyOwner result(PyList_New(0));
        if (!result.get()) {
            return nullptr;
        }
        for (const auto &item : inventory) {
            PyOwner problems(PyList_New(0));
            if (!problems.get()) {
                return nullptr;
            }
            for (const auto &problem : item.problems) {
                PyOwner files(PyList_New(0));
                PyOwner names(PyList_New(0));
                if (!files.get() || !names.get()) {
                    return nullptr;
                }
                for (const auto &file : problem.files) {
                    PyOwner value(PyUnicode_FromString(file.uuid().text().c_str()));
                    if (!value.get() || PyList_Append(files.get(), value.get()) < 0) {
                        return nullptr;
                    }
                }
                for (const auto &name : problem.names) {
                    PyOwner value(path_object(name.native()));
                    if (!value.get() || PyList_Append(names.get(), value.get()) < 0) {
                        return nullptr;
                    }
                }
                PyOwner value(Py_BuildValue("{ss,sO,sO}", "reason", problem_name(problem.kind),
                                            "files", files.get(), "names", names.get()));
                if (!value.get() || PyList_Append(problems.get(), value.get()) < 0) {
                    return nullptr;
                }
            }
            PyOwner journal(item.root_journal ? path_object(item.root_journal->native())
                                              : Py_NewRef(Py_None));
            const auto stem = item.stem ? std::string(item.stem->text()) : std::string{};
            if (!journal.get()) {
                return nullptr;
            }
            PyOwner value(Py_BuildValue("{ss,sz,sO,sO}", "database_id",
                                        item.database.uuid().text().c_str(), "name",
                                        item.stem ? stem.c_str() : nullptr, "root_journal",
                                        journal.get(), "problems", problems.get()));
            if (!value.get() || PyList_Append(result.get(), value.get()) < 0) {
                return nullptr;
            }
        }
        return result.release();
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *get_control(PyObject *, PyObject *capsule) {
    auto *owner = connection(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        auto result = std::make_unique<ControlOwner>(owner->control);
        auto *wrapped = PyCapsule_New(result.get(), control_tag, destroy_control);
        if (wrapped) {
            static_cast<void>(result.release());
        }
        return wrapped;
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *database_id(PyObject *, PyObject *capsule) {
    auto *owner = connection(capsule);
    return owner ? PyUnicode_FromString(owner->database.c_str()) : nullptr;
}

PyObject *transaction_memory_bytes(PyObject *, PyObject *capsule) {
    const auto *owner = connection(capsule);
    if (!owner) {
        return nullptr;
    }
    return PyLong_FromUnsignedLongLong(gyldan::base::NumberAccess::raw(owner->transaction_memory_bytes));
}

PyObject *creation_warnings(PyObject *, PyObject *capsule) {
    const auto *owner = connection(capsule);
    if (!owner) {
        return nullptr;
    }
    const auto &warnings = owner->creation_warnings;
    auto *result = PyTuple_New(static_cast<Py_ssize_t>(warnings.size()));
    if (!result) {
        return nullptr;
    }
    for (std::size_t i = 0; i < warnings.size(); ++i) {
        const auto &warning = warnings[i];
        PyOwner path(path_object(warning.path.native()));
        auto *entry = path.get()
                          ? Py_BuildValue("(ssOs)", "refs_directory_durability_unconfirmed", "ReFS",
                                          path.get(),
                                          "Created using best-effort directory sync on ReFS. "
                                          "The directory may be lost after a crash or power loss.")
                          : nullptr;
        if (!entry) {
            Py_DECREF(result);
            return nullptr;
        }
        if (PyTuple_SetItem(result, static_cast<Py_ssize_t>(i), entry) < 0) {
            Py_DECREF(result);
            return nullptr;
        }
    }
    return result;
}

PyObject *is_closed(PyObject *, PyObject *capsule) {
    auto *owner = connection(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        bool closed;
        {
            ReleasedGil released;
            std::lock_guard held(owner->mutex);
            closed = !owner->storage;
        }
        return PyBool_FromLong(closed);
    } catch (...) {
        translate();
        return nullptr;
    }
}

// The engine's read index for this open database (ENG-48): whether it was
// built in, whether it is on, and its counters.
PyObject *read_index_statistics(PyObject *, PyObject *capsule) {
    auto *owner = connection(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        namespace r = gyldan::engine::read_index;
        r::Statistics value;
        bool on = false;
        {
            ReleasedGil released;
            std::lock_guard held(owner->mutex);
            if (!owner->storage) {
                throw std::runtime_error("native storage is closed");
            }
            auto &index = owner->storage->read_index();
            value = index.statistics();
            on = index.state() == r::Switch::on;
        }
        const auto count = [](r::EventCount events) {
            return static_cast<unsigned long long>(gyldan::base::NumberAccess::raw(events));
        };
        return Py_BuildValue(
            "{sN,sN,sK,sK,sK,sK,sK,sK,sK,sK,sK,sK,sK,sK,sK}", "built",
            PyBool_FromLong(r::read_index_build == r::Build::with_index), "enabled",
            PyBool_FromLong(on), "hits", count(value.hits), "fetches", count(value.fetches),
            "absorbed_changes", count(value.absorbed_changes), "restarts", count(value.restarts),
            "value_drops", count(value.value_drops), "history_fetches",
            count(value.history_fetches), "derived_hits", count(value.derived_hits),
            "derived_computed", count(value.derived_computed), "bypass_switched_off",
            count(value.bypass_switched_off), "bypass_no_stamp", count(value.bypass_no_stamp),
            "bypass_older_stamp", count(value.bypass_older_stamp), "bypass_below_range",
            count(value.bypass_below_range), "bypass_catching_up",
            count(value.bypass_catching_up));
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *set_read_index(PyObject *, PyObject *arguments) {
    PyObject *capsule = nullptr;
    int enabled = 0;
    if (!PyArg_ParseTuple(arguments, "Op", &capsule, &enabled)) {
        return nullptr;
    }
    auto *owner = connection(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        namespace r = gyldan::engine::read_index;
        {
            ReleasedGil released;
            std::lock_guard held(owner->mutex);
            if (!owner->storage) {
                throw std::runtime_error("native storage is closed");
            }
            owner->storage->read_index().set(enabled ? r::Switch::on : r::Switch::off);
        }
        Py_RETURN_NONE;
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *close(PyObject *, PyObject *capsule) {
    auto *owner = connection(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        gyldan::core::require_outside_migration_callback();
        {
            ReleasedGil released;
            owner->close();
        }
        Py_RETURN_NONE;
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *enable(PyObject *, PyObject *args) {
    PyObject *capsule = nullptr;
    const char *level = nullptr;
    const char *directory = nullptr;
    if (!PyArg_ParseTuple(args, "Osz", &capsule, &level, &directory)) {
        return nullptr;
    }
    auto *owner = control(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        std::filesystem::path path;
        {
            ReleasedGil released;
            std::lock_guard held(owner->mutex);
            owner->check();
            path = directory ? owner->logging->enable_in(
                                   f::FolderPath::from_native(path_of(directory)), level_of(level))
                             : owner->logging->enable(level_of(level));
            GYLDAN_LOG_INFO(owner->logging->logger("shared"), "logging.enabled", "path",
                            f::diagnostic_path(path));
        }
        return path_object(path);
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *disable(PyObject *, PyObject *capsule) {
    auto *owner = control(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        {
            ReleasedGil released;
            std::lock_guard held(owner->mutex);
            owner->logging->disable();
        }
        Py_RETURN_NONE;
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *shutdown(PyObject *, PyObject *capsule) {
    auto *owner = control(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        {
            ReleasedGil released;
            owner->shutdown();
        }
        Py_RETURN_NONE;
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *set_level(PyObject *, PyObject *args) {
    PyObject *capsule = nullptr;
    const char *level = nullptr;
    const char *category = nullptr;
    if (!PyArg_ParseTuple(args, "Osz", &capsule, &level, &category)) {
        return nullptr;
    }
    auto *owner = control(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        {
            ReleasedGil released;
            std::lock_guard held(owner->mutex);
            owner->check();
            owner->logging->set_level(level_of(level), category ? category : "");
        }
        Py_RETURN_NONE;
    } catch (...) {
        translate();
        return nullptr;
    }
}

PyObject *statistics(PyObject *, PyObject *capsule) {
    auto *owner = control(capsule);
    if (!owner) {
        return nullptr;
    }
    try {
        l::Statistics value{l::EventCount{}, l::EventCount{}, l::EventCount{}, l::EventCount{}};
        {
            ReleasedGil released;
            std::lock_guard held(owner->mutex);
            value = owner->logging->statistics();
        }
        return Py_BuildValue("{sK,sK,sK,sK}", "accepted",
                             static_cast<unsigned long long>(value.accepted.value()), "delivered",
                             static_cast<unsigned long long>(value.delivered.value()), "dropped",
                             static_cast<unsigned long long>(value.dropped.value()), "failed",
                             static_cast<unsigned long long>(value.failed.value()));
    } catch (...) {
        translate();
        return nullptr;
    }
}

#include "model_bridge.h"
#include "core_provider.h"
#include "directory_watch.h"
#if defined(__APPLE__)
#include "commit_event.h"
#endif
PyMethodDef methods[] = {
    {"core_get_handle", core_get_handle, METH_VARARGS, "Open a complete native Core Py handle."},
    {"core_call", core_call, METH_VARARGS, "Invoke the native Core Py provider."},
    {"migration_record_call", migration_record_call, METH_VARARGS,
     "Read or edit an invocation-scoped migration record."},
    {"get_handle", model_get_handle, METH_VARARGS, "Open a native Core model handle."},
    {"model_call", model_call, METH_VARARGS, "Invoke an operation on a native Core handle."},
    {"create_database", create_database, METH_VARARGS,
     "Create through native Shared capabilities."},
    {"databases", databases, METH_O, "Inventory the native file-backed catalog."},
    {"open_database", open_database, METH_VARARGS,
     "Open Shared storage with optional pre-recovery logging."},
    {"control", get_control, METH_O, "Retain logging state independently of model storage."},
    {"database_id", database_id, METH_O, "Logical database UUID."},
    {"transaction_memory_bytes", transaction_memory_bytes, METH_O,
     "Effective streamed transaction scratch threshold in bytes."},
    {"creation_warnings", creation_warnings, METH_O, "Warnings from this creation attempt."},
    {"is_closed", is_closed, METH_O, "Whether native storage is closed."},
    {"read_index_statistics", read_index_statistics, METH_O,
     "The engine read index's state and counters."},
    {"set_read_index", set_read_index, METH_VARARGS, "Switch the engine read index on or off."},
    {"close", close, METH_O, "Stop logging and close native storage."},
    {"enable", enable, METH_VARARGS, "Enable default or directory-selected native logging."},
    {"disable", disable, METH_O, "Drain and join the logging worker."},
    {"shutdown", shutdown, METH_O, "Terminal idempotent logging shutdown."},
    {"set_level", set_level, METH_VARARGS, "Set a native threshold."},
    {"statistics", statistics, METH_O, "Native delivery counters."},
#if defined(__APPLE__)
    {"commit_event", commit_event::open, METH_VARARGS, "Subscribe to handle publication hints."},
    {"commit_event_wait", commit_event::wait, METH_VARARGS, "Wait for a hint without the GIL."},
    {"commit_event_set", commit_event::set, METH_VARARGS, "Set or clear the monitor event."},
#endif
    {"watch_open", watch_bridge::open, METH_VARARGS, "Arm a gyldan-fsmon directory watch."},
    {"watch_wait", watch_bridge::wait, METH_VARARGS,
     "Wait for directory activity without the GIL."},
    {"watch_stop", watch_bridge::stop, METH_O, "Wake a blocked directory wait."},
    {"watch_close", watch_bridge::close, METH_O, "Stop and release a directory watch."},
    {"watch_check", watch_bridge::check, METH_O,
     "Whether the watched path still names the armed directory."},
    {nullptr, nullptr, 0, nullptr}};
PyModuleDef module = {PyModuleDef_HEAD_INIT,
                      "gyldan_shared._native",
                      "Native Shared logging bridge; workers never execute Python.",
                      -1,
                      methods,
                      nullptr,
                      nullptr,
                      nullptr,
                      nullptr};
} // namespace

PyMODINIT_FUNC PyInit__native() {
    return PyModule_Create(&module);
}
