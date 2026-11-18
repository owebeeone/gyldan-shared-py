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

Install the `gyldan-shared-py` wheel into Python 3.12 or newer:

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

A source build needs CMake 3.25+, a C++23 compiler, Python development headers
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
