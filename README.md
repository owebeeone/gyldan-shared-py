# gyldan-shared-py

The Python plugin for Gyldan's native, file-backed Shared catalog and diagnostic
logging. It calls the existing C++ Shared implementation; there is no alternate
storage algorithm, Python delivery thread or memory-provider fallback.

```python
import gyldan_shared as shared

catalog = shared.Catalog("./data")
database = catalog.create("example")
print(database.database_id())
logfile = shared.enable_logging(database, "debug")
shared.set_log_level(database, "warning", category="files")
shared.disable_logging(database)
database.close()

for info in catalog.databases():
    print(info.name, info.database_id, info.root_journal)

with catalog.open(name="example", log_level="debug") as database:
    pass
```

Creation inherits Files' platform capabilities. Windows currently refuses
durable recursive-directory creation; the exception exposes
`operation == "sync_folder"` and `unsupported_capability == True`. Opening an
existing native database works. This plugin preserves that error rather than
weakening durability or substituting an in-memory database.

The bridge exposes catalog create/list/open, session ownership, logging and a
native scripting handle for concepts, records, transactions, folders and
historical reads. It is not yet the full Core Py / `ObjectHandle` provider or
query-expression binding. The pure Python object layer remains separate.

## User guide and CLI

See [the user guide](docs/README.md), [Python examples](docs/getting-started.md),
[folders](docs/folders.md), [worked CLI examples](docs/cli-examples.md) and
[CLI reference](docs/cli-reference.md).

```sh
gyldan-shared --catalog ./data create example
gyldan-shared --catalog ./data --database example concepts
gyldan-shared --catalog ./data --database example define Book --properties '{"title":"string","pages":"number"}'
gyldan-shared --catalog ./data --database example add Book --values '{"title":"Dune","pages":412}'
gyldan-shared --catalog ./data --database example list Book
gyldan-shared --catalog ./data --database example versions
```

The wheel installs `gyldan-shared`; `python -m gyldan_shared` is equivalent.
Historical `list`/`show --at` reads never rewind the database. See the guide for
the Windows creation capability limit, JSON value tags and transaction rules.

## Logging

The default is `<shared-files-directory>/logs/<full-root-journal-name>.log`.
`enable_logging_in(database, directory, level="warning")` selects another
directory. Either form creates missing directories and appends existing output.
Explicit enable functions return the resolved log file as a `pathlib.Path`.

The Python plugin alone reads `GYLDAN_ENABLE_LOGS` when opening/creating:

| Value | Effect |
| --- | --- |
| Unset, empty, `0`, `false`, `no`, `off` | No worker/output is enabled automatically. |
| `1`, `true`, `yes`, `on` | Enable warning-level diagnostics. |
| `trace`, `debug`, `info`, `warning`, `error`, `critical` | Enable that threshold. |

Values are case-insensitive. Invalid values fail before native directory effects.
An explicit `log_level` overrides the environment; `log_level="off"` suppresses
it. `log_directory` chooses the automatic output directory when logging is on.
The C++ logging library has no environment-variable policy.

Importing this plugin starts no worker and loads no native extension yet. First
enablement starts the native joining thread. Producers capture owned fields;
the worker formats and appends records without calling Python. Blocking native
open, enable, disable and close calls release the GIL. Disable drains and joins;
re-enable may start a new worker. Database close is terminal and idempotent.

Normal interpreter exit invokes one registered cleanup function that shuts down
all enabled controls, even if one fails. Controls retain only logging state and
the native module, so they do not keep Python database wrappers alive. Capsule
destructors provide native fallback cleanup. Forced termination is not covered;
diagnostic writes do not request disk durability barriers.

The generic `gyldan.enable_logging` / `enable_logging_in` / `set_log_level` /
`disable_logging` functions can also forward to these sessions. Thread and exit
management remain inside the selected provider plugin.

## Packaging and checks

The plugin is a separate wheel from `gyldan-python`, `gyldan-core-py` and the
`gyldan-test-py` reference provider. A future native heap-memory binding belongs
in another plugin. This package depends only on Core Py at runtime; scikit-build
core and CMake are build tools.

```sh
python -m pip install ../gyldan-core-py
python -m pip install .
cmake --preset debug
cmake --build --preset debug --parallel 1
ctest --preset debug
```

Source builds use sibling C++ repositories or an installed `gyldan-shared`
CMake package. Set `GYLDAN_DEPENDENCY_ROOT` / `CMAKE_PREFIX_PATH` as needed.
Tests build real wheels, install them into an isolated environment, and use
public UnitFiles APIs to seed an existing native database on every platform.
They do not invent database bytes or bypass the production creation refusal.
See [validation](dev-docs/VALIDATION.md).
