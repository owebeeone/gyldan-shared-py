# Create and reopen a database

```python
from gyldan_shared import Catalog

catalog = Catalog("./data")
with catalog.create("library") as database:
    identity = database.database_id()
    handle = database.get_handle("main")
    print(identity, handle.version)

for info in catalog.databases():
    print(info.name, info.database_id, info.root_journal, info.problems)

with catalog.open(name="library") as database:
    print(database.database_id())  # the same persisted identity

with catalog.open(database_id=identity, read_only=True) as database:
    print(database.get_handle().version)
```

`create` creates; `open` reopens. Repeating `create("library")` refuses a name
collision. If the catalog contains several databases, select one by name or UUID.
Use only one selector per open; a root-journal filename is another supported
selector. Closing the session invalidates its model handles. Open a new session
when needed; do not reuse handles belonging to a closed session.

## Define a concept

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

## Add, read and update records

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
Ordinary Python integers use the signed 64-bit number type; use the bigint tag
for arbitrary-size values. Unicode strings preserve embedded NULs and length.

`records` reads a committed snapshot, including inherited instances. Its
pagination currently scans the concept's identities; it is not an indexed
query API. Pending writes can be inspected with `record(id)` in the transaction.

## Load an earlier version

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
