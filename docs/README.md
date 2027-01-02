# Using Gyldan Shared from Python

Gyldan Shared stores databases in native files. A **catalog directory** can hold
several databases. A database has a root **handle** with committed change numbers.
Concepts describe records and their properties. A **Gyldan Folder** is an ordinary
database record containing references; it is different from a filesystem directory.

- [Create, reopen, define concepts and add records](getting-started.md)
- [Folders and references](folders.md)
- [Command-line guide](cli.md)
- [Worked CLI examples](cli-examples.md)
- [Complete CLI command and option reference](cli-reference.md)
- [Generated Book classes, queries and persistent history](examples/books.py)
- [Record-oriented scripting example](examples/books_scripting.py)

The `gyldan-shared-py` wheel uses the CPython 3.12 stable ABI. The same platform
wheel works on standard CPython 3.12 and newer:

```sh
python -m pip install gyldan-shared-py gyldan-python
gyldan-shared --help
```

If your package index does not contain the wheel, install a supplied wheel or
build from this workspace. Run these commands from `gyldan-shared-py`:

```sh
python -m pip install ../gyldan-core-py
python -m pip install ../gyldan-python
python -m pip install .
```

A source build needs CMake 3.26+, a C++23 compiler, CPython development headers
and the sibling C++ repositories (or installed Shared CMake packages). Pass
`-Ccmake.define.GYLDAN_DEPENDENCY_ROOT=/absolute/path/to/gyldan-wz` to pip when
the dependencies live elsewhere. This package uses the real native backend.

To author property validators, install `gyldan-shared-py[validation]` or build
and install `../gyldan-validator` from the workspace alongside the wheels
above. Import the expression builders from `gyldan_core.validation` and pass
the resulting rule as the `validator` keyword to `define_property`.

By default, fresh creation requires the directory persistence operation that
Files supports on local Windows NTFS, Linux and macOS. On local ReFS, callers
can explicitly allow best effort:

```python
from gyldan_shared import Catalog

with Catalog("./data").create("library", directory_durability="allow_best_effort") as database:
    for warning in database.creation_warnings:
        print(warning.message)
```

Gyldan flushes directories before and after publishing the initial database
files on this ReFS path. Directory persistence is unconfirmed. A crash may
make the database unreachable. `creation_warnings` is an immutable tuple with
the warning code, filesystem, path and text. It is empty after using a supported
durable route and on reopen. Strict ReFS creation and unqualified routes retain
the `sync_folder` capability refusal. A final flush failure raises `OSError`
with `published_database_id`. Check the catalog before retrying that error.
See the [CLI reference](cli-reference.md) for the matching command options.

## Transaction scratch memory

Pass `transaction_memory_bytes` to `Catalog.create`, `Catalog.open`,
`create_database` or `open_database` to choose when streamed transaction
scratch spills to disk. Omit it or pass `None` for the 64 MiB default. Use
`0` to force spill. The option accepts integers from `0` through `2**64 - 1`
and excludes booleans. Each session chooses its own threshold.

```python
from gyldan_shared import Catalog

with Catalog("./data").open(name="library", transaction_memory_bytes=0) as database:
    assert database.transaction_memory_bytes == 0
```

The read-only property reports the configured threshold in bytes. Writable
native recovery uses it per replay plan for slot checks and journal record
locations. Overflow needs temporary space in the database folder. Read-only
opens do not create scratch. Multiple plans can coexist. Encoding 5 commit
decoding, model application, live writes and the read index use additional
memory. This option does not cap total process memory.

## Read index

Each open database keeps a read index in process memory. It remembers what
reads of committed data found, so repeated reads and schema lookups do not go
back to storage. It is on by default, needs no configuration, is never written
to disk, and does not change what any read returns.

```python
from gyldan_shared import Catalog

with Catalog("./data").open(name="library") as database:
    before = database.read_index_statistics()
    ...  # read through handles as usual
    after = database.read_index_statistics()
    print(after["hits"] - before["hits"], "reads served from the index")
```

`read_index_statistics()` returns a dictionary:

| Entry | Meaning |
| --- | --- |
| `built` | Whether the engine was built with the index. |
| `enabled` | Whether this database's index is on. |
| `hits`, `fetches` | Values served from the index, and values read from storage and kept. |
| `derived_hits`, `derived_computed` | Schema facts served, and computed and kept. |
| `absorbed_changes` | Committed transactions the index has caught up on. |
| `restarts` | Times a handle's index dropped what it held and started again. |
| `value_drops` | Times a handle's index shed its kept values at its bound. |
| `history_fetches` | Times a read fetched change lists to catch up. |
| `bypass_switched_off`, `bypass_no_stamp`, `bypass_older_stamp`, `bypass_below_range`, `bypass_catching_up` | Reads that went to storage directly, by reason. |

`set_read_index(False)` switches the index off for that open database and
drops what it holds; `set_read_index(True)` switches it on again. Use it to
measure or to rule the index out when diagnosing a problem. Reads with pending
writes in an open transaction always go to storage for those writes.

An engine built with the CMake option `GYLDAN_ENGINE_READ_INDEX=OFF` has no
index: `built` and `enabled` are false and `set_read_index` has no effect.

`Catalog.open` and `Catalog.create` return native sessions implementing
`gyldan_core.StorageIf`. Wrap their Core Py handles in `gyldan.ObjectHandle` to
define concepts, obtain generated Python classes, edit object attributes and
collections, query them and use `gyldan.folders`. The generated class source
comes from the object layer's YIDL templates. Data, schema validation, query
evaluation, transactions and history remain in C++ Shared/Core/Engine.
The object package ships a compiled template assembly and installs its
YIDL/Astichi runtime dependencies. Runtime class generation uses schema facts;
the Book example does not require a separate template compilation step.

The same handles retain record-oriented methods for scripts and the CLI. Their
JSON `$ref`/`$bigint` representation is separate from the object layer's typed
attributes. Choose the interface appropriate for the script; both read the same
native database. Child handles support one parent, with COW or overlay semantics;
multiple-parent handle inheritance is explicitly unsupported in this build.

Use clean close/context managers. These examples make no physical power-cut
survival claim. See [native validation](../dev-docs/VALIDATION.md) for platform
capabilities and the separately qualified source checkpoints.
