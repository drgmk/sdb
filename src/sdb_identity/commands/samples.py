"""Sample CLI parser registration and handlers."""

from __future__ import annotations

from dataclasses import asdict
import sys

from .context import CliContext


def register_sample_parser(
    commands,
    add_parser,
    add_actor_argument,
    add_reason_argument,
) -> None:
    sample = add_parser(
        commands,
        "sample",
        "Create, edit, inspect, and export target samples.",
        "Samples group arbitrary targets and keep small metadata such as date "
        "and note. Membership changes are audited and can drive readiness "
        "checks and sample exports.",
    )
    subcommands = sample.add_subparsers(dest="sample_command", required=True)
    create = add_parser(
        subcommands,
        "create",
        "Create a named target sample.",
        "Samples group targets for update, readiness, and export workflows. "
        "Optional date and note fields capture lightweight provenance about "
        "the sample definition.",
    )
    create.add_argument("name")
    create.add_argument("--date")
    create.add_argument("--note")
    create.add_argument("--owner")
    create.add_argument(
        "--visibility", choices=("private", "public"), default="private",
    )
    delete_sample = add_parser(
        subcommands,
        "delete",
        "Permanently delete a sample.",
        "Deletes the sample grouping, its access grants, and its membership "
        "history. Targets and their data are not deleted. A compact audited "
        "record of the deletion is retained. Use --yes to confirm.",
    )
    delete_sample.add_argument("name")
    delete_sample.add_argument(
        "--yes", action="store_true",
        help="confirm permanent deletion of the named sample",
    )
    add_actor_argument(delete_sample)
    add_reason_argument(delete_sample)
    delete_empty = add_parser(
        subcommands,
        "delete-if-empty",
        "Delete a sample only when it has no current members.",
        "Performs the emptiness check and audited deletion in one database "
        "transaction. Targets and their data are never deleted.",
    )
    delete_empty.add_argument("name")
    add_actor_argument(delete_empty)
    add_reason_argument(delete_empty)
    catalog = add_parser(
        subcommands,
        "catalog",
        "Publish the current sample views for an export root.",
        "Writes a small atomic samples.json projection without re-exporting "
        "target fitting packages.",
    )
    catalog.add_argument("--output-dir", required=True)
    set_metadata = add_parser(
        subcommands,
        "set",
        "Update sample metadata.",
        "Changes the sample date or note without changing membership. "
        "Membership additions and removals use separate audited commands.",
    )
    set_metadata.add_argument("name")
    set_metadata.add_argument("--date")
    set_metadata.add_argument("--note")
    set_access = add_parser(
        subcommands,
        "set-access",
        "Set a sample owner and public/private visibility.",
        "Private samples are visible to their owner, explicit grantees, and "
        "administrators. An empty owner leaves a legacy/admin-managed sample.",
    )
    set_access.add_argument("name")
    set_access.add_argument("--owner")
    set_access.add_argument(
        "--visibility", choices=("private", "public"), required=True,
    )
    for action in ("share", "unshare"):
        command = add_parser(
            subcommands,
            action,
            f"{'Add' if action == 'share' else 'Remove'} a sample collaborator.",
            "Collaborators can view and edit the sample grouping. Individual "
            "public SED pages retain their existing visibility.",
        )
        command.add_argument("name")
        command.add_argument("username")
    grants = add_parser(
        subcommands,
        "grants",
        "List a sample's collaborators.",
        "The owner and administrators are implicit and are not repeated here.",
    )
    grants.add_argument("name")
    add_parser(
        subcommands,
        "list",
        "List known samples.",
        "Shows sample names and stored metadata. Use this to discover sample "
        "names for update, readiness, or export commands.",
    )
    for action in ("add", "remove"):
        command = add_parser(
            subcommands,
            action,
            f"{action.title()} one target "
            f"{'to' if action == 'add' else 'from'} a sample.",
            "Membership changes are audited with actor and reason. A target "
            "can belong to any number of samples.",
        )
        command.add_argument("name")
        command.add_argument("target")
        add_actor_argument(command)
        add_reason_argument(command)
    members = add_parser(
        subcommands,
        "members",
        "List current members of a sample.",
        "Outputs the targets currently assigned to the sample. This is the "
        "membership source used by sample readiness and sample export.",
    )
    members.add_argument("name")
    readiness = add_parser(
        subcommands,
        "readiness",
        "Check whether a sample is ready for export or review.",
        "Reports missing, ambiguous, failed, dirty, and sample-relevant "
        "unresolved curated state. Database-wide unresolved curated rows "
        "remain a diagnostic count and do not block an unrelated sample. The "
        "command exits non-zero when blockers remain.",
    )
    readiness.add_argument("name")
    readiness.add_argument(
        "--providers",
        default="simbad,gaia_dr3,tycho2,2mass,allwise",
        help="comma-separated providers expected for every sample member",
    )
    import_members = add_parser(
        subcommands,
        "import",
        "Import sample membership from a file.",
        "Adds memberships in bulk while recording actor and reason. The "
        "target identities must already exist or be resolvable by the importer "
        "format.",
    )
    import_members.add_argument("name")
    import_members.add_argument("file")
    add_actor_argument(import_members)
    add_reason_argument(import_members)
    check = add_parser(
        subcommands,
        "check",
        "Check a target list against the local SDB database.",
        "Classifies each identifier as an existing target, a new target that "
        "will require SIMBAD, or an ambiguous local identifier. This command "
        "does not use the network or change the database.",
    )
    check.add_argument("file")
    acquire = add_parser(
        subcommands,
        "acquire",
        "Create an owned sample and import its target identifiers.",
        "Missing targets are resolved through SIMBAD, configured providers are "
        "updated in bulk, and every successful target is added to the sample. "
        "Failed identifiers are reported without discarding successful work.",
    )
    acquire.add_argument("name")
    acquire.add_argument("file")
    acquire.add_argument(
        "--owner",
        help="owner for a new sample; omit only for an ownerless existing sample",
    )
    acquire.add_argument("--note")
    acquire.add_argument(
        "--visibility", choices=("private", "public"), default="private",
    )
    acquire.add_argument(
        "--providers", default="",
        help="comma-separated provider override, or all; defaults to config",
    )
    add_actor_argument(acquire)
    add_reason_argument(acquire)


