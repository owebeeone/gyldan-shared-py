# CLI reference

## Invocation

```text
gyldan-shared [GLOBAL OPTIONS] COMMAND [COMMAND OPTIONS]
python -m gyldan_shared [GLOBAL OPTIONS] COMMAND [COMMAND OPTIONS]
```

The two entry points are equivalent. Global options precede the command.
Use `gyldan-shared --help` or `gyldan-shared COMMAND --help` for generated help.
Help does not open storage or load the native extension.

| Global option | Default | Meaning |
| --- | --- | --- |
| `--catalog PATH` | `.` | Catalog directory containing native database files. |
| `--database NAME` | Unset | Select a database by name; omission requires an unambiguous catalog. Not used by `create` or `databases`. |
| `--handle NAME_OR_UUID` | `main` | Root label or existing child UUID for model operations. |
| `--log-level LEVEL` | Environment policy | `off`, `trace`, `debug`, `info`, `warning`, `error` or `critical`. Explicit settings override `GYLDAN_ENABLE_LOGS`. |
| `--max-decode-items N` | 500,000 | General CBOR tree item budget per record or commit. Directly decoded encoding 5 decision rows are excluded. |
| `--max-decode-record-bytes N` | 16 MiB | Encoded size limit per logical record or commit. |
| `--max-decode-string-bytes N` | 8 MiB | Byte-string payload limit within a logical record or commit. |
| `--max-pending-transactions N` | 1,000,000 | Maximum number of pending transactions in each journal reader or writer. |
| `--max-pending-record-bytes N` | 2,147,483,648 (2 GiB) | Combined charged record bytes for pending transactions in each journal reader or writer. |
| `-h`, `--help` | — | Display help and exit. |

The pending limits take positive integers. Charge is encoded record length
plus 64 bytes per record. A commit or rollback releases its pending charge.
These settings apply for the session. In Python, pass `max_pending_transactions`
and `max_pending_record_bytes` to `Catalog.create`, `Catalog.open`, or
`Catalog.open_changes`.

## Commands

| Command | Arguments and options | Result |
| --- | --- | --- |
| `create` | `NAME [--bplus-node-size N] [--radix-node-size N] [--allow-best-effort-directory-creation] [--quiet-warnings]` | Create a database, initialize its root and return `database_id`, `name`, `version`. |
| `databases` | None | Inventory array: `name`, `root_journal`, `database_id`, `problems`. |
| `info` | None | Selected database's `database_id` and current handle `version`. |
| `handles` | None | Every handle's `id` and `parents`, starting at Main. |
| `handles-unused` | None | IDs of handles that have no children and that nothing has open. |
| `handle-status` | `UUID` | `state` is `active`, `waiting`, `deleted` or `unknown`. `operation_id` is set while waiting. |
| `handle-delete` | `UUID [--wait SECONDS]` | Permanently delete a handle and its files. `waiting` means something still has it open. Main and handles with children are refused. |
| `versions` | None | Receiver-local committed change numbers, newest first. |
| `concepts` | `[--at CHANGE_OR_PREVIOUS] [--limit N] [--offset N]` | Records belonging to builtin `concept`. |
| `list` | `CONCEPT [--at CHANGE_OR_PREVIOUS] [--limit N] [--offset N]` | Records of the named concept, including inherited instances. |
| `show` | `UUID [--at CHANGE_OR_PREVIOUS]` | One record. |
| `define` | `NAME [--properties JSON \| --properties-file PATH] [--extends CONCEPT ...]` | Create a concept and attach its property definitions in one transaction. Repeat `--extends` for each parent. |
| `add` | `CONCEPT (--values JSON \| --file PATH)` | Create one record with scalar initial values. |
| `set` | `UUID (--values JSON \| --file PATH)` | Update the supplied scalar properties atomically. Unspecified properties are untouched. |
| `remove-property` | `UUID PROPERTY [--key JSON]` | Remove a scalar value, or the specified keyed value. |
| `folders-install` | None | Install FolderEntry and Folder schema once. Existing/conflicting names are refused. |
| `folder-create` | `NAME` | Create a Folder record with that name. |
| `folder-add` | `FOLDER_UUID ENTRY_UUID` | Add a reference to a compatible folder entry, keyed by its UUID. |
| `folder-remove` | `FOLDER_UUID ENTRY_UUID` | Remove that membership without deleting the entry. |

