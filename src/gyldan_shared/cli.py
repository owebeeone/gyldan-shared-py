"""Command-line access to native Shared databases. Results are JSON on stdout."""
import argparse
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from dataclasses import asdict
from functools import partial
import json
import math
from pathlib import Path
import re
import struct
import sys

from . import Catalog
from .provider import _validate_decode_limit, _validate_pending_limit


def _nonnegative(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be nonnegative")
    return value


def _seconds(text):
    value = float(text)
    if not (math.isfinite(value) and value >= 0):
        raise argparse.ArgumentTypeError("must be a nonnegative number of seconds")
    return value


def _decode_limit_argument(text, *, name):
    try:
        return _validate_decode_limit(int(text), name)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _add_decode_limit_arguments(parser):
    parser.add_argument("--max-decode-items",
                        type=partial(_decode_limit_argument, name="max_decode_items"),
                        help="CBOR tree items per document, excluding directly decoded "
                             "decision rows (default: 500,000)")
    parser.add_argument("--max-decode-record-bytes",
                        type=partial(_decode_limit_argument, name="max_decode_record_bytes"),
                        help="journal reader document size limit in bytes (default: 16 MiB)")
    parser.add_argument("--max-decode-string-bytes",
                        type=partial(_decode_limit_argument, name="max_decode_string_bytes"),
                        help="journal reader string size limit in bytes (default: 8 MiB)")


def _pending_limit_argument(text, *, name):
    try:
        return _validate_pending_limit(int(text), name)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _add_pending_limit_arguments(parser):
    parser.add_argument("--max-pending-transactions",
                        type=partial(_pending_limit_argument, name="max_pending_transactions"),
                        help="maximum pending journal transactions (default 1,000,000)")
    parser.add_argument("--max-pending-record-bytes",
                        type=partial(_pending_limit_argument, name="max_pending_record_bytes"),
                        help="pending journal record budget in bytes (default 2 GiB)")


def parser():
    result = argparse.ArgumentParser(prog="gyldan-shared", description=__doc__)
    result.add_argument("--catalog", default=".", help="directory containing native database files")
    result.add_argument("--database", help="database name (required when the catalog has several databases)")
    result.add_argument("--handle", default="main", help="logical root label, or an existing child UUID")
    result.add_argument("--log-level", choices=("off", "trace", "debug", "info", "warning", "error", "critical"))
    _add_decode_limit_arguments(result)
    _add_pending_limit_arguments(result)
    commands = result.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="create a database and its builtin schema")
    create.add_argument("name")
    create.add_argument("--bplus-node-size", type=int, default=14,
                        help="B+ node capacity, at least 2 (default: %(default)s)")
    create.add_argument("--radix-node-size", type=int, default=32,
                        help="radix node width, at least 2 (default: %(default)s)")
    create.add_argument("--allow-best-effort-directory-creation", action="store_true",
                        help="allow creation on local ReFS without confirmed directory durability")
    create.add_argument("--quiet-warnings", action="store_true",
                        help="hide creation warnings on stderr")
    commands.add_parser("databases", help="inventory this catalog")
    commands.add_parser("info", help="show database identity and current handle version")
    audit = commands.add_parser("audit-structure", help="check live structural bindings in readable captures")
    audit.add_argument("--scope", action="append", default=[], metavar="UUID",
                       help="limit evidence to these handle IDs (repeatable)")
    commands.add_parser("handles", help="list handles and their parents, starting at Main")
    commands.add_parser("handles-unused",
                        help="list handles that have no children and that nothing has open")
    status = commands.add_parser("handle-status", help="show whether a handle is active, waiting or deleted")
    status.add_argument("id")
    delete = commands.add_parser("handle-delete",
                                 help="permanently delete one handle and its files")
    delete.add_argument("id", help="handle UUID; Main and handles with children are refused")
    delete.add_argument("--wait", type=_seconds, default=0, metavar="SECONDS",
                        help="how long to wait for open readers to release the files (default: 0)")
    commands.add_parser("versions", help="list committed changes in the selected handle, newest first")
    for command, help_text in (("concepts", "list concept definitions"), ("list", "list instances of a concept"),
                               ("show", "show one instance by UUID")):
        sub = commands.add_parser(command, help=help_text)
        if command == "list":
            sub.add_argument("concept")
        if command == "show":
            sub.add_argument("id")
        sub.add_argument("--at", help="read-only change number, or 'previous'; never rewinds the database")
        if command != "show":
            sub.add_argument("--limit", type=_nonnegative)
            sub.add_argument("--offset", type=_nonnegative, default=0)
    define = commands.add_parser("define", help="create a concept and its property definitions atomically")
    define.add_argument("name")
    definition = define.add_mutually_exclusive_group()
    definition.add_argument("--properties", default="{}", help="JSON object: property name to type/metadata")
    definition.add_argument("--properties-file", type=Path, help="UTF-8 JSON property definitions")
    define.add_argument("--extends", action="append", default=[], metavar="CONCEPT")
    for command in ("add", "set"):
        sub = commands.add_parser(command, help="add a record" if command == "add" else "update scalar properties")
        sub.add_argument("concept" if command == "add" else "id")
        values = sub.add_mutually_exclusive_group(required=True)
        values.add_argument("--values", help="JSON object of scalar property values")
        values.add_argument("--file", type=Path, help="read values from UTF-8 JSON, avoiding shell quoting")
    remove = commands.add_parser("remove-property", help="remove one scalar or keyed value (not an instance)")
    remove.add_argument("id")
    remove.add_argument("property")
    remove.add_argument("--key", help="JSON scalar or tagged real key, e.g. a quoted UUID string")
    commands.add_parser("folders-install", help="install FolderEntry and Folder schema once")
    folder = commands.add_parser("folder-create", help="create a Folder instance")
    folder.add_argument("name")
    for command in ("folder-add", "folder-remove"):
        sub = commands.add_parser(command, help="add/remove folder membership")
        sub.add_argument("folder", help="Folder instance UUID")
        sub.add_argument("entry", help="FolderEntry-derived instance UUID")
    return result


