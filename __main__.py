"""Mendicant canonical entrypoint (FR-7.01).

``mendicant`` launches the operator console. ``mendicant --fixture`` runs
against a disposable embedded PostgreSQL with an inert loopback-only LLM
profile and no MCP servers, so the full surface works with zero external
dependencies. ``mendicant --legacy`` opens the inherited Mitsu companion
chat (kept for attribution; not the assessment platform). Startup and
shutdown logs are redacted (FR-7.19).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

logger = logging.getLogger("mendicant")


def _configure_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("MENDICANT_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )


def _fixture_database_url() -> str:
    """Disposable embedded PostgreSQL for fixture mode."""
    import pgserver

    pgdata = os.environ.get("MENDICANT_FIXTURE_PGDATA", "/tmp/mendicant-fixture-pgdata")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        os.makedirs(runtime, exist_ok=True)
    server = pgserver.get_server(pgdata)

    async def create_db() -> str:
        import asyncpg

        conn = await asyncpg.connect(database="postgres", user="postgres", host=pgdata)
        try:
            await conn.execute('CREATE DATABASE "mendicant_fixture"')
        except Exception:
            pass  # exists: reuse the disposable database
        finally:
            await conn.close()
        return f"postgresql+asyncpg://postgres@/mendicant_fixture?host={pgdata}"

    return asyncio.run(create_db())


async def _run_mendicant(arguments: argparse.Namespace) -> int:
    from mitsu.agents.bootstrap import build_runtime
    from mitsu.tui.mendicant import MendicantApp

    database_url = arguments.db or os.environ.get("MENDICANT_DB")
    fixture = arguments.fixture or not database_url
    if fixture and database_url is None:
        try:
            database_url = _fixture_database_url()
        except ImportError:
            print(
                "fixture mode needs the 'pgserver' package (embedded PostgreSQL).\n"
                "Install it, or pass --db / set MENDICANT_DB.",
                file=sys.stderr,
            )
            return 2

    handles = await build_runtime(
        database_url,
        fixture=fixture,
        engagement_name=arguments.engagement,
    )
    await handles.start()
    app = MendicantApp(handles.context, bus=handles.bus)
    try:
        app.run()
    finally:
        await handles.shutdown()
        logger.info("mendicant shutdown complete")
    return 0


def _admin_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mendicant admin",
        description=(
            "Read-only administrative operations (FR-9.05): status, config "
            "validation, diagnostic export and migration checks. Never starts "
            "the fleet, MCP servers, or any assessment action."
        ),
    )
    parser.add_argument(
        "action",
        choices=["status", "validate-config", "export-diagnostics", "check-migrations"],
    )
    parser.add_argument(
        "path",
        nargs="?",
        help="config path (validate-config) or output path (export-diagnostics)",
    )
    parser.add_argument("--db", help="PostgreSQL DSN (default: $MENDICANT_DB)")
    parser.add_argument(
        "--fixture",
        action="store_true",
        help="target the disposable embedded PostgreSQL (fixture mode)",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON")
    return parser


def _run_admin_sync(arguments: argparse.Namespace, admin_args: list[str]) -> int:
    import json
    from pathlib import Path

    from mitsu.agents import admin as admin_ops

    args = _admin_parser().parse_args(admin_args)

    if args.action == "validate-config":
        if not args.path:
            print("error: validate-config needs a config document path", file=sys.stderr)
            return 2
        report = admin_ops.validate_config_file(Path(args.path))
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            if report["preview"]:
                print(report["preview"])
            for issue in report["issues"]:
                print(f"issue: {issue}")
            print("validation:", "ok" if report["ok"] else "failed")
        return 0 if report["ok"] else 1

    # The top-level parser may have consumed --db/--fixture before the
    # "admin" positional, so fall back to the outer namespace.
    database_url = args.db or arguments.db or os.environ.get("MENDICANT_DB")
    if database_url is None:
        if args.fixture or arguments.fixture:
            try:
                database_url = _fixture_database_url()
            except ImportError:
                print(
                    "fixture mode needs the 'pgserver' package, or pass --db.",
                    file=sys.stderr,
                )
                return 2
        else:
            print(
                f"error: admin {args.action} needs --db, $MENDICANT_DB, or --fixture",
                file=sys.stderr,
            )
            return 2

    if args.action == "status":
        report = asyncio.run(admin_ops.admin_status(database_url))
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            print(admin_ops.render_status(report))
        return 0 if report["health"]["database"]["status"] == "ok" else 1

    if args.action == "export-diagnostics":
        bundle = asyncio.run(admin_ops.export_diagnostics(database_url))
        payload = json.dumps(bundle, indent=2, sort_keys=True)
        if args.path:
            Path(args.path).write_text(payload + "\n", encoding="utf-8")
            print(f"diagnostic bundle written to {args.path} (redacted)")
        else:
            print(payload)
        return 0

    # check-migrations
    report = asyncio.run(admin_ops.check_migrations(database_url))
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(admin_ops.render_migrations(report))
    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="mendicant",
        description="Mendicant: multi-agent authorized red-teaming operator console.",
    )
    parser.add_argument("--db", help="PostgreSQL DSN (default: $MENDICANT_DB, else fixture mode)")
    parser.add_argument(
        "--fixture",
        action="store_true",
        help="fixture mode: disposable embedded PostgreSQL, inert LLM, no MCP servers",
    )
    parser.add_argument(
        "--engagement",
        help="open a named engagement row at startup (default: none)",
    )
    parser.add_argument(
        "--legacy",
        action="store_true",
        help="launch the inherited Mitsu companion chat instead of the Mendicant console",
    )
    parser.add_argument(
        "command",
        nargs="?",
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "admin_args",
        nargs="*",
        help=argparse.SUPPRESS,
    )
    arguments = parser.parse_args(argv)
    _configure_logging()

    if arguments.command == "admin":
        sys.exit(_run_admin_sync(arguments, arguments.admin_args))

    if arguments.legacy:
        # Inherited companion app kept for attribution. It manages its own
        # argv; strip our flags so its parser sees a clean invocation.
        sys.argv = [sys.argv[0]]
        from mitsu.tui.app import main as legacy_main

        legacy_main()
        return

    try:
        exit_code = asyncio.run(_run_mendicant(arguments))
    except KeyboardInterrupt:
        exit_code = 130
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
