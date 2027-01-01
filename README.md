# gyldan-shared-py

The Python provider for Gyldan's native, file-backed Shared database, catalog and
diagnostic logging. It implements the Core Py storage/handle interfaces and runs
`gyldan.ObjectHandle`, generated Python classes, queries and folder helpers over
the existing C++ Shared implementation.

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

### Opening a known child

Use `database.get_handle().child_by_id(child_uuid)` for an overlay or
copy-on-write handle registered directly under Main. For nested handles
repeat the lookup on each parent. A missing, foreign or indirect child
raises `NotThere`. The returned handle follows the open database session
and its access mode. Use `child.snapshot(committed=True)` to pin a read.

For navigation, `database.handle_relationships()` returns a tuple of
`(handle_id, parent_ids)` pairs with Main first. IDs are UUID strings.
The first parent of each child owns its registration. Follow that path with
`child_by_id()` when a user selects a handle. Listing reads committed parent
registries without opening every leaf. Refresh the list after structural
changes. Use `iterator()` when you need the opened handles themselves.

### Live query notifications

`gyldan_shared.live.watch_children(catalog, session, select)` watches a
dynamic set of direct children. The selector takes a committed Main
snapshot and returns an immutable selection key and child UUIDs. It can
run on the monitor thread. The caller owns the session and keeps it open
until the context ends.

For a history projection, pass a selector returning `HistoryColumn` objects
to `watch_history`. Each column names a direct child, an instance, a scalar
marker and a scalar field. Set `first` to the local change that creates the
record and both properties. Every marker transition contributes one field
value, even when a reader receives several commits in one notification.

```python
from contextlib import closing
from gyldan_shared.live import HistoryColumn, watch_history

def select(head):
    for item in head.records("PublishedMeter"):
        fields = item["properties"]
        yield HistoryColumn(fields["child"], fields["meter"], "sequence", "reading")

with closing(watch_history(catalog, session, select, stop)) as results:
    for result in results:
        for column, rows in result:
            display(column, rows)
```

`stop` is a threading event. Each result contains all selected columns
with their ordered pairs of local change number and PropertyValue.
Unchanged projections produce no new delivery. A change in Main can add
or withdraw a column. Each child has its own committed version, with no
cross-child transaction implied. Errors propagate to the consumer.

`Catalog.open_changes` checks the handle's committed version after directory
activity and on the configured interval. On macOS, native Shared writers
also signal the handle after publication. A live query in the same process
or another local process can wake while the journal remains open. Use the
matching Shared and Core Python builds on the reader and rebuild native
writers for prompt delivery.

A signal only requests a check. Updates may coalesce. The timer covers
missed signals and older writers. Set `notify=False` for timer-only checks.

### Handle tree sizes

Each handle chooses its B+ node capacity and radix node width when created.
Both settings accept integers of at least `2`, subject to the working copy's
segment capacity and the storage format's arithmetic limits. Radix widths
may be odd or otherwise differ from powers of two. The defaults are B+
capacity `14` and radix width `32`. A child chooses its own sizes independently
of its parent.

```python
from gyldan_core import HandleEnum

with catalog.create("custom-layout", bplus_node_size=33, radix_node_size=5) as database:
    root = database.get_handle("main")
    child = root.create_handle(HandleEnum.COW, bplus_node_size=2, radix_node_size=3)
    child_id = child.get_id()
```

Every numbered segment in a working copy uses the layout recorded in that
copy's version 4 root header. The CLI accepts
`create --bplus-node-size 33 --radix-node-size 5 <name>`.

When journal recovery builds a fresh working copy, a read-write open can
choose a common layout for every rebuilt handle. Pass a `default_tree_layout`
with named sizes. This requires no handle IDs. A read-write open detects
incompatible root and numbered-segment headers and rebuilds from a supported
journal when the affected handle opens. A read-only session holds the format region of the
database's `-open.lock` file shared. If a client holds that region, open
returns `busy`. Close that client and retry. Close clients from earlier
alpha builds before the first upgrade to the advisory region protocol.

