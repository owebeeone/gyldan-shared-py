# CLI examples: a small library

Use a fresh catalog/database for this walkthrough. Creation currently requires
a supported Linux/macOS environment; see [installation and platform limits](README.md).
For existing databases, start with `databases` and select their name instead.
Install the wheel first; `python -m gyldan_shared` can replace `gyldan-shared`.

## Create and reopen

```sh
gyldan-shared --catalog ./data create library
gyldan-shared --catalog ./data databases
gyldan-shared --catalog ./data --database library info
gyldan-shared --catalog ./data --database library concepts
```

Each command opens its own session and closes it before exiting. Thus `info`
already demonstrates reopening the database created by the first command.

## Define a concept and add records

```sh
gyldan-shared --catalog ./data --database library define Book --properties '{"title":"string","pages":"number"}'
gyldan-shared --catalog ./data --database library add Book --values '{"title":"Dune","pages":412}'
gyldan-shared --catalog ./data --database library add Book --values '{"title":"The Hobbit","pages":310}'
gyldan-shared --catalog ./data --database library list Book --limit 10
gyldan-shared --catalog ./data --database library list property
```

`add` returns an object containing `id` and `change`. Copy Dune's `id` for the
next commands. Replace `DUNE_UUID` with it; the placeholder is not a real UUID.

```sh
gyldan-shared --catalog ./data --database library show DUNE_UUID
gyldan-shared --catalog ./data --database library set DUNE_UUID --values '{"pages":500}'
gyldan-shared --catalog ./data --database library show DUNE_UUID --at previous
gyldan-shared --catalog ./data --database library versions
```

Immediately after this update, the historical `show` displays 412 pages;
the current `show` displays 500. If other changes have occurred, select the
specific earlier change number printed by `versions` instead of `previous`.
Historical views never rewrite current data.

## Avoid shell JSON quoting

Save this as `book.json`:

```json
{"title": "A Wizard of Earthsea", "pages": 205}
```

Then use the same command on PowerShell, Git Bash or a POSIX shell:

```sh
gyldan-shared --catalog ./data --database library add Book --file book.json
```

Likewise, save property definitions as `schema.json` and use
`define Story --properties-file schema.json`. Files are UTF-8 JSON.

## Put records in a Gyldan folder

Install the folder schema once. Here `Article` inherits `FolderEntry`, which
makes its instances valid folder members:

```sh
gyldan-shared --catalog ./data --database library folders-install
gyldan-shared --catalog ./data --database library define Article --extends FolderEntry --properties '{"title":"string"}'
gyldan-shared --catalog ./data --database library add Article --values '{"name":"First","title":"An article"}'
gyldan-shared --catalog ./data --database library folder-create Reading
gyldan-shared --catalog ./data --database library folder-add FOLDER_UUID ARTICLE_UUID
gyldan-shared --catalog ./data --database library show FOLDER_UUID
gyldan-shared --catalog ./data --database library folder-remove FOLDER_UUID ARTICLE_UUID
```

Replace both placeholders with the IDs returned by `folder-create` and `add`.
`show` displays membership under `keyed.entries`. Removing membership leaves
the Article record intact. The earlier Book concept did not inherit FolderEntry;
it cannot be added to this folder merely because it is a record.

For all options and response formats, see the [CLI reference](cli-reference.md).
