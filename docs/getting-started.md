# Create and reopen a database

```python
from gyldan import ObjectHandle
from gyldan_shared import Catalog

catalog = Catalog("./data")
with catalog.create("library") as database:
    identity = database.database_id()
    objects = ObjectHandle(database.get_handle("main"))
    print(identity, objects.get_version())

for info in catalog.databases():
    print(info.name, info.database_id, info.root_journal, info.problems)

with catalog.open(name="library") as database:
    print(database.database_id())  # the same persisted identity

with catalog.open(database_id=identity, read_only=True) as database:
    print(database.get_handle("main").get_version())
```

`create` creates; `open` reopens. Repeating `create("library")` refuses a name
collision. If the catalog contains several databases, select one by name or UUID.
Use only one selector per open; a root-journal filename is another supported
selector. Closing the session invalidates its model handles. Open a new session
when needed; do not reuse handles belonging to a closed session.

If open reports `journal_upgrade_required`, use the separate
[journal upgrade command](cli-reference.md#upgrade-a-journal-format) to
create a current-format catalog.

## Generated classes and objects

`gyldan-python` supplies the object layer. The native session and its handles
implement the public Core Py contracts, so `ObjectHandle` needs no backend
specific access. Define a concept from Python annotations, then obtain the class
generated from the object layer's YIDL templates:

```python
from gyldan import ObjectHandle, folders, instance_id, query

class BookDeclaration:
    title: str
    pages: float
    catalog_number: int

with catalog.open(name="library") as database:
    objects = ObjectHandle(database.get_handle("main"))
    folders.install_folders(objects)
    with objects.transaction():
        book_concept = objects.define(BookDeclaration, name="Book")
        folders.allow_in_folders(book_concept)

    Book = objects.get_class("Book")
    with objects.transaction():
        dune = objects.create("Book", name="Dune", title="Dune", pages=412,
                              catalog_number=1 << 100)
        shelf = objects.create("Folder", name="Reading")
        folders.add(shelf, dune)
    assert type(dune) is Book
    assert objects.get(instance_id(dune)) is dune
    print(dune.title, dune.catalog_number, folders.entries(shelf))

    original = objects.get_version()
    dune_id = instance_id(dune)
    with objects.transaction():
        dune.title = "Dune Messiah"
        dune.pages = 500

    books = query(Book)
    print([book.title for book in books.where(
        (books.pages >= 400) & (books.title == "Dune Messiah")
    )])
    print(objects.at(original).get(dune_id).title)  # Dune

with catalog.open(name="library", read_only=True) as database:
    objects = ObjectHandle(database.get_handle("main"))
    print(objects.get(dune_id).title)  # Dune Messiah, read from native files
    print(objects.at(original).get(dune_id).title)  # Dune
```

`str`, `bool`, `float` and `int` annotations declare string, boolean, number and
bigint fields respectively. An `int` annotation means arbitrary-size bigint,
including when its value is small. List, map, reference and default metadata can
be defined through ordinary `concept`/`property` objects, as used by
`gyldan.folders`. Schema changes must commit before their new classes are used.
Generated classes belong to their `ObjectHandle` view; retain instance UUIDs
across sessions and look the objects up again after reopening.
The object package includes its compiled YIDL template assembly and uses the
YIDL/Astichi runtime to generate these wrappers. Installing `gyldan-python`
supplies those runtime dependencies; the example needs no additional YIDL
compilation command.

At the Core Py boundary, values carry explicit `PropertyType` tags. A
`PropertyValue(1, PropertyType.BIGINT)` remains bigint even though it fits in a
normal number, and `PropertyValue(None, PropertyType.CONCEPT_INSTANCE)` remains
a targetless reference distinct from `PropertyValue(None, PropertyType.NULL)`.
For object maps, use `gyldan.KeyMap` with `QueryKey` keys to retain separate
entries for `True`, `1` and `1.0`; a plain Python dictionary collapses those
keys before the provider can inspect them.

Queries send typed condition trees to native Engine. They test stored values,
including pending values flushed by the object transaction; they do not match an
absent field merely because its schema supplies a default. `at(version)` captures
a fixed read-only view. A successful transaction commits once; an exception
rolls back its object edits. Clean close invalidates retained objects and handles.

Run the complete [books example](examples/books.py) with
`python docs/examples/books.py ./new-books-data`. On a platform where catalog
creation is unavailable, use an existing empty compatible native database:
`python docs/examples/books.py ./existing-data --database-id UUID`.

## Record-oriented scripting API

The CLI and existing scripts use the same handle's record-oriented helpers.
The following snippets illustrate that interface on a separate fresh database
without a Book concept. The original runnable version is retained in
[books_scripting.py](examples/books_scripting.py).

### Define a concept

Builtins include `concept` and `property`. Define your ontology with normal
transactions. Here `Book` requires a title, allows an optional page count and
stores an arbitrary-size integer in `catalog_number`:

```python
with catalog.open(name="library") as database:
    handle = database.get_handle()
    with handle.transaction():
        book_concept = handle.define_concept("Book", {
            "title": {"property_type": "string", "required": True},
            "pages": "number",
            "catalog_number": "bigint",
        })
    print(book_concept, handle.change)
```

A type-name shorthand makes an optional property. Types are `string`, `number`,
`bigint`, `boolean`, `null`, `concept_instance` and `unknown`. Definition metadata
can include `required`, `default`, `shape`, `target_concept`, `element_type` and
`value_type`; the engine validates it. `target_concept` names an existing visible
concept. Concept inheritance is `extends=("ParentConcept",)`.

### Add, read and update records

```python
with catalog.open(name="library") as database:
    handle = database.get_handle()
    with handle.transaction():
        dune = handle.create_record("Book", {
            "title": "Dune",
            "pages": 412,
            "catalog_number": {"$bigint": str(2**100)},
        })
    first_change = handle.last_commit
    print(handle.record(dune))
    print(handle.records("Book", limit=20))
    print(handle.records("concept"))  # concept definitions are records too

    with handle.transaction():
        handle.set(dune, "pages", 500)
    print(handle.record(dune)["properties"]["pages"])  # 500
    print(handle.at(first_change).record(dune)["properties"]["pages"])  # 412
    print(tuple(handle.versions()))
```

Writes require a transaction. A successful `with` commits; an exception in its
body attempts rollback and preserves the original exception. Schema errors
refuse the write/commit. Commit failures are propagated: do not blindly retry an
operation whose commit outcome is uncertain. Transactions belong to handles.

Records are plain dictionaries with `id`, `concept`, `properties` for scalar
values and `keyed` for lists of `{key, value}` entries. Explicit null is `None`.
A reference is `{"$ref": "target-uuid"}`; `{"$ref": None}` is a targetless
reference, distinct from null. A bigint is `{"$bigint": "decimal digits"}`.
In this record-oriented interface, bare Python integers use the signed 64-bit
number type; use the bigint tag for arbitrary-size values. Object attributes
instead follow their declared schema type, including `int` declarations for
bigint. Unicode strings preserve embedded NULs and length.

`records` reads a committed snapshot, including inherited instances. Its
pagination currently scans the concept's identities; it is not an indexed
query API. Pending writes can be inspected with `record(id)` in the transaction.

### Load an earlier version

```python
with catalog.open(name="library", read_only=True) as database:
    handle = database.get_handle()
    previous = handle.previous_change()
    if previous is not None:
        old = handle.at(previous)
        print(old.records("Book"))
```

Change numbers are local to the selected handle. `version` includes its ancestry
coordinates. `at(number)` returns a read-only view; it never overwrites current
state or rewinds history. There may be no Book concept in an early version.
`last_commit` records this handle wrapper's last successful commit acknowledgment;
`change` reads the current view and can advance when another writer commits.
Root bootstrap occupies change 1; rolled-back and no-op attempts add no committed
change. Viewing old data and destructively restoring it are different actions;
no destructive restore command is provided.

Core Py handles also expose record and property history. `history`, `previous`,
`last_change_number`, `last_property_change` and `iterator_for` accept an optional
`layer_uuid` to select one visible ancestor. They report that layer's local
changes only, bounded by the ancestor coordinate captured in the receiver's
view. An active transaction or fixed view therefore cannot inspect a newer
ancestor commit. `changed_properties` takes a `LayerChange`, preserving both the
handle UUID and its local number. Numbers from different handles have no shared
chronological ordering.

For the built-in `concept` and `property` records, `last_change_number`
returns `LayerChange(selected_layer_uuid, 0)` when the record is visible in
that layer and has no recorded changes there. This includes a handle that
inherits either record. Bootstrap leaves `history` empty, and a later edit
reports its actual change number in the layer that recorded it.

## Diagnostics

```python
from gyldan_shared import enable_logging, disable_logging

with catalog.open(name="library", log_level="debug") as database:
    print(enable_logging(database, "debug"))
    disable_logging(database)
```

Logs normally append under the database files directory's `logs/`. Set
`GYLDAN_ENABLE_LOGS=debug` for automatic logging, or explicitly use
`log_level="off"` to suppress it. Diagnostics are not the replay journal.