```python
from gyldan_shared import TreeLayout

layout = TreeLayout(bplus_node_size=5, radix_node_size=732)
with catalog.open(name="custom-layout", default_tree_layout=layout) as database:
    pass
```

For a specific rebuilt handle, supply an override using its recorded UUID
with `replay_tree_layouts={child_id: TreeLayout(bplus_node_size=3, radix_node_size=2)}`.
The override takes priority over the common layout. When neither is supplied,
fresh replay uses the readable predecessor's layout or, if there is no
readable predecessor, the built-in sizes. Ordinary reopen, replay into an
existing working copy, and resuming activation of a prepared copy use that
copy's existing layout. Journal version 1.0 carries logical changes
independently of the selected tree layout.

Creation inherits Files' platform capabilities. Local Windows NTFS supports
fresh durable recursive-directory creation with ordinary directory write
permissions. ReFS and unqualified Windows routes still refuse it, exposing
`operation == "sync_folder"` and `unsupported_capability == True`.
See [Windows creation validation](dev-docs/WINDOWS_CREATION_VALIDATION.md) for
fresh typed-object and independent-process evidence and its limits.

Sessions implement `gyldan_core.StorageIf`; `database.get_handle("main")` returns
a Core Py handle suitable for `gyldan.ObjectHandle`. The handle also retains the
record-oriented scripting methods used by the CLI. Typed values, condition trees,
captured query metadata, schema, combined cached readings, transactions, history,
single-parent COW/overlay handles and merge delegate to native Core/Engine.
Multiple-parent handle inheritance remains an explicitly unsupported native
capability under CORE-144. The object layer and its YIDL generated class templates
remain in the separate `gyldan-python` package; this provider supplies persistence.
That package ships the compiled YIDL template assembly and uses the YIDL/Astichi
runtime to generate wrapper classes from each view's validated schema facts.
Applications install `gyldan-python` and its runtime dependencies; they do not
need to compile a Book-specific YIDL file before using `ObjectHandle`.

```python
from gyldan import ObjectHandle, query

with catalog.open(name="example") as database:
    objects = ObjectHandle(database.get_handle("main"))
    class BookDeclaration:
        title: str
        catalog_number: int  # int annotations declare arbitrary-size bigint.

    with objects.transaction():
        objects.define(BookDeclaration, name="Book")
    Book = objects.get_class("Book")
    with objects.transaction():
        dune = objects.create("Book", title="Dune", catalog_number=1 << 100)
    assert type(dune) is Book
    books = query(Book)
    print([book.title for book in books.where(books.title == "Dune")])
```

Core Py preserves explicit value types: `PropertyValue(1, PropertyType.BIGINT)`
stays bigint, and targetless references stay distinct from null. Use `QueryKey`
and `gyldan.KeyMap` when a map must contain Python-equal keys such as `True`, `1`
and `1.0` together. Historical counters belong to individual handles; use the
history APIs' `layer_uuid` selector to inspect one ancestor within the captured
view's cutoff rather than comparing unrelated counters.

## User guide and CLI

