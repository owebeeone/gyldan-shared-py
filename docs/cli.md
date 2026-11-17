# Command-line guide

For a sequential walkthrough, see [worked examples](cli-examples.md). For every
command, argument, option, default and response format, see the
[CLI reference](cli-reference.md).

The wheel installs `gyldan-shared`. `python -m gyldan_shared` provides the same
commands. Global options go **before** the command. Output is JSON on stdout;
errors go to stderr. Success exits 0, an operation failure exits 1 and argparse
usage errors exit 2. Help does not open a database or load the native extension.

```sh
gyldan-shared --help
gyldan-shared --catalog ./data create library
gyldan-shared --catalog ./data databases
gyldan-shared --catalog ./data --database library info
gyldan-shared --catalog ./data --database library concepts
```

Creation has the same native platform restrictions as Python; see the
[installation guide](README.md). Omitting `--database` works only when selection
is unambiguous. `--handle main` is the default; use an existing child UUID to
select another handle. `--log-level debug` enables native diagnostics.

## Concepts and records

The quoted JSON examples below work in POSIX shells and PowerShell. Windows
shell quoting varies; JSON files avoid that ambiguity on every platform.

```sh
gyldan-shared --catalog ./data --database library define Book --properties '{"title":"string","pages":"number"}'
gyldan-shared --catalog ./data --database library add Book --values '{"title":"Dune","pages":412}'
gyldan-shared --catalog ./data --database library list Book --limit 20 --offset 0
```

`add` prints the new record UUID and committed change. For file input, save
`{"title":"Dune","pages":412}` as `book.json`, then run:

```sh
gyldan-shared --catalog ./data --database library add Book --file book.json
```

`define --properties-file schema.json` reads property definitions from a file.
Use metadata such as `{"title":{"property_type":"string","required":true}}`
for required fields. Values support JSON scalars, `{"$ref":"UUID"}` references,
`{"$ref":null}` targetless references and `{"$bigint":"12345678901234567890"}`.
Duplicate JSON keys and nonstandard NaN/Infinity constants are refused.

Replace `RECORD_UUID` with the UUID printed by `add`:

```sh
gyldan-shared --catalog ./data --database library show RECORD_UUID
gyldan-shared --catalog ./data --database library set RECORD_UUID --values '{"pages":500}'
gyldan-shared --catalog ./data --database library remove-property RECORD_UUID pages
```

Every modifying command is one transaction. A failed operation rolls back its
uncommitted changes; errors are not reported as success. `remove-property` removes
a value, not a whole record. Complete instance deletion, bulk imports, general
query expressions and destructive version restoration are not CLI commands yet.

## Earlier versions

```sh
gyldan-shared --catalog ./data --database library versions
gyldan-shared --catalog ./data --database library list Book --at previous
gyldan-shared --catalog ./data --database library list Book --at 3
gyldan-shared --catalog ./data --database library show RECORD_UUID --at 3
```

These commands open read-only historical views and leave current data intact.
The number is local to the selected handle. Concept definitions may not exist
in earlier versions. Listing is a scan; `--limit` bounds returned records, not
the number of identities scanned.

## Folders

```sh
gyldan-shared --catalog ./data --database library folders-install
gyldan-shared --catalog ./data --database library define Article --extends FolderEntry --properties '{"title":"string"}'
gyldan-shared --catalog ./data --database library add Article --values '{"name":"First","title":"An article"}'
gyldan-shared --catalog ./data --database library folder-create Reading
gyldan-shared --catalog ./data --database library folder-add FOLDER_UUID ARTICLE_UUID
gyldan-shared --catalog ./data --database library show FOLDER_UUID
gyldan-shared --catalog ./data --database library folder-remove FOLDER_UUID ARTICLE_UUID
gyldan-shared --catalog ./data --database library list Folder
```

Use the UUIDs printed by `add` and `folder-create`. Both the folder and entry
must be visible and type-compatible in the chosen handle.
