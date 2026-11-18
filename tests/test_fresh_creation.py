"""Production creation on absent paths, independent of prepared native roots.

Successful reopening checks persistence through ordinary process exit; it does
not claim to simulate a power cut. Files owns the directory-barrier guarantee.
"""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from gyldan_shared import Catalog


@pytest.fixture
def fresh_creation_target(tmp_path, monkeypatch, request, filesystem_at):
    monkeypatch.delenv("GYLDAN_ENABLE_LOGS", raising=False)
    filesystem = filesystem_at(tmp_path)
    request.node.user_properties.extend((
        ("creation_filesystem", filesystem or os.name),
        ("creation_expectation", "success" if filesystem in (None, "NTFS") else "unsupported"),
    ))
    target = tmp_path / "missing-λ" / "another-missing-parent" / "catalog"
    assert not target.parents[1].exists()
    assert not target.parent.exists()
    assert not target.exists()
    return target, filesystem


def _python(source, *arguments, input=None):
    return subprocess.run(
        [sys.executable, "-I", "-c", source, *(str(arg) for arg in arguments)],
        input=input, check=True, capture_output=True, text=True, timeout=300,
    )


def _assert_unsupported_creation(target):
    with pytest.raises(OSError) as failure:
        Catalog(target).create("books")
    error = failure.value
    assert error.operation == "sync_folder"
    assert error.unsupported_capability
    assert error.filename
    assert Catalog(target).databases() == []


_CREATOR = r'''
import json, os, sys
from pathlib import Path
from gyldan import ObjectHandle, folders, instance_id, query
from gyldan_core import PropertyType as T, PropertyValue as V
from gyldan_shared import Catalog

class PersonDeclaration:
    full_name: str

class BookDeclaration:
    title: str
    pages: float
    catalog_number: int

target = Path(sys.argv[1])
assert not target.parents[1].exists()
assert not target.parent.exists()
assert not target.exists()
catalog = Catalog(target)
assert catalog.databases() == [] and not target.exists()
with catalog.create("books") as database:
    backend = database.get_handle("main")
    objects = ObjectHandle(backend)
    folders.install_folders(objects)
    with objects.transaction():
        person_concept = objects.define(PersonDeclaration, name="Person")
        book_concept = objects.define(BookDeclaration, name="Book")
        folders.allow_in_folders(book_concept)
    with objects.transaction():
        book_concept.properties["author"] = objects.create(
            "property", name="author", property_type="concept_instance",
            required=False, target_concept=person_concept,
        )
    Book = objects.get_class("Book")
    Person = objects.get_class("Person")
    with objects.transaction():
        author = objects.create("Person", full_name="Frank Herbert")
        book = objects.create(
            "Book", name="Dune", title="Dune", pages=412,
            catalog_number=(1 << 200) + 17, author=author,
        )
        shelf = objects.create("Folder", name="Reading")
        folders.add(shelf, book)
    original = objects.get_version()
    assert type(book) is Book and type(author) is Person and book.author is author
    assert backend.get_instance(instance_id(book)).get_property("catalog_number") == V(
        (1 << 200) + 17, T.BIGINT
    )
    with objects.transaction():
        book.title = "Dune Messiah"
        book.pages = 500
    q = query(Book)
    assert tuple(q.where((q.title == "Dune Messiah") & (q.author == author))) == (book,)
    assert objects.at(original).get(instance_id(book)).title == "Dune"
    manifest = {
        "creator_pid": os.getpid(), "database_id": database.database_id(),
        "book_id": instance_id(book), "person_id": instance_id(author),
        "folder_id": instance_id(shelf),
        "original": [(layer.handle_uuid, layer.change_number) for layer in original.layers],
    }
assert database.is_closed()
print(json.dumps(manifest))
'''


_READER = r'''
import json, os, sys
from gyldan import ObjectHandle, folders, query
from gyldan_core import LayerChange, Version, PropertyType as T, PropertyValue as V
from gyldan_shared import Catalog

manifest = json.loads(sys.stdin.read())
original = Version(tuple(LayerChange(*pair) for pair in manifest["original"]))
with Catalog(sys.argv[1]).open(database_id=manifest["database_id"], read_only=True) as database:
    assert database.is_read_only()
    backend = database.get_handle("main")
    objects = ObjectHandle(backend)
    Book, Person = objects.get_class("Book"), objects.get_class("Person")
    book = objects.get(manifest["book_id"])
    author = objects.get(manifest["person_id"])
    shelf = objects.get(manifest["folder_id"])
    assert type(book) is Book and type(author) is Person
    assert isinstance(book, objects.get_class("FolderEntry"))
    assert book.title == "Dune Messiah" and book.pages == 500
    assert book.catalog_number == (1 << 200) + 17
    assert book.author is author and author.full_name == "Frank Herbert"
    assert backend.get_instance(manifest["book_id"]).get_property("author") == V(
        manifest["person_id"], T.CONCEPT_INSTANCE
    )
    assert folders.entries(shelf) == (book,) and folders.folders_of(book) == (shelf,)
    q = query(Book)
    assert tuple(q.where((q.catalog_number == (1 << 200) + 17) & (q.author == author))) == (book,)
    folder_query = query(objects.get_class("Folder"))
    assert tuple(folder_query.where(folder_query.entries.contains(book))) == (shelf,)
    historical = objects.at(original)
    earlier = historical.get(manifest["book_id"])
    assert earlier.title == "Dune" and earlier.pages == 412
    assert earlier.catalog_number == (1 << 200) + 17
    assert earlier.author.full_name == "Frank Herbert"
    assert folders.entries(historical.get(manifest["folder_id"])) == (earlier,)
    old_query = query(type(earlier))
    assert tuple(old_query.where(old_query.title == "Dune")) == (earlier,)
    previous = backend.previous(manifest["book_id"])
    assert previous.get_handle().is_fixed()
    assert previous.get_property("title") == V("Dune", T.STRING)
print(json.dumps({"reader_pid": os.getpid(), "verified": True}))
'''


