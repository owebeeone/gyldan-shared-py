# Format-1 journal lifecycle fixture

The original Windows Gyldan writer produced these journals. The native
module SHA-256 is
`978c3c818d829cd4556962fb0e9f81f6ba1b15c0d71669dd11d31f6457a49059`.
They use framing 1 and logical record encoding 1.

- `empty-v1.jrnl` records a database closed before its first handle access.
- `lifecycle.jrnl` records two selected merges and a separate adopted empty
  child. One COW merge source sorts before the root UUID and one after it.
  For each merge, three parent-only writes come between the child write and
  the merge. The child closes after the merge.
- The prepared child's empty journal and its parent's earlier journal image
  reproduce interruption between writing the child header and committing the
  adoption. `orphan-with-commit.bin` contains that same child's journal after
  committing a write. Substituting it reproduces an orphan with committed
  history.

`expected.json` records the database and record IDs, transaction identities,
merge changes, and original journal hashes.
