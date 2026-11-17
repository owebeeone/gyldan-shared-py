"""Create a fresh catalog/database, reopen it and read records/folder/history.

Usage: python books.py ./new-example-data
Native database creation requires a supported durability platform.
"""
import argparse
from gyldan_shared import Catalog


def main(path):
    catalog = Catalog(path)
    with catalog.create("books") as database:
        handle = database.get_handle()
        with handle.transaction():
            handle.install_folders()
        with handle.transaction():
            handle.define_concept("Book", {"title": "string", "pages": "number"},
                                  extends=("FolderEntry",))
        with handle.transaction():
            book = handle.create_record("Book", {"title": "Dune", "pages": 412})
            shelf = handle.create_record("Folder", {"name": "Reading"})
            handle.add_to_folder(shelf, book)
        original = handle.last_commit
        with handle.transaction():
            handle.set(book, "pages", 500)
        identity = database.database_id()
    with catalog.open(database_id=identity, read_only=True) as database:
        handle = database.get_handle()
        assert handle.record(book)["properties"]["pages"] == 500
        assert handle.at(original).record(book)["properties"]["pages"] == 412
        assert handle.record(shelf)["keyed"]["entries"][0]["value"] == {"$ref": book}
        print("Database:", identity)
        print("Concepts:", handle.records("concept"))
        print("Books:", handle.records("Book"))
        print("Versions:", tuple(handle.versions()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path")
    main(parser.parse_args().path)
