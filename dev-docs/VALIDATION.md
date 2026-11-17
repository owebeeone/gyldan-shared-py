# Validation

## Native plugin matrix — 18 November 2026

All seven GCI profiles passed in both Debug and Release using the same source
snapshot, `807da8b772292000a7771029144428c67a2a52cc8727ecabc5fef598f3bba1fd`.
The report is `~/.gci/runs/20261118-005840-079thn85/summary.json` on the
coordinating Windows machine.

| Profile | C++ compiler | Extension Python | Result |
| --- | --- | --- | --- |
| Windows 11 x64 / NTFS | MSVC 19.44 | CPython 3.13.5 | Debug and Release passed |
| Windows 10 x64 / NTFS | MSVC 19.33 | CPython 3.14.0 | Debug and Release passed |
| macOS ARM | Apple Clang 21 | CPython 3.14.3 | Debug and Release passed |
| macOS x86 | Apple Clang 21 | CPython 3.13.12 | Debug and Release passed |
| WSL GCC | GCC 14.3 | CPython 3.14.4 | Debug and Release passed |
| WSL Clang | Clang 18.1 | CPython 3.14.4 | Debug and Release passed |
| Raspberry Pi ARM64 | GCC 14.2 | CPython 3.13.5 | Debug and Release passed |

The macOS x86 profile runs Intel binaries through Rosetta on Apple Silicon;
it is not a native Intel-hardware result. GCI's coordinator Python can differ
from the extension Python selected by CMake; the table lists the latter.

Each configuration builds real Core Py and native-plugin wheels, installs them
into an isolated Python environment, checks dependencies, and runs the 22 plugin
tests. The wheel build preserves the selected compiler, architecture and build
configuration. Import checks confirm there is no reference-provider import,
native-extension load or Python worker creation merely from importing the plugin.

Tests cover native catalog inventory, all selector forms, opening/closing,
default/custom logging directories, appending, explicit thresholds, terminal
shutdown, per-database output routing, Unicode paths, environment values and
overrides, native logs during opening, threaded control calls, real
interpreter-exit drain, and creation's real native capability result.

## Additional local checks

The installed Windows CPython 3.13 Debug wheel passed all 22 tests with no
failures, errors or skips. An initial fixture-cleanup error compared two
spellings of the same temporary directory; cleanup now checks filesystem
identity, and the complete rerun passed.

The existing Core Py, reference-provider and Python-facade suite passed
184 tests with one existing platform skip. An additional installed-wheel smoke
check forwarded `gyldan.enable_logging`, level changes and disable to a real
native Shared session, read back its log, and confirmed the reference provider
was not imported.

## Limits

Windows creation still reports the existing native refusal for durable
recursive-directory creation: `operation == "sync_folder"` and
`unsupported_capability == True`. Tests verify that result rather than bypassing
it. Opening existing native databases and logging are tested on Windows;
creation succeeds on the tested Linux and macOS profiles.

This qualification covers catalog administration, session ownership and logging.
Core model handles, transactions and queries are not bound by this initial
plugin, so no full Core model-provider conformance is claimed. Diagnostic logs
do not request power-loss durability, and forced process termination cannot
guarantee a drained logging queue.
