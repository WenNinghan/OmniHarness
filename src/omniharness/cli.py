import argparse
import asyncio
import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

from .db import make_engine, make_session_factory
from .security import create_pairing_code, init_secrets
from .settings import Settings


def migrate(settings: Settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    command.upgrade(config, "head")


def run_async(coro):
    # psycopg async requires a Selector event loop on Windows. The choice is
    # made before creating the loop, including during checkpoint bootstrap.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        return runner.run(coro)


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(prog="omniharness")
    sub = parser.add_subparsers(dest="command", required=True)
    for simple in ("serve", "worker", "bootstrap", "migrate", "init-secrets", "auth-code", "plugins"):
        sub.add_parser(simple)

    p_verify = sub.add_parser("verify-receipt", help="Verify an exported .omnirun.json execution receipt offline")
    p_verify.add_argument("receipt_file", type=Path)
    p_verify.add_argument("--master-key-file", type=Path, default=None)

    p_outline = sub.add_parser("outline", help="Generate a deterministic AST/structural outline for a workspace")
    p_outline.add_argument("workspace", type=Path, nargs="?", default=Path("."))
    p_outline.add_argument("--path-prefix", default=".")
    p_outline.add_argument("--max-files", type=int, default=80)

    p_calc = sub.add_parser("calc", help="Run exact arithmetic inside the PEP 578 isolated calculator")
    p_calc.add_argument("code")
    p_calc.add_argument("--vars", default="{}", help="JSON object of variables")
    p_calc.add_argument("--timeout", type=float, default=5.0)

    p_mcp = sub.add_parser("serve-mcp", help="Run OmniHarness fail-closed workspace & verifier MCP server (stdio)")
    p_mcp.add_argument("--workspace", type=Path, required=True)
    p_mcp.add_argument("--allow-write", action="store_true", help="Explicitly opt into SHA-verified workspace_patch & rollback")
    p_mcp.add_argument("--storage-dir", type=Path, default=None)

    p_bench = sub.add_parser("bench", help="Run HarnessBench offline chaos & epistemic honesty suite")
    p_bench.add_argument("--chaos-only", action="store_true")
    p_bench.add_argument("--tier2-discover", action="store_true")
    p_bench.add_argument("--tier2-selftest", action="store_true")

    p_lite = sub.add_parser("lite", help="Start zero-Docker single-process Lite Mode workbench")
    p_lite.add_argument("--workspace", type=Path, default=None, help="Optional local workspace for read-only AST outline")
    p_lite.add_argument("--data-dir", type=Path, default=None, help="Lite SQLite data directory")
    p_lite.add_argument("--host", default="127.0.0.1")
    p_lite.add_argument("--port", type=int, default=8799)
    p_lite.add_argument("--no-worker", action="store_true", help="Disable embedded background worker")

    args = parser.parse_args(argv)
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGSMITH_TRACING_V2"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"

    # Standalone offline subcommands do not require database/secret initialization.
    if args.command == "verify-receipt":
        import json

        from .sdk import verify_receipt_file

        result = verify_receipt_file(args.receipt_file, master_key_path=args.master_key_file)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result.get("valid"):
            sys.exit(2)
        return
    if args.command == "outline":
        import json

        from .workspace_outline import outline_directory

        result = outline_directory(args.workspace, path_prefix=args.path_prefix, max_files=args.max_files)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "calc":
        import json

        from .sandbox_calc import run_isolated_calc

        variables = json.loads(args.vars)
        result = run_isolated_calc(args.code, variables=variables, timeout_seconds=args.timeout)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result.get("ok"):
            sys.exit(2)
        return
    if args.command == "serve-mcp":
        from .mcp_server import create_omniharness_mcp_server

        server = create_omniharness_mcp_server(
            args.workspace,
            allow_write=bool(args.allow_write),
            storage_root=args.storage_dir,
        )
        server.run(transport="stdio")
        return
    if args.command == "bench":
        import json

        from .harness_bench import run_harness_bench

        include_tier2 = not args.chaos_only
        include_chaos = not args.tier2_discover
        report = run_harness_bench(
            include_tier2=include_tier2,
            include_chaos=include_chaos,
            run_tier2_selftest=bool(args.tier2_selftest),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if include_chaos and not report["tier3_chaos_epistemic"]["all_passed"]:
            sys.exit(2)
        if args.tier2_selftest and not report.get("tier2_multifile_selftest", {}).get("all_passed", False):
            sys.exit(2)
        return
    if args.command == "lite":
        from .lite_runtime import run_lite_server

        run_lite_server(
            workspace_root=args.workspace,
            data_dir=args.data_dir,
            host=args.host,
            port=args.port,
            embed_worker=not args.no_worker,
        )
        return

    settings = Settings()
    if args.command in {"init-secrets", "bootstrap"}:
        init_secrets(settings)
    if args.command in {"migrate", "bootstrap"}:
        migrate(settings)
        if args.command == "bootstrap" and settings.enable_agent:
            from .checkpoint_fencing import initialize_checkpoint_schema
            from .m3_worker import _checkpoint_url

            if not settings.database_url.startswith("postgresql+psycopg://"):
                raise ValueError("Agent checkpoint initialization requires PostgreSQL")
            run_async(initialize_checkpoint_schema(_checkpoint_url(settings.database_url),
                                                   schema=settings.checkpoint_schema))
        print("Database migration complete. No credentials were printed.")
    elif args.command == "auth-code":
        engine = make_engine(settings)
        try:
            code = create_pairing_code(make_session_factory(engine))
            print("One-time local pairing code (expires in 15 minutes):")
            print(code)
        finally:
            engine.dispose()
    elif args.command == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(settings), host=settings.host, port=settings.port, access_log=False)
    elif args.command == "worker":
        from .worker import Worker

        try:
            run_async(Worker(settings).serve())
        except KeyboardInterrupt:
            pass
    elif args.command == "plugins":
        import json

        from .plugins import discover_plugins

        print(json.dumps(discover_plugins(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("OmniHarness could not start. Check database availability, migration and configured paths.", file=sys.stderr)
        sys.exit(1)
