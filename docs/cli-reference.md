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
| `-h`, `--help` | — | Display help and exit. |

## Commands

| Command | Arguments and options | Result |
| --- | --- | --- |
| `create` | `NAME [--bplus-node-size N] [--radix-node-size N] [--allow-best-effort-directory-creation] [--quiet-warnings]` | Create a database, initialize its root and return `database_id`, `name`, `version`. |
| `databases` | None | Inventory array: `name`, `root_journal`, `database_id`, `problems`. |
| `info` | None | Selected database's `database_id` and current handle `version`. |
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
overwrites the current database. Complete ancestry coordinates are available
in `info`'s `version`, an array of `[handle_uuid, change_number]` pairs.

### Schema and values

Property definitions can be type-name strings or metadata objects:

```json
{
  "title": {"property_type": "string", "required": true},
  "pages": "number",
  "author": {"property_type": "concept_instance", "target_concept": "Person"}
}
```

Type names are `string`, `number`, `bigint`, `boolean`, `null`,
`concept_instance` and `unknown`. Shorthand properties are optional. Metadata
also accepts `default`, `shape`, `element_type` and `value_type`; native Engine
validation remains authoritative. Reference targets name visible concepts.

Record values support JSON scalars and explicit tagged values:

| JSON value | Stored kind |
| --- | --- |
| `"Dune"` | Text |
| `412` | Signed 64-bit integer number |
| `1.5` | Floating-point number |
| `true`, `false` | Boolean |
| `null` | Explicit null |
| `{"$bigint":"1267650600228229401496703205376"}` | Arbitrary-size integer |
| `{"$ref":"target-uuid"}` | Reference |
| `{"$ref":null}` | Targetless reference, distinct from null |

For an arbitrary-size integer, use the bigint tag rather than a bare JSON
integer. Duplicate JSON field names and nonstandard NaN/Infinity values in
schema/record input are refused. Arbitrary nested JSON documents are not
implicitly stored as text or converted into database objects.

`remove-property --key` takes a JSON scalar key. For example, in a POSIX shell:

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
