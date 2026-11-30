// Included after PyOwner, PythonFailure and the Core namespace alias.
// Use public Python 3.12 APIs and canonical magnitude bytes. Decimal text would
// impose Python's integer-string digit limit on otherwise valid model values.

c::BigInt model_integer(PyObject *object) {
    if (!PyLong_CheckExact(object)) {
        PyErr_SetString(PyExc_TypeError, "expected an integer");
        throw PythonFailure{};
    }
    PyOwner zero(PyLong_FromLong(0));
    if (!zero.get()) {
        throw PythonFailure{};
    }
    const auto negative = PyObject_RichCompareBool(object, zero.get(), Py_LT);
    if (negative < 0) {
        throw PythonFailure{};
    }
    PyOwner magnitude(PyNumber_Absolute(object));
    PyOwner length(magnitude.get() ? PyObject_CallMethod(magnitude.get(), "bit_length", nullptr)
                                   : nullptr);
    if (!length.get()) {
        throw PythonFailure{};
    }
    const auto bits = PyLong_AsSize_t(length.get());
    if (PyErr_Occurred()) {
        throw PythonFailure{};
    }
    const auto count = bits / 8 + (bits % 8 != 0 ? 1 : 0);
    if (count > static_cast<std::size_t>(PY_SSIZE_T_MAX)) {
        PyErr_NoMemory();
        throw PythonFailure{};
    }
    PyOwner bytes(PyObject_CallMethod(magnitude.get(), "to_bytes", "ns",
                                      static_cast<Py_ssize_t>(count), "big"));
    if (!bytes.get()) {
        throw PythonFailure{};
    }
    char *data = nullptr;
    Py_ssize_t size = 0;
    if (PyBytes_AsStringAndSize(bytes.get(), &data, &size) < 0) {
        throw PythonFailure{};
    }
    return c::BigInt::from_stored_magnitude(
        negative ? gyldan::bigint::Sign::negative : gyldan::bigint::Sign::non_negative,
        std::span<const std::uint8_t>(reinterpret_cast<const std::uint8_t *>(data),
                                      static_cast<std::size_t>(size)));
}

PyObject *model_integer(const c::BigInt &value) {
    const auto magnitude = value.stored_magnitude();
    if (magnitude.size() > static_cast<std::size_t>(PY_SSIZE_T_MAX)) {
        PyErr_NoMemory();
        throw PythonFailure{};
    }
    PyOwner bytes(PyBytes_FromStringAndSize(reinterpret_cast<const char *>(magnitude.data()),
                                            static_cast<Py_ssize_t>(magnitude.size())));
    if (!bytes.get()) {
        throw PythonFailure{};
    }
    PyOwner number(PyObject_CallMethod(reinterpret_cast<PyObject *>(&PyLong_Type), "from_bytes",
                                       "Os", bytes.get(), "big"));
    if (!number.get()) {
        throw PythonFailure{};
    }
    return value.sign() == gyldan::bigint::Sign::negative ? PyNumber_Negative(number.get())
                                                          : number.release();
}
