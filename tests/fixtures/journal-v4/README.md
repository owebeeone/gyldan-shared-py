# Records 4 upgrade fixture

Written on macOS with Shared `96a0045` and the pre-change records-4 Python
extension. The database `four` has Main, an overlay and its copy-on-write
child. Each birth belongs to its immediate parent. Only closed journals
are included. The test recreates the database lock and checks the original
hashes and UUIDs in `expected.json` before exercising the separate upgrader.
