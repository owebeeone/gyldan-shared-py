# Native Shared Core Py provider

1. Ship the native file-backed binding as a separate Python plugin. Do not mix
   in the reference or native heap-memory implementation or select a fallback.
2. Delegate create, list and open to actual Shared/Catalog entry points. Preserve
   database IDs, root journal names and named catalog problems. Accept explicit
   ID, name or root-journal selection; reject conflicting selectors.
3. Own native sessions and logging controls explicitly with C++ construction and
   destruction. Retaining a logging control must not retain the database owner.
4. Expose default-directory and caller-directory logging functions. Create
   missing log directories and append the full root-journal filename plus `.log`.
5. Parse `GYLDAN_ENABLE_LOGS` only in the Python plugin at create/open. Explicit
   per-session settings override it. Do not put environment policy in C++ Log.
6. Start the native worker on enablement. Capture fields on the producer; neither
   formatting nor delivery may execute Python. Release the GIL during blocking
   native operations, draining and joining.
7. Disable drains and joins and allows later re-enable. Database close and normal
   interpreter-exit cleanup are terminal and idempotent. No thread is launched
   merely by importing the plugin. Forced termination has no cleanup guarantee.
8. Preserve actual native I/O and platform-capability refusals. Never invent file
   contents, bypass missing durability or emulate Shared with the memory provider.
9. Build installable native wheels and exercise installed packages through GCI
   on the configured Windows, Mac, WSL and Pi environments in Debug and Release.
10. Sessions implement Core Py `StorageIf` and handles implement `Handle`,
    `ConceptInstance`, `ConceptBuilder` and `QueryCursor` contracts through native
    Shared/Core/Engine. Preserve typed values and keys, immutable schema/query
    metadata, combined `PropertyReading` cache tokens, committed and pending
    views, lifecycle guards, transactions, single-parent COW/overlay handles,
    merge, store properties and per-layer history. Multiple-parent handle
    inheritance remains explicitly unsupported under current CORE-144.
11. Ship user documentation and a runnable example under `docs/`, plus an
    argparse CLI (`gyldan-shared` and `python -m gyldan_shared`). Modifications
    are atomic transactions; historical reads are read-only, not restoration.
    Preserve JSON value/reference kinds and return nonzero on errors. Exercise
    creation/reopening, schema/data, folders, rollback and history through the
    actual installed native wheel; never use a reference-memory fallback.
12. Run `gyldan.ObjectHandle`, YIDL generated classes, typed attribute/collection
    access, generic object queries and `gyldan.folders` without provider-private
    access. Keep the existing record-oriented scripting and CLI API compatible.
    Model algorithms, validation and query evaluation belong to native Engine;
    Python adapts public contracts and transports typed values and descriptors.
13. Exercise reusable Core Py model/query and current single-parent layer cases
    plus generated Book objects, folder references, typed bigint/null-reference
    distinctions, heterogeneous keys, reading-cache freshness, rollback, retained
    closed objects and persistent reopen/history through real Shared sessions on
    Windows as well as POSIX. Public UnitFiles fixture creation may prepare an
    existing native database; never treat it as production creation qualification.
14. Keep qualification claims tied to recorded source and observed results.
    Subinterpreter/free-threaded support and physical power-cut survival require
    separate qualification; neither follows from provider conformance tests.
15. Expose Engine's detached migration preparation and assessment through Core
    Py. Retain provider-issued capture state and stream typed report rows. Run
    Python callbacks with the GIL held and connection locks released. Preserve
    caller report exceptions and cancellation. Refuse reentrant provider
    mutations, including buffered builder edits and calls from another
    provider's Python callback. Expire detached record views when the
    invocation returns. Session close abandons pending writers even when an
    assessment callback is still running.
16. Expose native transaction origin, migration vocabulary installation and
    active-transaction conversion through Core Py. Preserve native capture
    identity for direct property reads, graph projections and cursor rows.
    Advance native cursors as their Python iterators consume rows. Suspend
    connection locking at Python runner entry and reacquire it before native
    work resumes, after any concurrent storage close has withdrawn its writer.
    Report conversion failures as Core Py `MigrationFailed` with their
    migration, receiving handle, record, phase, and affected property and key
    when available. Preserve the original Python exception as the cause.
