"""Local spectral-product import and review commands."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import sys

from .context import CliContext


def register_spectra_parser(
    commands, add_parser, add_actor_argument, add_reason_argument,
) -> None:
    parser = add_parser(
        commands,
        "spectra",
        "Import, inspect, and assign spectral products.",
        "Stores original reduced spectra in assets.root, records their "
        "provenance and segment metadata in SQLite, and exports selected "
        "products through spectra.yml. Product decisions normally apply to "
        "every segment; use --segment only for exceptional module-level "
        "eligibility differences.",
    )
    subcommands = parser.add_subparsers(dest="spectra_command", required=True)

    import_ = subcommands.add_parser(
        "import",
        help="import one local reduced spectrum",
        description=(
            "Copy a reduced spectral file into the checksum-backed asset "
            "store and make its initial observation/contributor assignment."
        ),
    )
    import_.add_argument("file")
    import_.add_argument("target", help="observation-scope target")
    import_.add_argument(
        "--contributors", nargs="+", required=True,
        help="physical target(s) whose models contribute to the spectrum",
    )
    import_.add_argument("--provider")
    import_.add_argument("--release")
    import_.add_argument("--product-key")
    import_.add_argument("--source-id")
    import_.add_argument(
        "--format", required=True,
        help="SDF reader key, such as cassis-irs or csv",
    )
    import_.add_argument("--instrument")
    import_.add_argument("--mode")
    import_.add_argument("--observation-id")
    import_.add_argument("--target-name")
    import_.add_argument("--ra", type=float, dest="ra_deg")
    import_.add_argument("--dec", type=float, dest="dec_deg")
    import_.add_argument("--bibcode")
    import_.add_argument("--source-url")
    import_.add_argument("--access-url")
    add_actor_argument(import_)
    add_reason_argument(import_)

    status = subcommands.add_parser(
        "status", help="show spectra relevant to a target",
    )
    status.add_argument("target")

    assign = subcommands.add_parser(
        "assign", help="replace a product's observation and contributors",
    )
    assign.add_argument("product_id", type=int)
    assign.add_argument("target", help="observation-scope target")
    assign.add_argument("--contributors", nargs="+", required=True)
    add_actor_argument(assign)
    add_reason_argument(assign)

    for name, included in (("include", True), ("exclude", False)):
        command = subcommands.add_parser(
            name,
            help=f"{name} a product or one exceptional segment",
        )
        command.add_argument("product_id", type=int)
        command.add_argument("--segment")
        command.set_defaults(spectral_included=included)
        add_actor_argument(command)
        add_reason_argument(command)

    inherit = subcommands.add_parser(
        "inherit-segment",
        help="restore product-level contributor and eligibility defaults",
    )
    inherit.add_argument("product_id", type=int)
    inherit.add_argument("segment")
    add_actor_argument(inherit)
    add_reason_argument(inherit)


def run_spectra_command(context: CliContext) -> int:
    from ..spectra import SpectralService, inspect_spectral_asset

    args = context.args
    root = context.config.asset_root()
    if root is None and args.spectra_command == "import":
        print(
            "spectral commands require assets.root or SDB_ASSET_ROOT",
            file=sys.stderr,
        )
        return 2
    service = SpectralService(
        context.require_sessions(), root if root is not None else Path.cwd(),
    )
    try:
        if args.spectra_command == "import":
            inspection = inspect_spectral_asset(args.file, args.format)

            def inferred(explicit, automatic, label):
                value = explicit or automatic
                if value is None:
                    raise ValueError(
                        f"--{label} is required for {args.format} spectra"
                    )
                return value

            result = service.import_file(
                args.file,
                provider=inferred(
                    args.provider, inspection.provider or "local", "provider"
                ),
                release=inferred(
                    args.release, inspection.release or "local", "release"
                ),
                product_key=inferred(
                    args.product_key, inspection.product_key, "product-key"
                ),
                source_id=inferred(
                    args.source_id, inspection.source_id, "source-id"
                ),
                format=args.format,
                observation_target=args.target,
                contributors=args.contributors,
                actor=args.actor,
                reason=args.reason,
                instrument=inferred(
                    args.instrument, inspection.instrument, "instrument"
                ),
                mode=args.mode or inspection.mode,
                observation_id=args.observation_id or inspection.observation_id,
                target_name=args.target_name or inspection.target_name,
                ra_deg=args.ra_deg if args.ra_deg is not None else inspection.ra_deg,
                dec_deg=(
                    args.dec_deg if args.dec_deg is not None else inspection.dec_deg
                ),
                observed_at=inspection.observed_at,
                bibcode=args.bibcode or inspection.bibcode,
                source_url=args.source_url,
                access_url=args.access_url,
                metadata=inspection.metadata,
                segments=inspection.segments,
            )
            print(context.json(asdict(result), sort_keys=True))
        elif args.spectra_command == "status":
            print(context.json({
                "target": args.target,
                "products": service.status(args.target),
            }, sort_keys=True))
        elif args.spectra_command == "assign":
            service.assign_product(
                args.product_id,
                args.target,
                args.contributors,
                actor=args.actor,
                reason=args.reason,
            )
            print(context.json({"product_id": args.product_id, "updated": True}))
        elif args.spectra_command in {"include", "exclude"}:
            if args.segment is None:
                service.set_product_included(
                    args.product_id,
                    args.spectral_included,
                    actor=args.actor,
                    reason=args.reason,
                )
            else:
                service.set_segment_override(
                    args.product_id,
                    args.segment,
                    included=args.spectral_included,
                    actor=args.actor,
                    reason=args.reason,
                )
            print(context.json({
                "product_id": args.product_id,
                "segment": args.segment,
                "included": args.spectral_included,
            }, sort_keys=True))
        elif args.spectra_command == "inherit-segment":
            service.set_segment_override(
                args.product_id,
                args.segment,
                included=None,
                inherit_contributors=True,
                inherit_eligibility=True,
                actor=args.actor,
                reason=args.reason,
            )
            print(context.json({
                "product_id": args.product_id,
                "segment": args.segment,
                "inherited": True,
            }, sort_keys=True))
        else:
            raise ValueError(f"unknown spectra command: {args.spectra_command}")
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0
