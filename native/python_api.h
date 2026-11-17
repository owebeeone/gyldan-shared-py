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
