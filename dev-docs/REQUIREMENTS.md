# Initial catalog and logging binding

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
10. This initial surface is native catalog/session management and logging. It
    does not claim the full Core Py Storage/Handle model-provider conformance,
    model transactions/queries, subinterpreters or free-threaded qualification.
