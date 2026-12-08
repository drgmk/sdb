"""Remote catalogue diagnostics; no database access needed."""

from dataclasses import asdict
import sys

from .context import CliContext
from ..service_health import OPERATIONS, check_services


def register_services_parser(commands, add_parser) -> None:
    services = add_parser(
        commands, "services", "Diagnose remote catalogue services.",
        "Check the endpoints used by SDB and optional mirrors without "
        "changing provider configuration or opening a database.",
    )
    subcommands = services.add_subparsers(dest="services_command", required=True)
    check = add_parser(
        subcommands, "check", "Check individual mirrors with small real queries.",
        "Checks each active and check-only endpoint independently. "
        "Exit status is 0 when all selected probes pass, 1 when any fails "
        "(including check-only mirrors), and 2 for invalid settings.",
    )
    check.add_argument(
        "services", nargs="*", metavar="SERVICE",
        help=f"select from {', '.join(OPERATIONS)} (default: all)",
    )
    check.add_argument("--timeout", type=float, default=8, help="seconds per request (default: 8)")
    check.add_argument("--json", action="store_true", help="emit structured results")


def run_services_command(context: CliContext) -> int:
    args = context.args
    if context.offline:
        print("service checks are unavailable in offline mode", file=sys.stderr)
        return 2
    try:
        with context.provider_output():
            results = check_services(context.config, args.services, timeout=args.timeout)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    if args.json:
        print(context.json({"checks": [asdict(result) for result in results]}))
    else:
        _print_checks(results)
    return int(any(result.status != "ok" for result in results))


def _print_checks(results) -> None:
    headings = ("Service", "Role", "Endpoint", "Result", "Time", "Check")
    rows = [
        (
            result.probe.service, result.probe.role, result.probe.endpoint,
            result.status.replace("_", " "), f"{result.elapsed_seconds:.2f}s",
            f"{result.probe.operation}: {result.detail}",
        )
        for result in results
    ]
    columns = tuple(zip(headings, *rows))
    widths = [max(map(len, values)) for values in columns[:-1]]
    for row in (headings, *rows):
        print("  ".join(
            [value.ljust(width) for value, width in zip(row, widths)] + [row[-1]],
        ))
