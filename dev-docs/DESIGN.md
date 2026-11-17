# Native Shared Python plugin

`gyldan_shared` is a distinct provider package. The reference Python database
stays in `gyldan-test-py`; the C++ heap provider stays in `gyldan-memory`. The
generic object facade in `gyldan-python` forwards optional logging controls but
neither discovers this plugin nor imports it automatically.

`Catalog` binds an open-path directory. Inventory uses Shared/Catalog; selectors
are delegated to native Shared. Creation uses `Database<>::create`, opening uses
`Database<>::open`, and listing uses `shared::list`. Returned sessions own the
actual native `Storage`, with its normal process/authority/recovery semantics.
No model operations are implemented in Python and no model-handle binding is
claimed by this initial administrative/logging surface.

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
The provider's existing Windows directory-durability refusal is exposed as an
OSError with operation, category and unsupported-capability evidence.