Notation: `[]` means optional; `|` selects one alternative. For `add` and `set`,
exactly one of `--values` or `--file` is required. `define` defaults to an empty
property-definition object and accepts at most one definition input option.
All file inputs are UTF-8 JSON objects.

For `create`, each node size is an integer of at least `2`. B+ defaults to `14` and
radix defaults to `32`. The root retains these settings across reopen and
journal rebuild.

### Listing and history options

| Option | Default | Meaning |
| --- | --- | --- |
| `--at CHANGE_OR_PREVIOUS` | Current committed view | Nonnegative handle-local change number, or literal `previous`. Supported by `concepts`, `list` and `show`. |
| `--limit N` | All remaining records | Nonnegative maximum number of returned records; zero returns an empty array. |
| `--offset N` | `0` | Nonnegative number of identities to skip. |

Listing captures a committed snapshot and currently scans concept identities;
pagination does not imply indexed execution. `previous` selects the transaction
before the current one in the selected handle. It does not mean the last change
to that particular record and does not cross into another handle's transaction
sequence. Early versions may precede a concept or record's creation.

`--at` produces a read-only historical view. It never restores, deletes or
overwrites the current database. The `version` field in `info` is a canonical
captured-graph text token. In Python, decode it with
`gyldan_core.Version.from_text(info["version"])`. The resulting Version
retains each occurrence's captured ancestry and cutoff. Its `layers`
property gives the derived precedence coordinates.

### Schema and values

Property definitions can be type-name strings or metadata objects:

```json
{
  "title": {"property_type": "string", "required": true},
  "pages": "number",
  "author": {"property_type": "concept_instance", "target_concept": "Person"}
}
```

Type names are `string`, `bytes`, `number`, `bigint`, `boolean`, `null`,
`concept_instance` and `unknown`. Shorthand properties are optional. Metadata
also accepts `default`, `shape`, `element_type` and `value_type`; native Engine
validation remains authoritative. Reference targets name visible concepts.

Record values support JSON scalars and explicit tagged values:

| JSON value | Stored kind |
| --- | --- |
| `"Dune"` | Text |
| `412` | Signed 64-bit integer number |
| `1.5` | Floating-point number |
| `{"$real":"7ff0000000000000"}` | Nonfinite floating-point number (here, positive infinity) |
| `true`, `false` | Boolean |
| `null` | Explicit null |
| `{"$bigint":"1267650600228229401496703205376"}` | Arbitrary-size integer |
| `{"$bytes":"AP8="}` | Two bytes with values 0 and 255 |
| `{"$ref":"target-uuid"}` | Reference |
| `{"$ref":null}` | Targetless reference, distinct from null |

For an arbitrary-size integer, use the bigint tag rather than a bare JSON
integer. The CLI rejects duplicate JSON field names, bare NaN or Infinity
constants, and JSON numbers that overflow to infinity.

The `$bytes` tag uses canonical padded base64. Use `{"$bytes":""}` for an
empty bytes value. The tag can appear in `add` and `set` values and in a
property default in `define`.

The `$real` tag carries the exact nonfinite IEEE 754 binary64 bits as 16
hexadecimal digits, most significant byte first. For example,
`{"$real":"fff0000000000000"}` is negative infinity. This representation
preserves the sign and payload of stored NaNs. It can be read back into an
`add` or `set` value or used as a property default in `define`. Finite
floating-point values use ordinary JSON numbers.

Arbitrary nested JSON documents are not implicitly stored as text or
converted into database objects. `remove-property --key` accepts JSON scalar
keys and tagged infinities. NaN is unsupported as a key.
For example, in a POSIX shell:

```sh
gyldan-shared --catalog ./data --database library remove-property FOLDER_UUID entries --key '"ENTRY_UUID"'
```

For folder membership, `folder-remove FOLDER_UUID ENTRY_UUID` avoids this quoting.

## Output and transactions

Successful commands write JSON to stdout. Records have this shape:

```json
{
  "id": "record-uuid",
  "concept": "Book",
  "properties": {"title": "Dune", "pages": 412},
  "keyed": {}
}
```

Keyed properties contain arrays of `{"key": ..., "value": ...}` under their
property names in `keyed`. Tagged values retain the same representation on read.

Modifying model commands return `{"id": ..., "change": ...}`. `id` is null for
schema installation, property removal and membership changes. `change` is that
operation's successful commit acknowledgment; a no-op may leave it unchanged.
Every modifying model command uses one transaction. A body failure attempts
rollback. Commit failures propagate; do not blindly retry an uncertain commit.

| Exit code | Meaning |
| --- | --- |
| `0` | Success or help displayed. |
| `1` | Operation/input failure reported to stderr. |
| `2` | Argparse command-line usage error. |

Creation requires the supported directory barrier by default. Pass
`--allow-best-effort-directory-creation` to allow the local ReFS route. It
flushes directories before and after publishing the database files and warns on
stderr that the directory may be lost after a crash. Add `--quiet-warnings`
to suppress that message. Errors still go to stderr and the success result
is still JSON on stdout. Other unqualified Windows routes remain unsupported.
If an error says the files were published before the final flush failed, check
the catalog before retrying.
Instance deletion, bulk import, general condition expressions, child
creation/merge commands and destructive version restoration are not exposed.

See [worked examples](cli-examples.md), the [CLI guide](cli.md), and
[folder semantics](folders.md).

## Upgrade a journal format

```text
gyldan-journal-upgrade SOURCE DESTINATION [--database NAME] [--rebuild-segments] [--offline-copy]
    [--max-decode-items N] [--max-decode-record-bytes N] [--max-decode-string-bytes N]
    [--max-pending-transactions N] [--max-pending-record-bytes N]
    [--segment-size BYTES] [--bplus-node-size N] [--radix-node-size N]
```

Run this command when opening a catalog reports `journal_upgrade_required`
or prints “Journal record format requires an upgrade. Run
gyldan-journal-upgrade.” Close the source database before running the command.
Pass the catalog directory that contains `.gyldan` as `SOURCE`, and choose a
new directory outside the source catalog under an existing parent for
`DESTINATION`. The command processes
every database in that directory by default. Use `--database NAME` to select
one database. By default, the destination becomes available after the converter
validates and writes every selected database's journals.

Allow space on the destination volume for temporary copies of translated
records and commits alongside the output journals. The converter uses a
private scratch file under the destination parent during model validation.
It discards that file on exit. The direct records-4 rebuild path skips
this step. Memory still depends on the largest decoded change, number of
changes, dependency metadata and replay model.

The upgrader attempts to sync destination directories on every filesystem.
When directory sync is unavailable, it uses best-effort publication and still
flushes the journal files. Keep the source until you verify the new catalog.

```text
gyldan-journal-upgrade ./old-data ./upgraded-data --database library
```

The converter uses an exclusive database-open lock for each ordinary source.
Use `--offline-copy` for a complete journal copy that stays unchanged
throughout conversion and may lack lock files. The converter still checks
existing locks in this mode and creates no source lock files. It writes
converted journals into the separate destination. The source
catalog remains available to its original Gyldan release. For each database,
the first writable open of the new catalog rebuilds the root handle from the
converted journals. Child handles rebuild when first accessed in a writable
session. Pass `--rebuild-segments` to rebuild every handle in every selected
database before the command returns. A database that has never had a handle
keeps its empty journal until the first handle access.

When all selected databases use records 4, `--rebuild-segments` converts
journals in a private directory beside the destination. It checks framing
and reconstructs structural registrations during the copy. Recovery then
validates the model while building the segments. Only a successful rebuild
publishes the catalog. If recovery fails, the command discards its private
copy. Resolve the reported issue and rerun the upgrade from the source.

For other versions and mixed catalogs, conversion validates the model
before publishing the journals. If eager recovery then fails, retry by
opening the destination for writing. If journal conversion itself is
interrupted, use a new destination when retrying conversion.

Update all readers before writing wider transactions. The journal stays
at encoding 5. Older alpha readers including RC2 may refuse a wide commit
with their default item budget. This version reads the replay decision
table directly. Its array counts once toward the tree budget. Other
fields, including creation IDs and map activations, still count normally.
The encoded byte limit and memory needed for typed decisions still apply.

