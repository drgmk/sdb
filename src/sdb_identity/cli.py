from __future__ import annotations

import argparse
import os
import sys

from .access import UserService
from .commands.alma import register_alma_parser, run_alma_command
from .commands.batch import BATCH_COMMANDS, register_batch_parsers, run_batch_command
from .commands.backup import register_backup_parser, run_backup_command
from .commands.cache import register_cache_parser, run_cache_command
from .commands.catalogs import (
    CATALOG_COMMANDS,
    register_catalog_parsers,
    run_catalog_command,
)
from .commands.context import CliContext
from .commands.datasets import register_dataset_parser, run_dataset_command
from .commands.exports import EXPORT_COMMANDS, register_export_parsers, run_export_command
from .commands.hierarchy import register_hierarchy_parser, run_hierarchy_command
from .commands.maintenance import register_maintenance_parser, run_maintenance_command
from .commands.photometry import register_photometry_parser, run_photometry_command
from .commands.reference import register_reference_parser, run_reference_command
from .commands.review import REVIEW_COMMANDS, register_review_parsers, run_review_command
from .commands.samples import register_sample_parser, run_sample_command
from .commands.services_check import register_services_parser, run_services_command
from .commands.spectra import register_spectra_parser, run_spectra_command
from .commands.targets import TARGET_COMMANDS, register_target_parsers, run_target_command
from .commands.update import register_update_parser, run_update_command
from .commands.users import register_user_parser, run_user_command
from .database import init_database, make_session_factory


def _add_parser(subparsers, name: str, summary: str, detail: str, **kwargs):
    return subparsers.add_parser(
        name,
        help=summary,
        description=f"{summary}\n\n{detail}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        **kwargs,
    )


def _add_actor_argument(
    command: argparse.ArgumentParser, *, when: str | None = None,
) -> None:
    label = "enabled username in this database"
    if when is not None:
        label += f" for --{when.replace('_', '-')}"
    command.add_argument(
        "--actor",
        metavar="USERNAME",
        help=f"{label}; defaults to SDB_ACTOR, then operator.actor in config",
    )
    command.set_defaults(_operator_audit=True, _operator_audit_when=when)


def _add_reason_argument(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--reason",
        help="audit reason; a contextual description is generated when omitted",
    )


def _prepare_operator_audit(context: CliContext) -> None:
    args = context.args
    if not getattr(args, "_operator_audit", False):
        return
    when = args._operator_audit_when
    if when is not None and not getattr(args, when):
        return
    actor = context.config.operator_actor(args.actor)
    if actor is None:
        raise ValueError(
            "actor is required; pass --actor USERNAME, set SDB_ACTOR, "
            "or configure operator.actor"
        )
    args.actor = UserService(context.require_sessions()).require_active(actor).username


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="sdb",
        description=(
            "Manage the Python SDB identity, catalog, sample, and export "
            "database. Commands are designed to preserve provenance and record "
            "reviewable decisions rather than editing provider results in place."
        ),
    )
    result.add_argument(
        "--config",
        default=os.environ.get("SDB_CONFIG"),
        help=(
            "TOML configuration file; defaults to SDB_CONFIG, then "
            "~/.config/sdb/config.toml plus ./sdb.toml"
        ),
    )
    result.add_argument("--database", default=os.environ.get("SDB_DATABASE", "sdb.sqlite"))
    result.add_argument(
        "--reference-database",
        default=os.environ.get("SDB_REFERENCE_DATABASE", "sdb-reference.sqlite"),
    )
    result.add_argument(
        "--cache-database",
        default=os.environ.get("SDB_CACHE_DATABASE", "sdb-cache.sqlite"),
    )
    result.add_argument(
        "--compact-json",
        action="store_true",
        help=(
            "write JSON on one line for scripts and JSONL-style consumers; "
            "by default JSON output is indented for interactive review"
        ),
    )
    result.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="suppress interactive progress indicators",
    )
    result.add_argument(
        "--progress",
        action="store_true",
        help=(
            "force progress indicators even when stderr is not detected as an "
            "interactive terminal"
        ),
    )
    result.add_argument("--offline", action="store_true", help="do not query SIMBAD or Gaia")
    commands = result.add_subparsers(dest="command", required=True)
    _add_parser(commands, "init", "Create or migrate the SDB SQLite database.", "Initialises the main database if it does not exist and applies any pending Alembic migrations. Use this before adding targets, and back up existing databases before upgrading.")
    register_target_parsers(
        commands, _add_parser, _add_actor_argument, _add_reason_argument,
    )
    register_review_parsers(commands, _add_parser)
    register_catalog_parsers(
        commands, _add_parser, _add_actor_argument, _add_reason_argument,
    )
    register_export_parsers(commands, _add_parser)
    register_backup_parser(commands, _add_parser)
    register_maintenance_parser(commands, _add_parser)
    register_update_parser(commands, _add_parser)
    register_alma_parser(commands, _add_parser)
    register_cache_parser(commands, _add_parser)
    register_hierarchy_parser(
        commands, _add_parser, _add_actor_argument, _add_reason_argument,
    )
    register_sample_parser(
        commands, _add_parser, _add_actor_argument, _add_reason_argument,
    )
    register_user_parser(commands, _add_parser)
    register_batch_parsers(commands, _add_parser)
    register_photometry_parser(
        commands, _add_parser, _add_actor_argument, _add_reason_argument,
    )
    register_dataset_parser(
        commands, _add_parser, _add_actor_argument, _add_reason_argument,
    )
    register_reference_parser(commands, _add_parser)
    register_services_parser(commands, _add_parser)
    register_spectra_parser(
        commands, _add_parser, _add_actor_argument, _add_reason_argument,
    )
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        from .config import load_config

        args.sdb_config = load_config(args.config)
        args.sdb_config.apply_environment_defaults()
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    from .progress import ProgressReporter

    reporter = ProgressReporter.for_cli(quiet=args.quiet, force=args.progress)
    context = CliContext.from_args(args, reporter)
    if args.command == "backup":
        return run_backup_command(context)
    if args.command == "maintenance":
        return run_maintenance_command(context)
    if args.command == "cache":
        return run_cache_command(context)
    if args.command == "services":
        return run_services_command(context)
    path = context.database_path
    if args.command == "init":
        init_database(path)
        print(path.resolve())
        return 0
    if args.command == "reference":
        return run_reference_command(context)
    if not path.exists():
        print(f"database does not exist: {path}; run 'sdb init'", file=sys.stderr)
        return 2
    sessions = make_session_factory(path)
    context = context.with_sessions(sessions)
    try:
        _prepare_operator_audit(context)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    if args.command in TARGET_COMMANDS:
        return run_target_command(context)
    if args.command in CATALOG_COMMANDS:
        return run_catalog_command(context)
    if args.command in REVIEW_COMMANDS:
        return run_review_command(context)
    if args.command in EXPORT_COMMANDS:
        return run_export_command(context)
    if args.command == "update":
        return run_update_command(context)
    if args.command in BATCH_COMMANDS:
        return run_batch_command(context)
    if args.command == "alma":
        return run_alma_command(context)
    if args.command == "hierarchy":
        return run_hierarchy_command(context)
    if args.command == "sample":
        return run_sample_command(context)
    if args.command == "user":
        return run_user_command(context)
    if args.command == "photometry":
        return run_photometry_command(context)
    if args.command == "dataset":
        return run_dataset_command(context)
    if args.command == "spectra":
        return run_spectra_command(context)


if __name__ == "__main__":
    raise SystemExit(main())