def test_fresh_catalog_creation_persists_typed_objects_after_creator_exit(fresh_creation_target):
    target, filesystem = fresh_creation_target
    if filesystem is not None and filesystem != "NTFS":
        _assert_unsupported_creation(target)
        return
    creator = _python(_CREATOR, target)
    manifest = json.loads(creator.stdout)
    assert manifest["creator_pid"] != os.getpid()
    assert (target / ".gyldan").is_dir()
    reader = _python(_READER, target, input=creator.stdout)
    assert json.loads(reader.stdout)["verified"]


def test_best_effort_creation_reports_the_actual_route(fresh_creation_target):
    target, filesystem = fresh_creation_target
    if filesystem not in (None, "NTFS", "REFS"):
        with pytest.raises(OSError) as failure:
            Catalog(target).create("books", directory_durability="allow_best_effort")
        assert failure.value.unsupported_capability
        return
    if filesystem == "REFS":
        _assert_unsupported_creation(target)

    catalog = Catalog(target)
    with catalog.create("books", directory_durability="allow_best_effort") as database:
        identity = database.database_id()
        if filesystem == "REFS":
            warning, = database.creation_warnings
            assert warning.code == "refs_directory_durability_unconfirmed"
            assert warning.filesystem == "ReFS"
            assert Path(warning.path) == target / ".gyldan"
            assert "power loss" in warning.message
        else:
            assert database.creation_warnings == ()
        backend = database.get_handle("main")
        with backend.transaction():
            backend.define_concept("Book", {"title": "string"})
        with backend.transaction():
            identity_of_book = backend.create_record("Book", {"title": "Dune"})

    with catalog.open(database_id=identity, read_only=True) as reopened:
        assert reopened.creation_warnings == ()
        assert reopened.get_handle("main").record(identity_of_book)["properties"]["title"] == "Dune"


def test_cli_can_silence_creation_warning_without_changing_policy(fresh_creation_target):
    target, filesystem = fresh_creation_target
    if filesystem != "REFS":
        pytest.skip("Requires local ReFS to exercise the actual fallback warning")
    command = [sys.executable, "-I", "-m", "gyldan_shared", "--catalog", str(target)]

    def create(name, *flags):
        return subprocess.run([*command, "create", name, *flags], capture_output=True,
                              text=True, timeout=300)

    refused = create("strict", "--quiet-warnings")
    assert refused.returncode == 1
    assert refused.stderr
    assert Catalog(target).databases() == []

    flag = "--allow-best-effort-directory-creation"
    warned = create("warned", flag)
    assert warned.returncode == 0, warned.stderr
    assert json.loads(warned.stdout)["name"] == "warned"
    assert "warning:" in warned.stderr and "ReFS" in warned.stderr

    quiet = create("quiet", flag, "--quiet-warnings")
    assert quiet.returncode == 0, quiet.stderr
    assert json.loads(quiet.stdout)["name"] == "quiet"
    assert quiet.stderr == ""


_EXAMPLE_UNSUPPORTED = r'''
import json, runpy, sys
from gyldan_shared import Catalog
example, target = sys.argv[1:]
sys.argv = [example, target]
try:
    runpy.run_path(example, run_name="__main__")
except OSError as error:
    assert error.operation == "sync_folder" and error.unsupported_capability
    assert error.filename
    assert Catalog(target).databases() == []
    print(json.dumps({"unsupported": True}))
else:
    raise AssertionError("unqualified filesystem reported fresh-creation success")
'''


_EXAMPLE_READER = r'''
import json, sys
from gyldan import ObjectHandle, folders, instance_id, query
from gyldan_core import PropertyType as T, PropertyValue as V
from gyldan_shared import Catalog
with Catalog(sys.argv[1]).open(name="books", read_only=True) as database:
    objects = ObjectHandle(database.get_handle("main"))
    Book = objects.get_class("Book")
    q = query(Book)
    book = q.where(q.title == "Dune Messiah").first()
    assert type(book) is Book and book.pages == 500 and book.catalog_number == 1 << 100
    shelves = folders.folders_of(book)
    assert len(shelves) == 1 and shelves[0].name == "Reading"
    assert folders.entries(shelves[0]) == (book,)
    previous = database.get_handle("main").previous(instance_id(book))
    assert previous.get_property("title") == V("Dune", T.STRING)
print(json.dumps({"verified": True}))
'''


def test_books_example_creates_a_fresh_catalog_without_a_selector(fresh_creation_target):
    target, filesystem = fresh_creation_target
    example = Path(__file__).resolve().parents[1] / "docs/examples/books.py"
    if filesystem is not None and filesystem != "NTFS":
        result = _python(_EXAMPLE_UNSUPPORTED, example, target)
        assert json.loads(result.stdout)["unsupported"]
        return
    creator = subprocess.run(
        [sys.executable, "-I", str(example), str(target)],
        check=True, capture_output=True, text=True, timeout=300,
    )
    assert "Generated class: Book" in creator.stdout
    assert "Current title: Dune Messiah" in creator.stdout
    assert "Historical title: Dune" in creator.stdout
    assert "Folder entries: ['Dune Messiah']" in creator.stdout
    reader = _python(_EXAMPLE_READER, target)
    assert json.loads(reader.stdout)["verified"]
