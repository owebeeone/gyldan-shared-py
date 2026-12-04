// Directory activity hints for change handles, from gyldan-fsmon.
//
// Each watch is a capsule. One Python thread waits on it with the GIL
// released, and any thread may stop it. Closing stops the watch, waits for a
// wait already in progress to return, then releases it. A process that
// inherited a watch through fork never waits or releases it: the waiting
// thread does not exist there, so the watch is left to the process exit.
//
// Included inside module.cpp's anonymous namespace, after ReleasedGil and
// path_of; module.cpp includes the headers this file uses.
#pragma once

namespace watch_bridge {
namespace fm = gyldan::fsmon;
namespace fs = gyldan::files;
constexpr const char *watch_tag = "gyldan.shared.directory_watch.v1";

inline long process_id() noexcept {
#if defined(_WIN32)
    return static_cast<long>(_getpid());
#else
    return static_cast<long>(getpid());
#endif
}

struct Watch {
    explicit Watch(fm::DirectoryWatch opened)
        : watch(new fm::DirectoryWatch(std::move(opened))), owner(process_id()) {}

    std::mutex mutex;
    std::condition_variable idle;
    fm::DirectoryWatch *watch; // owned; left alone in a process that inherited it
    int waiting = 0;
    bool closed = false;
    const long owner;

    bool owned_here() const noexcept {
        return process_id() == owner;
    }

    void close() noexcept {
        if (!owned_here()) {
            return;
        }
        std::unique_lock lock(mutex);
        if (closed) {
            return;
        }
        closed = true;
        watch->request_stop();
        idle.wait(lock, [&] { return waiting == 0; });
        delete watch;
        watch = nullptr;
    }
};

inline Watch *get(PyObject *capsule) {
    return static_cast<Watch *>(PyCapsule_GetPointer(capsule, watch_tag));
}

inline void dispose(Watch *value) noexcept {
    // A copied mutex or condition variable may still name a parent waiter.
    if (!value->owned_here()) {
        return;
    }
    ReleasedGil released;
    value->close();
    delete value;
}

inline void destroy(PyObject *capsule) {
    if (auto *value = get(capsule)) {
        dispose(value);
    }
}

// Native failures are OSError, so the Python side can fall back to the timer;
// a use the watch contract refuses is RuntimeError.
inline void translate_watch() noexcept {
    try {
        throw;
    } catch (const fs::NotFound &error) {
        PyErr_SetString(PyExc_FileNotFoundError, error.what());
    } catch (const fs::IoError &error) {
        PyErr_SetString(PyExc_OSError, error.what());
    } catch (const fm::InvalidWatchUse &error) {
        PyErr_SetString(PyExc_RuntimeError,
                        error.fault() == fm::WatchUseFault::inherited ? "inherited_watch"
                                                                      : "concurrent_wait");
    } catch (const std::exception &error) {
        PyErr_SetString(PyExc_OSError, error.what());
    } catch (...) {
        PyErr_SetString(PyExc_OSError, "directory watch failed");
    }
}

inline const char *result_name(fm::WaitResult result) noexcept {
    switch (result) {
    case fm::WaitResult::activity:
        return "activity";
    case fm::WaitResult::rescan:
        return "rescan";
    case fm::WaitResult::watch_lost:
        return "watch_lost";
    case fm::WaitResult::timeout:
        return "timeout";
    case fm::WaitResult::stopped:
        break;
    }
    return "stopped";
}

// watch_open(folder) -> capsule. Armed on return.
inline PyObject *open(PyObject *, PyObject *args) {
    const char *folder = nullptr;
    if (!PyArg_ParseTuple(args, "s", &folder)) {
        return nullptr;
    }
    Watch *value = nullptr;
    try {
        const auto path = fs::FolderPath::from_native(path_of(folder));
        {
            ReleasedGil released;
            value = new Watch(fm::DirectoryWatch::open(path));
        }
    } catch (...) {
        translate_watch();
        return nullptr;
    }
    PyObject *capsule = PyCapsule_New(value, watch_tag, destroy);
    if (!capsule) {
        dispose(value);
    }
    return capsule;
}

// watch_wait(capsule, seconds) -> "activity" | "rescan" | "watch_lost" |
// "timeout" | "stopped". The GIL is released while waiting.
inline PyObject *wait(PyObject *, PyObject *args) {
    PyObject *capsule = nullptr;
    double seconds = 0;
    if (!PyArg_ParseTuple(args, "Od", &capsule, &seconds)) {
        return nullptr;
    }
    auto *value = get(capsule);
    if (!value) {
        return nullptr;
    }
    const char *name = "stopped";
    try {
        if (!value->owned_here()) {
            throw fm::InvalidWatchUse(fm::WatchUseFault::inherited);
        }
        ReleasedGil released;
        bool open = false;
        {
            std::lock_guard lock(value->mutex);
            open = !value->closed;
            value->waiting += open ? 1 : 0;
        }
        if (open) {
            struct Done {
                Watch *value;
                ~Done() {
                    std::lock_guard lock(value->mutex);
                    --value->waiting;
                    value->idle.notify_all();
                }
            } done{value};
            const auto timeout = std::chrono::duration_cast<fm::DirectoryWatch::clock::duration>(
                std::chrono::duration<double>(seconds > 0 ? seconds : 0));
            name = result_name(
                value->watch->wait_until(fm::DirectoryWatch::clock::now() + timeout));
        }
    } catch (...) {
        translate_watch();
        return nullptr;
    }
    return PyUnicode_FromString(name);
}

// watch_stop(capsule): wakes a blocked wait; idempotent.
inline PyObject *stop(PyObject *, PyObject *capsule) {
    auto *value = get(capsule);
    if (!value) {
        return nullptr;
    }
    if (value->owned_here()) {
        std::lock_guard lock(value->mutex);
        if (!value->closed) {
            value->watch->request_stop();
        }
    }
    Py_RETURN_NONE;
}

// watch_close(capsule): stops, waits for a wait in progress, releases.
inline PyObject *close(PyObject *, PyObject *capsule) {
    auto *value = get(capsule);
    if (!value) {
        return nullptr;
    }
    {
        ReleasedGil released;
        value->close();
    }
    Py_RETURN_NONE;
}

// watch_check(capsule) -> "same" | "replaced" | "missing": whether the
// directory now at the watched path is the one the watch was armed on.
inline PyObject *check(PyObject *, PyObject *capsule) {
    auto *value = get(capsule);
    if (!value) {
        return nullptr;
    }
    const char *name = "missing";
    try {
        if (!value->owned_here()) {
            throw fm::InvalidWatchUse(fm::WatchUseFault::inherited);
        }
        ReleasedGil released;
        std::lock_guard lock(value->mutex);
        if (!value->closed) {
            try {
                name = fm::directory_identity(value->watch->folder()) == value->watch->identity()
                           ? "same"
                           : "replaced";
            } catch (const fs::NotFound &) {
                name = "missing";
            }
        }
    } catch (...) {
        translate_watch();
        return nullptr;
    }
    return PyUnicode_FromString(name);
}
} // namespace watch_bridge
