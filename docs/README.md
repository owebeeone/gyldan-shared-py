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
- [Complete runnable Python example](examples/books.py)

Install the `gyldan-shared-py` wheel into Python 3.12 or newer:

```sh
python -m pip install gyldan-shared-py
gyldan-shared --help
```

If your package index does not contain the wheel, install a supplied wheel or
build from this workspace. Run these commands from `gyldan-shared-py`:

```sh
python -m pip install ../gyldan-core-py
python -m pip install .
```

A source build needs CMake 3.25+, a C++23 compiler, Python development headers
and the sibling C++ repositories (or installed Shared CMake packages). Pass
`-Ccmake.define.GYLDAN_DEPENDENCY_ROOT=/absolute/path/to/gyldan-wz` to pip when
the dependencies live elsewhere. This package uses the real native backend.

Native creation currently inherits a Windows limitation: Files refuses durable
recursive-directory creation with `OSError`, `operation == "sync_folder"` and
`unsupported_capability == True`. There is no force flag that weakens durability.
Create a new database on a supported Linux/macOS environment. Windows can open
an existing compatible database. Merely calling `mkdir` is not a workaround.

The scripting `NativeHandle` interface below is a subset of the C++ model API.
It does not yet implement `gyldan_core.Handle` or plug into `gyldan.ObjectHandle`,
the generated Python classes or the existing `gyldan.folders` helpers. The
native folder helpers use the same ordinary concept/inheritance/reference model.

Use clean close/context managers. These examples make no physical power-cut
survival claim. See [native validation](../dev-docs/VALIDATION.md) for platform
capabilities and the separately qualified source checkpoints.
