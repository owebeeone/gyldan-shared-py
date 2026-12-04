"""Native round trips for bytes values across CLI and journal recovery."""

import json

import pytest

from gyldan import ObjectHandle
from gyldan_core import NotAcceptable
from gyldan_core.validation import value
from gyldan_shared import Catalog
from gyldan_shared.cli import main
from test_migration_live_binding import _displace_working_set, _root_journal


def test_cli_bytes_tag_and_default(native_catalog, capsys):
    path, identity, _, _ = native_catalog
    cli = ["--catalog", str(path)]
    definition = {
        "payload": {"property_type": "bytes", "validator": value.byte_length(min=2, max=2).to_json()},
        "fallback": {"property_type": "bytes", "default": {"$bytes": ""}},
    }
    assert main([*cli, "define", "Binary", "--properties", json.dumps(definition)]) == 0
    capsys.readouterr()

    # A nonzero padding bit must not create a second spelling for the same bytes.
    assert main([*cli, "add", "Binary", "--values", '{"payload":{"$bytes":"AP9="}}']) == 1
    assert "canonical padded base64" in capsys.readouterr().err
    assert main([*cli, "add", "Binary", "--values", '{"payload":{"$bytes":"AA=="}}']) == 1
    assert "validator_failed" in capsys.readouterr().err

    assert main([*cli, "add", "Binary", "--values", '{"payload":{"$bytes":"AP8="}}']) == 0
    record = json.loads(capsys.readouterr().out)["id"]
    assert main([*cli, "show", record]) == 0
    assert json.loads(capsys.readouterr().out)["properties"]["payload"] == {"$bytes": "AP8="}

    with Catalog(path).open(database_id=identity) as database:
        root = database.get_handle()
        assert root.record(record)["properties"]["payload"] == b"\x00\xff"
        assert ObjectHandle(root).get(record).fallback == b""


def test_bytes_history_rebuilds_from_journal(native_catalog):
    path, identity, capacity, _ = native_catalog
    catalog = Catalog(path)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle()
        with root.transaction():
            root.define_concept("Binary", {"payload": "bytes"})
            record = root.create_record("Binary", {"payload": b"\x00\xff\x80"})
        earlier = root.change
        with pytest.raises(NotAcceptable) as refusal, root.transaction():
            root.set(record, "payload", bytes(capacity))
        assert refusal.value.reason == "value_too_large"
        assert root.change == earlier
        with root.transaction():
            root.set(record, "payload", b"")

    journal = _root_journal(path, catalog, identity)
    _displace_working_set(path, journal, identity)
    with catalog.open(database_id=identity) as database:
        root = database.get_handle()
        assert root.record(record)["properties"]["payload"] == b""
        assert root.at(earlier).record(record)["properties"]["payload"] == b"\x00\xff\x80"
