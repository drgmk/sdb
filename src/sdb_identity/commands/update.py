"""Provider update CLI command."""

from __future__ import annotations

from dataclasses import asdict
import os
import sys
from urllib.parse import urlsplit

from ..catalogs.registry import REMOTE_CATALOG_PROVIDERS, SNAPSHOT_CATALOG_PROVIDERS
from .context import CliContext


def register_update_parser(commands, add_parser) -> None:
    update = add_parser(
        commands,
        "update",
        "Fill missing provider results for selected targets.",
        "Updates one target, a sample, or all targets without repeating completed "
        "current results unless --force is supplied. It can run bounded workers, "
        "use bulk-capable stages, and apply reference snapshots. Progress goes "
        "to stderr; use the global --progress option to show it when redirected. "
        "Run `sdb "
        "export` separately to reconcile fitting packages.",
    )
    update.add_argument("target", nargs="?")
    update.add_argument("--all", action="store_true", dest="update_all")
    update.add_argument("--sample")
    update.add_argument("--force", action="store_true")
    update.add_argument("--providers", default="")
    update.add_argument("--workers", type=int, default=4)
    update.add_argument("--chunk-size", type=int, default=500)


def _report_update_plan(context: CliContext, providers: tuple[str, ...]) -> None:
    reporter = context.reporter
    if not reporter.enabled and not reporter.event_path:
        return
    args = context.args
    scope = (
        "all targets" if args.update_all
        else f"sample {args.sample!r}" if args.sample is not None
        else f"target {args.target!r}"
    )
    reporter.step(
        f"Update {scope} · providers: {', '.join(providers)}"
        f" · batch size: {args.chunk_size:,}" + (" · force refresh" if args.force else "")
    )
    sources = ", ".join(str(path.resolve()) for path in context.config.sources)
    reporter.step(
        f"Config: {sources}" if sources else
        "Config: no TOML loaded (using defaults and environment; see --config)"
    )
    reporter.step(f"Database: {context.database_path.resolve()}")
    if any(provider in SNAPSHOT_CATALOG_PROVIDERS for provider in providers):
        reporter.step(f"Reference database: {context.reference_database_path.resolve()}")
    if "simbad" in providers:
        from astroquery.simbad import conf
        from ..astroquery_config import SIMBAD_SERVER_ENV
        from ..external_services import service_server

        host = service_server(os.environ.get(SIMBAD_SERVER_ENV), default=conf.server)
        reporter.step(f"SIMBAD TAP: {host}")
    remote = set(providers).intersection(REMOTE_CATALOG_PROVIDERS)
    if remote:
        from ..astroquery_config import configured_vizier_servers

        reporter.step(f"VizieR mirror order: {' → '.join(configured_vizier_servers())}")
    if "gaia_dr3" in remote:
        from ..catalogs.adapters.gaia import DEFAULT_GAIA_TAP_URL, GAIA_TAP_URL_ENV

        url = os.environ.get(GAIA_TAP_URL_ENV, DEFAULT_GAIA_TAP_URL)
        reporter.step(f"Gaia Archive TAP fallback: {urlsplit(url).hostname or 'configured endpoint'}")
    if remote.intersection({"2mass", "allwise"}):
        from astroquery.ipac.irsa import conf

        reporter.step(f"IRSA TAP route: {urlsplit(conf.tap_url).hostname or 'configured endpoint'}")


def run_update_command(context: CliContext) -> int:
    from .services import build_update_service
    from ..update import DEFAULT_PROVIDERS

    args = context.args
    sessions = context.require_sessions()
    selectors = sum((
        args.target is not None,
        args.update_all,
        args.sample is not None,
    ))
    if selectors != 1:
        print("provide exactly one of TARGET, --all, or --sample", file=sys.stderr)
        return 2
    if args.workers < 1:
        print("--workers must be at least 1", file=sys.stderr)
        return 2
    if args.chunk_size < 1:
        print("--chunk-size must be at least 1", file=sys.stderr)
        return 2
    explicit_providers = tuple(
        value.strip() for value in args.providers.split(",") if value.strip()
    )
    providers = explicit_providers or (
        "simbad",
        *context.config.catalog_providers(DEFAULT_PROVIDERS[1:]),
    )
    if args.offline and any(
        provider not in SNAPSHOT_CATALOG_PROVIDERS for provider in providers
    ):
        print(
            "offline update supports only downloaded reference providers",
            file=sys.stderr,
        )
        return 2
    try:
        _report_update_plan(context, providers)
        with context.provider_output():
            service = build_update_service(
                sessions,
                context.reference_database_path,
                workers=args.workers,
                bulk_chunk_size=args.chunk_size,
                offline=args.offline,
                reporter=context.reporter,
            )
            if args.update_all:
                summary = service.update_all(
                    force=args.force, providers=providers,
                )
            elif args.sample is not None:
                from ..samples.service import SampleService

                members = SampleService(sessions).members(args.sample)
                summary = service.update_targets(
                    [target.id for target in members],
                    force=args.force,
                    providers=providers,
                )
            else:
                summary = service.update_target(
                    args.target,
                    force=args.force,
                    providers=providers,
                )
        result = asdict(summary)
        context.reporter.step(
            f"Update complete: {summary.target_count:,} targets · "
            f"{summary.refreshed:,} refreshed · {summary.skipped:,} already current · "
            f"{summary.missing:,} missing · {summary.failed:,} failed or deferred"
        )
        print(context.json(result, sort_keys=True))
        return 1 if summary.failed else 0
    except (KeyError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 2