def _load_json(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON field: {key}")
            result[key] = value
        return result
    def invalid_constant(value):
        raise ValueError(f"nonstandard JSON number: {value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("JSON number is outside the finite binary64 range")
        return number

    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant,
                      parse_float=finite_float)


def _object(text=None, file=None):
    value = _load_json(file.read_text(encoding="utf-8") if file else text)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def _decode_real(value):
    if not isinstance(value, dict) or "$real" not in value:
        return value
    bits = value["$real"]
    if len(value) != 1 or not isinstance(bits, str) or not re.fullmatch(r"[0-9a-fA-F]{16}", bits):
        raise ValueError("$real must contain exactly 16 hexadecimal digits")
    number = struct.unpack(">d", bytes.fromhex(bits))[0]
    if math.isfinite(number):
        raise ValueError("$real must represent a nonfinite binary64 value")
    return number


def _decode_bytes(value):
    if not isinstance(value, dict) or value.keys() != {"$bytes"}:
        return value
    encoded = value["$bytes"]
    if type(encoded) is not str or not encoded.isascii():
        raise ValueError("$bytes must hold canonical padded base64")
    try:
        result = b64decode(encoded, validate=True)
    except Base64Error as error:
        raise ValueError("$bytes must hold canonical padded base64") from error
    if b64encode(result).decode("ascii") != encoded:
        raise ValueError("$bytes must hold canonical padded base64")
    return result


def _decode_value(value):
    return _decode_bytes(_decode_real(value))


def _json_output(value):
    if type(value) is bytes:
        return {"$bytes": b64encode(value).decode("ascii")}
    if isinstance(value, float) and not math.isfinite(value):
        return {"$real": struct.pack(">d", value).hex()}
    if isinstance(value, dict):
        return {name: _json_output(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_output(item) for item in value]
    return value


def execute(args):
    catalog = Catalog(args.catalog)
    if args.command == "databases":
        return [asdict(info) for info in catalog.databases()]
    pending_limits = {
        "max_pending_transactions": args.max_pending_transactions,
        "max_pending_record_bytes": args.max_pending_record_bytes,
    }
    if args.command == "create":
        policy = ("allow_best_effort" if args.allow_best_effort_directory_creation else "required")
        with catalog.create(args.name, log_level=args.log_level, directory_durability=policy,
                            bplus_node_size=args.bplus_node_size,
                            radix_node_size=args.radix_node_size, **pending_limits) as database:
            if not args.quiet_warnings:
                for warning in database.creation_warnings:
                    print(f"gyldan-shared: warning: {warning.message} ({warning.path})", file=sys.stderr)
            return {"database_id": database.database_id(), "name": args.name,
                    "version": database.get_handle(args.handle).version.to_text()}
    write = args.command in {"define", "add", "set", "remove-property", "folders-install",
                             "folder-create", "folder-add", "folder-remove",
                             "handles-unused", "handle-delete"}
    # Validate caller JSON before opening native storage or starting an attempt.
    values = None
    if args.command in {"add", "set"}:
        values = {name: _decode_value(value) for name, value in _object(args.values, args.file).items()}
    if args.command == "define":
        values = _object(args.properties, args.properties_file)
        for metadata in values.values():
            if isinstance(metadata, dict) and "default" in metadata:
                metadata["default"] = _decode_value(metadata["default"])
    key = None
    if args.command == "remove-property" and args.key is not None:
        key = _decode_real(_load_json(args.key))
    with catalog.open(name=args.database, read_only=not write, log_level=args.log_level,
                      max_decode_items=args.max_decode_items,
                      max_decode_record_bytes=args.max_decode_record_bytes,
                      max_decode_string_bytes=args.max_decode_string_bytes,
                      **pending_limits) as database:
        if args.command == "handles":
            return [{"id": identity, "parents": list(parents)}
                    for identity, parents in database.handle_relationships()]
        if args.command == "handles-unused":
            return list(database.unused_handles())
        if args.command == "handle-status":
            return {"id": args.id, "state": database.handle_state(args.id).value,
                    "operation_id": database.pending_deletions().get(args.id)}
        if args.command == "handle-delete":
            result = database.delete_handle(args.id, wait=args.wait)
            return {"id": args.id, "state": result.state.value,
                    "operation_id": result.operation_id}
        handle = database.get_handle(args.handle)
        at = getattr(args, "at", None)
        if at is not None:
            change = handle.previous_change() if at == "previous" else int(at)
            if change is None:
                raise ValueError("no previous committed change")
            handle = handle.at(change)
        if args.command == "audit-structure":
            return handle.audit_structure(scope=tuple(args.scope))
        if args.command == "info":
            return {"database_id": database.database_id(), "version": handle.version.to_text()}
        if args.command == "versions":
            return list(handle.versions())
        if args.command in {"concepts", "list"}:
            return handle.records("concept" if args.command == "concepts" else args.concept,
                                  offset=args.offset, limit=args.limit)
        if args.command == "show":
            return handle.record(args.id)
        with handle.transaction():
            identity = None
            if args.command == "define":
                identity = handle.define_concept(args.name, values, extends=args.extends)
            elif args.command == "add":
                identity = handle.create_record(args.concept, values)
            elif args.command == "set":
                identity = args.id
                for name, value in values.items():
                    handle.set(identity, name, value)
            elif args.command == "remove-property":
                handle.remove(args.id, args.property, key=key)
            elif args.command == "folders-install":
                handle.install_folders()
            elif args.command == "folder-create":
                identity = handle.create_record("Folder", {"name": args.name})
            elif args.command == "folder-add":
                handle.add_to_folder(args.folder, args.entry)
            elif args.command == "folder-remove":
                handle.remove_from_folder(args.folder, args.entry)
        return {"id": identity, "change": handle.last_commit}


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        output = execute(args)
        print(json.dumps(_json_output(output), ensure_ascii=True, allow_nan=False, indent=2))
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, ImportError) as error:
        print(f"gyldan-shared: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
