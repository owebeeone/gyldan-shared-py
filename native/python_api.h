#pragma once
// Initialize C++/CRT declarations with the caller's normal Debug settings.
#include <filesystem>
#include <memory>
#include <mutex>
#include <string>
// Standard Windows Python distributions expose the release Python ABI even
// when this extension and its C++ dependencies are built in Debug mode.
// Keep that include boundary localized; preserve the caller's macro afterwards.
#pragma push_macro("_DEBUG")
#undef _DEBUG
#include <Python.h>
#pragma pop_macro("_DEBUG")

// PySequence_Fast yields a list or tuple. These operations retain the
// borrowed references of the CPython-specific macros.
inline Py_ssize_t fast_sequence_size(PyObject *sequence) {
    return PyList_Check(sequence) ? PyList_Size(sequence) : PyTuple_Size(sequence);
}

inline PyObject *fast_sequence_item(PyObject *sequence, Py_ssize_t index) {
    return PyList_Check(sequence) ? PyList_GetItem(sequence, index)
                                  : PyTuple_GetItem(sequence, index);
}
