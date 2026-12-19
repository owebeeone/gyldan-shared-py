"""Convert a closed Gyldan catalog's journals for the current release."""

import argparse
import errno
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from .cli import _add_decode_limit_arguments, _add_pending_limit_arguments
from .provider import Catalog, TreeLayout, _validate_segment_size


def _segment_size_argument(text):
    try:
        value = int(text)
        _validate_segment_size(value)
        return value
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def main(argv: list[str] | None = None) -> int:
    defaults = TreeLayout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="existing catalog or offline copy")
    parser.add_argument("destination", type=Path, help="path for a new catalog")
    parser.add_argument("--database", help="convert only the named database (default: all)")
    parser.add_argument("--offline-copy", action="store_true",
                        help="allow missing locks in a complete, stable offline journal copy")
    _add_decode_limit_arguments(parser)
    _add_pending_limit_arguments(parser)
    parser.add_argument("--segment-size", type=_segment_size_argument,
                        help="segment capacity in bytes (default: 4 MiB)")
    parser.add_argument("--bplus-node-size", type=int, default=defaults.bplus_node_size,
                        help="B+ node capacity (default: %(default)s)")
    parser.add_argument("--radix-node-size", type=int, default=defaults.radix_node_size,
                        help="radix node width (default: %(default)s)")
    parser.add_argument("--rebuild-segments", action="store_true",
                        help="open the converted catalog and rebuild every handle before returning")
    args = parser.parse_args(argv)

    suffix = ".exe" if os.name == "nt" else ""
    native = Path(__file__).with_name(f"gyldan-journal-upgrade-native{suffix}")
    command = [
        str(native),
        args.source.absolute().as_posix().encode("utf-8").hex(),
        args.destination.absolute().as_posix().encode("utf-8").hex(),
        str(args.max_decode_items) if args.max_decode_items is not None else "-",
        str(args.segment_size) if args.segment_size is not None else "-",
        str(args.bplus_node_size),
        str(args.radix_node_size),
        "1" if args.offline_copy else "0",
        str(args.max_pending_transactions) if args.max_pending_transactions is not None else "-",
        str(args.max_pending_record_bytes) if args.max_pending_record_bytes is not None else "-",
        str(args.max_decode_record_bytes) if args.max_decode_record_bytes is not None else "-",
        str(args.max_decode_string_bytes) if args.max_decode_string_bytes is not None else "-",
    ]
    if args.database is not None:
        command.append(args.database.encode("utf-8").hex())
    if not args.rebuild_segments:
        return _convert(args, command)
    destination = args.destination.absolute()
    try:
        if os.path.lexists(destination):
            raise FileExistsError("Destination already exists. Choose a new catalog path.")
        parent = destination.parent.resolve(strict=True)
        if parent.is_relative_to(args.source.resolve(strict=True)):
            raise ValueError("Choose a destination outside the source catalog.")
        with TemporaryDirectory(dir=parent, prefix=".gyldan-upgrade-") as scratch:
            staged = Path(scratch) / "catalog"
            command[2] = staged.as_posix().encode("utf-8").hex()
            return _convert(args, [*command, "--stage-rebuild"], staged)
    except (OSError, ValueError) as error:
        print(f"Journal upgrade failed. {error}", file=sys.stderr)
        return 1


def _publish(staged: Path, destination: Path) -> None:
    # Reserve a fresh name even if another process created it during recovery.
    destination.mkdir()
    (staged / ".gyldan").rename(destination / ".gyldan")
    if os.name == "posix":
        for directory in (destination, destination.parent):
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            except OSError as error:
                if error.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise OSError(
                        f"Catalog published at {destination}, but directory sync failed. {error}"
                    ) from error
            finally:
                os.close(fd)


def _convert(args, command: list[str], staged: Path | None = None) -> int:
    result = subprocess.run(command, check=False, stdout=subprocess.PIPE)
    if result.returncode:
        return result.returncode

    converted = []
    deferred = staged is not None
    for row in result.stdout.decode("ascii").splitlines():
        version, name, root = row.split("\t")
        deferred = deferred and version == "4"
        database = bytes.fromhex(name).decode("utf-8")
        label = bytes.fromhex(root).decode("utf-8") if root else None
        converted.append((database, label))
        if version == "5":
            print(f"{database}: copied current-format journals.")
        else:
            message = f"{database}: converted journal frames 1, records {version} to frames 1, records 5."
            if version == "1":
                message += " Legacy map positions were seeded deterministically."
            if version != "4":
                message += " Converted merges supply no source ordering evidence."
            print(message)
    if not args.rebuild_segments:
        print("Open the new catalog for writing to rebuild its segments.")
        return 0

    assert staged is not None
    if not deferred:
        # The converter already validated these formats. Keep their journals
        # available for a retry if the optional recovery fails.
        _publish(staged, args.destination)
    layout = TreeLayout(bplus_node_size=args.bplus_node_size, radix_node_size=args.radix_node_size)
    failed = False
    for name, label in converted:
        try:
            with Catalog(staged if deferred else args.destination).open(
                name=name, max_decode_items=args.max_decode_items,
                max_decode_record_bytes=args.max_decode_record_bytes,
                max_decode_string_bytes=args.max_decode_string_bytes,
                max_pending_transactions=args.max_pending_transactions,
                max_pending_record_bytes=args.max_pending_record_bytes,
                segment_size=args.segment_size, default_tree_layout=layout,
            ) as database:
                if label is not None:
                    tuple(database.get_handle(label).iterator())
        except Exception as error:
            if deferred:
                print(f"{name}: segment recovery failed. No destination was published. {error}",
                      file=sys.stderr)
                return 1
            print(
                f"{name}: the destination journals are ready, but segment recovery failed. "
                f"Retry by opening {args.destination} for writing. {error}",
                file=sys.stderr,
            )
            failed = True
        else:
            if label is None:
                print(f"{name}: the first handle access will initialize this database.")
            else:
                print(f"{name}: rebuilt the segments for every handle.")
    if deferred:
        _publish(staged, args.destination)
    return int(failed)
