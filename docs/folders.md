# Gyldan folders

Folders are database objects, not directories. A record can belong to several
folders. Folders can contain other folders, so membership forms a graph and can
contain cycles. Membership removal does not delete a record.

On a database where these names are not yet defined:

```python
from gyldan_shared import Catalog

with Catalog("./data").open(name="library") as database:
    handle = database.get_handle()
    with handle.transaction():
        handle.install_folders()
    with handle.transaction():
        handle.define_concept("Article", {"title": "string"},
                              extends=("FolderEntry",))
    with handle.transaction():
        shelf = handle.create_record("Folder", {"name": "Reading"})
        article = handle.create_record("Article", {"title": "A first article"})
        subfolder = handle.create_record("Folder", {"name": "Later"})
        handle.add_to_folder(shelf, article)
        handle.add_to_folder(shelf, subfolder)

    for item in handle.record(shelf)["keyed"].get("entries", []):
        entry = handle.record(item["value"]["$ref"])
        print(entry["id"], entry["concept"], entry["properties"])

    with handle.transaction():
        handle.remove_from_folder(shelf, article)
    print(handle.record(article))  # still exists
```

Installation defines `FolderEntry` with a `name` property and `Folder`, which
inherits `FolderEntry` and adds an `entries` reference map targeting it. A new
record concept must inherit `FolderEntry` to be eligible. The engine accepts
derived concepts and rejects incompatible reference targets. Folder membership
is keyed by the target UUID; adding an existing membership has the same final
value. `install_folders()` is a one-time schema operation: duplicate/conflicting
names are refused, and the enclosing transaction can roll back.

When traversing recursively, track visited UUIDs to avoid cycles. Work through
one captured handle view when a consistent traversal is needed.
