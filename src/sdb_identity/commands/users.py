"""Application-user CLI commands."""

from __future__ import annotations

from dataclasses import asdict
import sys

from .context import CliContext


def register_user_parser(commands, add_parser) -> None:
    user = add_parser(
        commands,
        "user",
        "Manage authenticated application users and administrators.",
        "Passwords remain with the external authentication provider. These "
        "records decide whether an authenticated username is enabled and may "
        "access administrator-only review and fitting controls.",
    )
    subcommands = user.add_subparsers(dest="user_command", required=True)
    add = add_parser(
        subcommands, "add", "Register an authenticated username.",
        "The username must also exist in the configured authentication provider.",
    )
    add.add_argument("username")
    add.add_argument("--admin", action="store_true")
    for name, summary in (
        ("set-admin", "Grant administrator access."),
        ("remove-admin", "Remove administrator access."),
        ("enable", "Enable an application user."),
        ("disable", "Disable an application user."),
    ):
        command = add_parser(subcommands, name, summary, summary)
        command.add_argument("username")
    add_parser(
        subcommands, "list", "List application users.",
        "Shows enabled/disabled state and administrator status.",
    )


def run_user_command(context: CliContext) -> int:
    from ..access import UserService

    args = context.args
    service = UserService(context.require_sessions())
    try:
        if args.user_command == "add":
            value = service.add(args.username, admin=args.admin)
            print(context.json(_value(value)))
        elif args.user_command == "set-admin":
            print(context.json(_value(service.set_admin(args.username, True))))
        elif args.user_command == "remove-admin":
            print(context.json(_value(service.set_admin(args.username, False))))
        elif args.user_command == "enable":
            print(context.json(_value(service.set_disabled(args.username, False))))
        elif args.user_command == "disable":
            print(context.json(_value(service.set_disabled(args.username, True))))
        elif args.user_command == "list":
            for value in service.list():
                print(context.json(asdict(value)))
        else:
            raise ValueError(f"unknown user command: {args.user_command}")
    except (KeyError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


def _value(value) -> dict[str, object]:
    return {
        "username": value.username,
        "is_admin": value.is_admin,
        "disabled": value.disabled,
    }