See [the user guide](docs/README.md), [Python examples](docs/getting-started.md),
[folders](docs/folders.md), [worked CLI examples](docs/cli-examples.md) and
[CLI reference](docs/cli-reference.md). The [books example](docs/examples/books.py)
defines generated classes, writes native files and verifies objects, folder
membership and historical reads after closing and reopening. The original
[record-oriented example](docs/examples/books_scripting.py) is also retained.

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
the filesystem creation capabilities, JSON value tags and transaction rules.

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
python -m pip install ../gyldan-python
python -m pip install .
cmake --preset debug
cmake --build --preset debug --parallel 1
ctest --preset debug
```

With installed Python tests enabled, the build prepares the wheels and test
environment for that configuration. CTest reuses them, so changing the test
fixture filesystem does not rebuild the wheels.

On slower machines, configure `GYLDAN_SHARED_PY_TEST_TIMEOUT` to give CTest
enough time to run the installed native Python suite, including the complete
seeded stress tests (for example, `-DGYLDAN_SHARED_PY_TEST_TIMEOUT=7200`).
Wheel preparation runs during the build and uses the enclosing build command
or GCI task's separate deadline.
POSIX stress-test workers also need an open-file budget of at least 8,192 for
the retained native history mappings. Set the budget on the worker process;
the library does not change application limits. See the validation record for
the measured live-history resource demand and the tested worker settings.

Source builds use sibling C++ repositories or an installed `gyldan-shared`
CMake package. Set `GYLDAN_DEPENDENCY_ROOT` / `CMAKE_PREFIX_PATH` as needed.
Tests build real wheels, install them with `gyldan-python` and the
`gyldan-test-py` reference provider into an isolated environment, and use
public UnitFiles APIs to seed an existing native database on every platform.
Migration tests compare Shared against the reference provider; importing
`gyldan_shared` itself must still leave `gyldan_testing` unloaded.
Provider-neutral model, query and single-parent history cases run against
actual Shared, alongside generated-object, folder, typed-key, reading-cache,
close/reopen and CLI regression tests. The fixtures do not invent database
bytes or bypass the production creation contract. Separate fresh-path tests
call `Catalog.create` and run the books example with absent ancestors; local
NTFS requires success and ReFS requires the precise unsupported refusal. See
[validation](dev-docs/VALIDATION.md).

### Fixed overlay read regression check

The default suite runs `tests/test_overlay_read_cost.py`. It keeps two snapshots
fixed while adding 100 unrelated commits to Main, then compares reads of the
same scalar field on Main and an overlay. The median of five paired timing
ratios must stay below 20. This broad limit catches severe regressions across
different machines. JUnit reports include the initial overlay time, both final
times in nanoseconds per read and the final ratio.

For a release comparison, run the test with `--junitxml=reference.xml` on
the reference build. Pass its `fixed_read_overlay_ns` value as
`--fixed-read-baseline-ns=NS` on the candidate. This additional check fails
above a 5% increase. Use the same host, volume, Python and build configuration
with other heavy work stopped. The comparison uses the overlay after all
100 commits in both builds.

The default suite also reopens a catalog and reads 521 matching records
out of 1,563 in 50-row pages, projecting 13 scalar fields. It checks all
results and limits cold time to ten times the repeat time. Together, both
reads must take at most 1.5 times the time to write the records, so a
regression affecting both reads cannot hide behind their ratio. For a same-host
5% gate, pass the reference JUnit property `cold_projection_seconds` as
`--cold-projection-baseline=SECONDS` to `tests/test_cold_projection.py`.

### Opt-in performance measurement

The regular pytest suite collects `tests/test_performance.py` but skips it unless
`--run-performance` is supplied. In an environment with the Shared Py and Python
object-layer wheels installed:

```sh
python -m pytest -q -s tests/test_performance.py --run-performance
```

Each of two cases creates 1,000 typed objects, each with a freshly computed,
distinct integer and string: `one-transaction` inserts all objects in one
transaction; `separate-transactions` commits each object separately. It reports
creation time, commit time, total time, records per second and fields per second
(two fields per record), both on stdout (`-s`) and as JUnit
testsuite properties when `--junitxml=results.xml` is supplied. The commit phase
includes the object facade's transaction flush and native commit. Integer values
run from 1,000 to 1,999; strings have the form `record-00000000`. Each case creates
a fresh database through Python's `Catalog.create`, using production defaults
(not the small-segment regression fixture). It requires a filesystem supporting
fresh native creation; Windows cases skip on volumes other than local NTFS.
Database/schema setup and full close/reopen readback checks are
outside the timed section. There is no timing threshold. Use a Release
native build for representative timings and record its build configuration with
the results.
