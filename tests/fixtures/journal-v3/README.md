# Records 3 upgrade fixture

These framing-1 journals were written by the Windows bytes-capable alpha
Shared provider before the mixed-parent implementation. The writer's native module has SHA-256
`667580bfd96d0b1f346fcb1f2ab757f85054065dd0d04a954c60474f256afb45`. The fixture contains only closed
journals. expected.json contains the SHA-256 digest of each file and the
values captured through that writer before conversion.

- legacy contains the overlay chain R → B → D. B writes x, z and a keyed
  score. B merges only z into R. R then rewrites x and the score, and D
  writes an unrelated title. The fixed D view hides both root rewrites.
  The expected results include lookup, map enumeration, a query, and the
  effective history of x. The root also contains a byte-string store value.
- migrations publishes a duration conversion and applies it to one record.
  The expected rows include the migration attestations, source coordinates
  and read evidence captured before conversion.
- retention uses a root and an overlay with a validator-tightening migration.
  The overlay commits a receipt containing an invalid value retained by the
  old policy. The evidence includes its two-layer source capture.
- conflict predates structural admission checks. A root creates Instrument
  and a record. An overlay defines a text sample, then the root defines a
  numeric sample. The inherited record has no local sample value.

The `branch-before-source-revision.bin` negative control contains the same
branch's original common and kind headers plus the two genuine initial end
slots encoded by Journal at that file's beginning position. It contains zero
transactions. Substituting it after conversion isolates missing source
evidence from invalid framing or a missing unit journal.