def run_sample_command(context: CliContext) -> int:
    from ..samples.service import SampleService

    args = context.args
    sessions = context.require_sessions()
    service = SampleService(sessions)
    try:
        if args.sample_command == "create":
            value = service.create(
                args.name,
                sample_date=args.date,
                note=args.note,
                owner_username=args.owner,
                visibility=args.visibility,
            )
            print(context.json({
                "id": value.id,
                "name": value.name,
                "owner_username": value.owner_username,
                "visibility": value.visibility,
            }))
        elif args.sample_command == "delete":
            if not args.yes:
                raise ValueError(
                    "sample deletion requires --yes; targets and their data "
                    "will not be deleted"
                )
            value = service.delete(
                args.name,
                actor=args.actor,
                reason=args.reason,
            )
            print(context.json(asdict(value)))
        elif args.sample_command == "delete-if-empty":
            value = service.delete_if_empty(
                args.name,
                actor=args.actor,
                reason=args.reason,
            )
            data = asdict(value)
            print(context.json(data))
        elif args.sample_command == "catalog":
            from ..package_export import write_sample_catalog

            value = write_sample_catalog(sessions, args.output_dir)
            print(context.json(value, sort_keys=True))
        elif args.sample_command == "set":
            value = service.set_metadata(
                args.name,
                sample_date=args.date,
                note=args.note,
            )
            print(context.json({"id": value.id, "name": value.name}))
        elif args.sample_command == "set-access":
            value = service.set_access(
                args.name,
                owner_username=args.owner,
                visibility=args.visibility,
            )
            print(context.json({
                "id": value.id,
                "name": value.name,
                "owner_username": value.owner_username,
                "visibility": value.visibility,
            }))
        elif args.sample_command == "share":
            value = service.grant(args.name, args.username)
            print(context.json({
                "sample_id": value.sample_id,
                "username": value.username,
            }))
        elif args.sample_command == "unshare":
            service.revoke(args.name, args.username)
            print(context.json({
                "sample": args.name,
                "username": args.username,
                "access": "removed",
            }))
        elif args.sample_command == "grants":
            for username in service.grants(args.name):
                print(context.json({"username": username}))
        elif args.sample_command == "list":
            for value in service.list():
                data = asdict(value)
                data["sample_date"] = (
                    value.sample_date.isoformat() if value.sample_date else None
                )
                print(context.json(data))
        elif args.sample_command in {"add", "remove"}:
            value = getattr(service, args.sample_command)(
                args.name,
                args.target,
                actor=args.actor,
                reason=args.reason,
            )
            print(
                context.json(
                    {
                        "action_id": value.id,
                        "action": value.action,
                        "sample_id": value.sample_id,
                        "target_id": value.target_id,
                    }
                )
            )
        elif args.sample_command == "members":
            for target in service.members(args.name):
                print(
                    context.json(
                        {"target_id": target.id, "sdbid": target.sdbid}
                    )
                )
        elif args.sample_command == "readiness":
            from ..samples.readiness import ReadinessService

            providers = tuple(
                value.strip()
                for value in args.providers.split(",")
                if value.strip()
            )
            report = ReadinessService(sessions).report(
                args.name,
                providers=providers,
            )
            print(context.json(asdict(report)))
            return 1 if report.status == "blocked" else 0
        elif args.sample_command == "check":
            from ..samples.checks import SampleTargetCheckService
            from ..samples.service import sample_references

            result = SampleTargetCheckService(sessions).check(
                sample_references(args.file)
            )
            print(context.json(result.as_dict(), sort_keys=True))
            return 1 if result.ambiguous_count else 0
        elif args.sample_command == "acquire":
            if args.offline:
                raise ValueError("sample acquire is unavailable in offline mode")
            from .services import build_update_service
            from ..hierarchy.matching import HierarchyMatchingService
            from ..live_providers import AstroqueryGaia, AstroquerySimbad
            from ..samples.acquisition import SampleAcquisitionService
            from ..samples.service import sample_references
            from ..service import IdentityService
            from ..target_import import TargetImportService
            from ..update import DEFAULT_PROVIDERS

            configured = tuple(
                value.strip() for value in args.providers.split(",")
                if value.strip()
            )
            if configured == ("all",):
                providers = (
                    "simbad",
                    *context.config.catalog_providers(DEFAULT_PROVIDERS[1:]),
                )
            elif "all" in configured:
                raise ValueError("--providers may use all only by itself")
            elif configured:
                providers = configured
            else:
                providers = (
                    "simbad",
                    *context.config.catalog_providers(DEFAULT_PROVIDERS[1:]),
                )
            importer = TargetImportService(
                sessions,
                identity_service=IdentityService(
                    sessions,
                    simbad=AstroquerySimbad(),
                    gaia=AstroqueryGaia(),
                ),
                update_service=build_update_service(
                    sessions,
                    context.reference_database_path,
                    reporter=context.reporter,
                ),
                hierarchy_service=HierarchyMatchingService(sessions),
                reporter=context.reporter,
            )
            with context.provider_output():
                result = SampleAcquisitionService(
                    sessions, importer,
                ).acquire(
                    args.name,
                    sample_references(args.file),
                    owner_username=args.owner,
                    visibility=args.visibility,
                    note=args.note,
                    providers=providers,
                    actor=args.actor,
                    reason=args.reason,
                )
            print(context.json(result.as_dict(), sort_keys=True))
            update = result.import_result.update_summary
            return 1 if (
                result.failed_count or (update is not None and update.failed)
            ) else 0
        else:
            value = service.import_members(
                args.name,
                args.file,
                actor=args.actor,
                reason=args.reason,
            )
            print(context.json(value))
    except (KeyError, PermissionError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0
