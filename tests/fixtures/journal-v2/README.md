# Journal format 2 fixture

The preceding Windows format-2 upgrader wrote these journals from the format-1
fixture. The format-2 writer then changed the root record's label and removed
and reinserted map key `a`. The journals use framing 1 and record encoding 2.
The root and live child expose the new order. An earlier root snapshot and a
copy-on-write branch retain their earlier views.

`expected.json` records the producer workspace commit, logical identities,
historical versions, map order and SHA-256 hashes of the closed journals.