The converter and journal recovery default to 500,000 tree items per
logical record or commit, 16 MiB for the encoded document, and 8 MiB per
byte-string payload. Older alpha journals can exceed these budgets. If conversion
or recovery reports a decode limit, retry with the reader flag named in the
error. These flags apply during `--rebuild-segments`. For later recovery,
pass the same settings to `gyldan-shared` or the corresponding keywords
`max_decode_items`, `max_decode_record_bytes`, and `max_decode_string_bytes`
on `Catalog.open()`. For values that require larger segments, use
`--rebuild-segments --segment-size BYTES` during conversion. To rebuild a
journal-only destination later, pass `segment_size=BYTES` to `Catalog.open()`
along with the required read settings.

The reader options do not raise the native frame or nesting limits. New
Shared journal writes must fit the default replay budgets, regardless of the
read options used to open the database.

The converter also accepts `--max-pending-transactions N` and
`--max-pending-record-bytes N`, with the same defaults as `gyldan-shared`.
These limits apply to reading the old journals, writing translated records,
and recovering segments with `--rebuild-segments`. If a pending limit is
exceeded, retry with a higher value for the flag named in the error. Use the
same settings when opening the upgraded catalog for later recovery.

`--segment-size`, `--bplus-node-size`, and `--radix-node-size` set the
converter's temporary model layout and the layout of every handle rebuilt
with `--rebuild-segments`. They default to 4 MiB, 14, and 32. Segment size
is a supported multiple of 65,536 bytes. Both node sizes must be integers
of at least 2 and fit the segment. A journals-only destination can use those
settings again when you recover it.

```python
from gyldan_shared import Catalog

with Catalog("./upgraded-data").open(name="library") as database:
    for handle in database.get_handle().iterator():
        print(handle.get_id())
```

To select the layout for a later writable recovery, pass the capacity and
default layout on open.

```python
from gyldan_shared import Catalog, TreeLayout

with Catalog("./upgraded-data").open(
    name="library",
    segment_size=524288,
    default_tree_layout=TreeLayout(bplus_node_size=9, radix_node_size=48),
) as database:
    for handle in database.get_handle().iterator():
        print(handle.get_id())
```

| Source journal framing | Source logical records | Result |
| --- | --- | --- |
| 1 | 1 | Converted to framing 1, records 5, with positions assigned to legacy map keys. |
| 1 | 2 | Converted to framing 1, records 5, preserving recorded map positions. |
| 1 | 3 | Converted to framing 1, records 5, preserving byte strings, captured chains and migration attestations. |
| 1 | 4 | Converted to framing 1, records 5, retaining mixed-parent captures and merge evidence. |
| 1 | 5 | Current format. Validated and copied unchanged during a catalog upgrade. |
| Unrecognized framing or records | Any unrecognized version | The converter reports the unsupported format. |

Conversion preserves committed history and identities, including retained
versions, handles, selected merges, list positions, and map keys and values.
Format 1 did not store map insertion positions. The converter assigns a stable
position to each legacy key using the order in which it first encounters that
key while scanning the source journals in handle ID order. The upgraded maps
then follow the current insertion-order rules for subsequent edits.


Records 5 adds Main control transactions for structural publication and
handle deletion. Conversion from records 1 through 4 reconstructs the registrations
and outcomes of adopted births and merges, including nested publishers.
Their original model transaction IDs and change numbers stay intact.
Earlier readers cannot open these journals.

If a records-5 source has an unsettled structural publication, open the
original catalog for writing, close it and retry conversion. Deleted handles
stay deleted in the destination. Files left behind by an unfinished deletion
are not copied.

The converter marks merges from records 1 through 3 as supplying no source ordering evidence.
Their source captures still identify revisions required by replay. Historical
lookup and effective history retain their recorded winners. A merge published
after conversion uses both captures for ordering.

After rebuilding the destination segments, `gyldan-shared --catalog PATH --database NAME audit-structure`
audits the readable captures. The report includes its scope, the captures
checked, conflicts and completeness.
