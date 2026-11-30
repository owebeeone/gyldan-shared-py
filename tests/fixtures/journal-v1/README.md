# Journal format 1 fixture

These journal files are a closed catalog produced by the preceding Windows
Gyldan writer, with journal framing 1 and logical record encoding 1. The
fixture records a scalar, a populated list and map, an earlier root snapshot,
a live overlay that adds a list item and map entry, and a copy-on-write
branch whose scalar change is merged back into main.

`expected.json` records the database and record IDs, committed coordinates,
values read by the old writer, and SHA-256 hashes of the original journals.
The SHA-256 of the old writer's native module was
`978c3c818d829cd4556962fb0e9f81f6ba1b15c0d71669dd11d31f6457a49059`.
