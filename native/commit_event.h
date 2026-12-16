// Included inside module.cpp on macOS. libnotify callbacks never touch Python
// or the subscription. A queued callback owns its signal even after cancellation.
#pragma once

namespace commit_event {
constexpr const char *tag = "gyldan.shared.commit_event.v1";

struct Signal {
    std::mutex mutex;
    std::condition_variable changed;
    bool pending = false;

    void set(bool value) {
        const std::lock_guard lock(mutex);
        pending = value;
        if (value) {
            changed.notify_one();
        }
    }
};

struct Subscription {
    const pid_t owner = ::getpid();
    const std::shared_ptr<Signal> signal = std::make_shared<Signal>();
    int token = -1;

    ~Subscription() {
        if (token != -1) {
            static_cast<void>(::notify_cancel(token));
        }
    }
};

inline Subscription *get(PyObject *capsule) {
    auto *value = static_cast<Subscription *>(PyCapsule_GetPointer(capsule, tag));
    if (value && value->owner != ::getpid()) {
        PyErr_SetString(PyExc_RuntimeError, "inherited commit event");
        return nullptr;
    }
    return value;
}

inline void destroy(PyObject *capsule) {
    auto *value = static_cast<Subscription *>(PyCapsule_GetPointer(capsule, tag));
    if (value && value->owner == ::getpid()) {
        delete value;
    }
}

inline PyObject *open(PyObject *, PyObject *args) {
    const char *uuid = nullptr;
    if (!PyArg_ParseTuple(args, "s", &uuid)) {
        return nullptr;
    }
    if (!s::detail::can_notify()) {
        PyErr_SetString(PyExc_OSError, "commit notifications unavailable in this process");
        return nullptr;
    }
    try {
        const auto name = s::detail::commit_channel(gyldan::base::Uuid::parse(uuid));
        auto value = std::make_unique<Subscription>();
        const auto signal = value->signal;
        const auto queue = ::dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0);
        int token = -1;
        const auto status = ::notify_register_dispatch(name.c_str(), &token, queue, ^(int) {
          signal->set(true);
        });
        if (status != NOTIFY_STATUS_OK) {
            return PyErr_Format(PyExc_OSError, "commit notification status %u", status);
        }
        value->token = token;
        auto *capsule = PyCapsule_New(value.get(), tag, destroy);
        if (capsule) {
            static_cast<void>(value.release());
        }
        return capsule;
    } catch (const std::exception &error) {
        PyErr_SetString(PyExc_OSError, error.what());
        return nullptr;
    }
}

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
    try {
        ReleasedGil released;
        auto &signal = *value->signal;
        std::unique_lock lock(signal.mutex);
        signal.changed.wait_for(lock, std::chrono::duration<double>(seconds),
                                [&] { return signal.pending; });
    } catch (const std::exception &error) {
        PyErr_SetString(PyExc_OSError, error.what());
        return nullptr;
    }
    Py_RETURN_NONE;
}

inline PyObject *set(PyObject *, PyObject *args) {
    PyObject *capsule = nullptr;
    int pending = 0;
    if (!PyArg_ParseTuple(args, "Op", &capsule, &pending)) {
        return nullptr;
    }
    auto *value = get(capsule);
    if (!value) {
        return nullptr;
    }
    value->signal->set(pending != 0);
    Py_RETURN_NONE;
}
} // namespace commit_event
