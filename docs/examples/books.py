"""Persist generated Book objects, query folders, close and reopen their history.

Usage: python books.py ./new-example-data
       python books.py ./existing-example-data --database-id UUID

The existing database must not already define Book or the folder concepts.
New catalog creation requires a supported native durability platform.
"""

import argparse

from gyldan import ObjectHandle, folders, instance_id, query
from gyldan_shared import Catalog


class BookDeclaration:
    title: str
    pages: float
    catalog_number: int


def main(path, database_id=None):
    catalog = Catalog(path)
    session = (catalog.create("books") if database_id is None
               else catalog.open(database_id=database_id))
    with session as database:
        objects = ObjectHandle(database.get_handle("main"))
        folders.install_folders(objects)
        with objects.transaction():
            concept = objects.define(BookDeclaration, name="Book")
            folders.allow_in_folders(concept)
        Book = objects.get_class("Book")
        with objects.transaction():
            dune = objects.create(
                "Book", name="Dune", title="Dune", pages=412,
                catalog_number=1 << 100,
            )
            shelf = objects.create("Folder", name="Reading")
            folders.add(shelf, dune)
        assert type(dune) is Book
        original = objects.get_version()
        dune_id, shelf_id = instance_id(dune), instance_id(shelf)
        with objects.transaction():
            dune.title = "Dune Messiah"
            dune.pages = 500
        books = query(Book)
        assert list(books.where((books.pages >= 400) & (books.title == "Dune Messiah"))) == [dune]
        identity = database.database_id()

    with catalog.open(database_id=identity, read_only=True) as database:
        objects = ObjectHandle(database.get_handle("main"))
        Book = objects.get_class("Book")
        dune, shelf = objects.get(dune_id), objects.get(shelf_id)
        assert type(dune) is Book and dune.catalog_number == 1 << 100
        assert objects.at(original).get(dune_id).pages == 412
        assert folders.entries(shelf) == (dune,)
        print("Database:", identity)
        print("Generated class:", Book.__name__)
        print("Current title:", dune.title)
        print("Historical title:", objects.at(original).get(dune_id).title)
        print("Folder entries:", [entry.title for entry in folders.entries(shelf)])
        print("Books:", [book.title for book in query(Book)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path")
    parser.add_argument("--database-id", help="use an existing empty database")
    args = parser.parse_args()
    main(args.path, args.database_id)
