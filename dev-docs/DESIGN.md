# Native Shared Python plugin

`gyldan_shared` is a distinct provider package. The reference Python database
stays in `gyldan-test-py`; the C++ heap provider stays in `gyldan-memory`. The
generic object facade in `gyldan-python` forwards optional logging controls but
neither discovers this plugin nor imports it automatically.

`Catalog` binds an open-path directory. Inventory uses Shared/Catalog; selectors
are delegated to native Shared. Creation uses `Database<>::create`, opening uses
`Database<>::open`, and listing uses `shared::list`. Returned sessions own the
actual native `Storage`, with its normal process/authority/recovery semantics.
Model algorithms remain in C++. Sessions implement Core Py `StorageIf` and return
Core Py `Handle` wrappers. `core_provider.py` adapts instances, atomic builders,
typed values, schema descriptors, captured queries, combined readings, history,
single-parent child handles and merge through the native bridge. The wrapper
also retains `NativeHandle`'s record-oriented scripting API through
`native/model_bridge.h`, preserving scripts and the CLI. Python convenience
helpers do not implement persistence, validation, query evaluation or history.

Each native model capsule pairs a Core Handle with its owning connection.
Calls reject foreign-session capsules and closed sessions. Python handles retain
their database wrapper. Arguments are converted while holding the GIL; native
work releases it and serializes with connection close. Return values own their
data and are converted only after restoring the GIL. The committed record-list
path captures a fixed view before scanning and materializing records.

The argparse CLI uses the same public native scripting API. Read commands open
read-only sessions; writes use one explicit transaction. JSON validation precedes
opening for schema/data inputs. Modifying commands print their own successful
commit acknowledgment, not a potentially newer live change. Historical commands
never publish a restore. Tagged references and bigint values preserve their
distinct kinds across JSON/Python/C++ boundaries.

The Core Py adapter converts every value with an explicit type tag; small bigint,
null and targetless reference remain distinct. Keyed entries cross the boundary
as ordered pairs, preserving boolean, integer, float and text key identities
that a raw Python dictionary could collapse. Condition trees are translated to
native query objects and evaluated by Engine. Query membership and immutable
metadata capture one view, while returned instances retain the originating
handle's live/pinned semantics required by Core Py.

Schema descriptor graphs contain ordinary owned Core Py dataclasses. A combined
reading includes the scalar/default or collection, reference class metadata and
a captured version/transaction/revision token. A matching cached reading can be
returned unchanged only after native lifecycle and view checks; changed views
must refresh it. Committed reads and `snapshot(committed=True)` exclude staged
transaction edits; a default snapshot captures the pending view when one exists.

`gyldan.ObjectHandle` consumes those public Core Py contracts unchanged. Its YIDL
templates produce the Python Book and inherited FolderEntry classes, while
attribute writes and collection deltas use native transactions. Generic folder
helpers use ordinary concept inheritance and UUID-keyed references. Native
single-parent COW and overlay handles implement the current CORE-144 contract;
multiple-parent lists receive a named unsupported refusal and are never truncated.
The object package ships the compiled template assembly with provenance checked
by its generator tool. Runtime class generation still uses the released
YIDL/Astichi runtime; compiling the assembly in advance does not remove those
runtime dependencies or imply handwritten substitute wrapper classes.

History selection remains native. A `layer_uuid` selects one receiver-visible
ancestor, bounded by that ancestor's captured version coordinate. History rows
and changed-property results retain their layer UUID; local counters from
unrelated handles are never sorted into a synthetic global timeline. Fixed and
transaction-pinned views preserve their ancestor cutoffs.

The CPython module owns typed C++ objects behind named capsules. Every capsule
has a destructor. Logging controls acquire `Storage::logging_owner()` rather
than retaining the Storage itself. A session can release database resources
while an independently retained control still exposes drained delivery counts.
Closed controls cannot restart a worker. Python wrappers retain the extension
module while capsules can call its functions.

The Python plugin parses the environment at create/open, then passes explicit
logging settings to native Shared before its recovery phase. Native records
own captured values; callbacks and Python objects never enter the queue.
Runtime, destination routing, worker and native append semantics are unchanged
from gyldan-log/Shared. Native operations restore the GIL before translating
C++ exceptions or constructing Python results.

Both explicit enable functions register the lightweight logging control for
normal interpreter-exit cleanup. The cleanup closes admission, drains and joins
all controls without launching Python threads. Explicit disable, close, exit
cleanup and native destructor cleanup are idempotent. Later attempts to enable
after terminal close or interpreter cleanup fail normally. No extension-library
unload callback is used to perform late joins.

The only CPython include adaptation is `native/python_api.h`: macro push/pop
selects the release Python ABI supplied by standard Windows Python while
preserving the C++ build's Debug settings. No OS APIs or preprocessor
conditionals appear in the bridge. OS-specific file work remains in Files.

The extension is CPython-specific and wheel tags reflect the actual interpreter
and architecture. Subinterpreter/free-threaded qualification is not claimed.
The provider inherits Files' qualified local Windows NTFS directory barrier.
Unsupported Windows filesystems/routes still expose an OSError with operation,
category and unsupported-capability evidence. See
[fresh-creation validation](WINDOWS_CREATION_VALIDATION.md). Files owns the OS
qualification and barrier sequence; the Python bridge contains no filesystem
policy.
