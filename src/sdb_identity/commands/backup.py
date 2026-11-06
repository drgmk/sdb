"""Backup CLI command."""

from __future__ import annotations

import sys

from .context import CliContext
from ..backup import create_backup, parse_include


def register_backup_parser(commands, add_parser) -> None:
    backup = add_parser(
        commands,
        "backup",
        "Create a consistent, verified SDB backup snapshot.",
        "Uses SQLite's online backup API, so the main WAL-mode database may "
        "remain in use. Each snapshot is checksummed and integrity-checked "
        "before it becomes visible. Optional local files or directories can "
        "be included as NAME=PATH entries.",
    )
    backup.add_argument("output_dir", help="directory that will contain snapshots")
    backup.add_argument(
        "--include-reference",
        action="store_true",
        help="also back up the configured reference database",
    )
    backup.add_argument(
        "--include-cache",
        action="store_true",
        help="also back up the configured provider cache database",
    )
    backup.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="include an additional file or directory; may be repeated",
    )
    backup.add_argument(
        "--keep",
        type=int,
        default=14,
        help="retain this many successful snapshots (default: 14; 0 keeps all)",
    )


def run_backup_command(context: CliContext) -> int:
    args = context.args
    databases = {"main": context.database_path}
    if args.include_reference:
        databases["reference"] = context.reference_database_path
    if args.include_cache:
        databases["cache"] = context.cache_database_path
    try:
        includes = [parse_include(value) for value in args.include]
        result = create_backup(
            output_dir=args.output_dir,
            databases=databases,
            includes=includes,
            keep=args.keep,
        )
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(context.json(result, indent=2, sort_keys=True))
    return 0

