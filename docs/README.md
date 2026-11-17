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

Fresh native creation supports local Windows NTFS, Linux and macOS through
Files' directory durability contract. Windows ReFS and unqualified routes
refuse durable recursive-directory creation with `OSError`,
`operation == "sync_folder"` and `unsupported_capability == True`. There is no
force flag that weakens durability. Merely calling `mkdir` is not a workaround.
See [fresh-creation validation](../dev-docs/WINDOWS_CREATION_VALIDATION.md).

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
