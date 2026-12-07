"""Command line interface (DESIGN.md sections 6.3 and 10).

``serve`` (the default) runs the MCP server. All other commands are operator tools that act on
the state database and are intentionally not reachable through MCP.

Exit codes: 0 success, 1 runtime failure or refusal, 2 configuration error.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .api.capabilities import dvr_fingerprint
from .api.client import DvrClient
from .api.private import PrivateApi
from .app import App
from .config import Settings, load_settings
from .errors import ChannelsError, ConfigError
from .logging import configure_logging
from .netpolicy import parse_dvr_url, parse_networks, resolve_and_validate
from .services.approval import (
    approve_plan,
    operator_identity,
    reject_plan,
    render_plan,
    resolve_operation,
)
from .services.verify import run_verification
from .state.database import StateStore, instance_lock

EXIT_OK, EXIT_FAIL, EXIT_CONFIG = 0, 1, 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="channels-dvr-mcp",
        description="Independent MCP server for Channels DVR (read-only by default).",
    )
    parser.add_argument("--config", type=Path, help="path to a TOML configuration file")
    parser.add_argument("--transport", choices=["stdio", "http"], help="override transport")
    parser.add_argument("--dvr-url", help="override the DVR origin (non-secret)")
    parser.add_argument("--bind-host", help="override the HTTP bind host")
    parser.add_argument("--port", type=int, help="override the HTTP port")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument("--version", action="version", version=f"channels-dvr-mcp {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("serve", help="run the MCP server (default)")
    sub.add_parser("plans", help="list pending plans")
    p = sub.add_parser("show", help="show a plan")
    p.add_argument("plan_id")
    p = sub.add_parser("approve", help="interactively approve a plan (TTY required)")
    p.add_argument("plan_id")
    p = sub.add_parser("reject", help="reject a plan")
    p.add_argument("plan_id")
    sub.add_parser("operations", help="list recent operations")
    p = sub.add_parser("resolve", help="record the real outcome of an UNKNOWN operation")
    p.add_argument("operation_id")
    p.add_argument("--as", dest="outcome", choices=["succeeded", "failed"], required=True)
    p = sub.add_parser("verify", help="verify private endpoints on a designated test DVR")
    p.add_argument("--series-id", required=True, help="a guide SeriesID to use for the checks")
    p.add_argument("--exercise-create", action="store_true", help="create one disposable pass")
    p = sub.add_parser("healthcheck", help="liveness probe of a running HTTP server")
    p.add_argument("--local", action="store_true", help="probe 127.0.0.1")
    p.add_argument(
        "--port",
        type=int,
        dest="healthcheck_port",
        help="HTTP port to probe (default: global --port or 8101)",
    )
    sub.add_parser("check-config", help="validate configuration and DVR address policy")
    p = sub.add_parser("fake-dvr", help="run a synthetic DVR for demos and tests")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--fake-port", type=int, default=18089)
    return parser


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "transport": args.transport,
        "dvr_url": args.dvr_url,
        "bind_host": args.bind_host,
        "port": args.port,
        "log_level": args.log_level,
    }


def _settings(args: argparse.Namespace) -> Settings:
    return load_settings(args.config, _overrides(args))


def _need_state(settings: Settings) -> StateStore:
    path = settings.state_db_path
    if path is None:
        raise ConfigError("state_dir is not configured.")
    return StateStore(path)


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


# -- commands ------------------------------------------------------------------------------


def cmd_serve(settings: Settings) -> int:
    from .server import run_http, run_stdio

    configure_logging(settings.log_level)
    lock = instance_lock(settings.state_dir) if settings.state_dir else contextlib.nullcontext()
    with lock:
        app = App(settings)
        try:
            asyncio.run(run_stdio(app) if settings.transport == "stdio" else run_http(app))
        except KeyboardInterrupt:  # pragma: no cover
            return EXIT_OK
    return EXIT_OK


async def _with_store(settings: Settings, fn: Any) -> int:
    store = _need_state(settings)
    await store.open()
    try:
        return int(await fn(store))
    finally:
        await store.close()


def cmd_plans(settings: Settings) -> int:
    async def run(store: StateStore) -> int:
        plans = await store.list_plans(("prepared", "approved"))
        if not plans:
            print("No pending plans.")
        for plan in plans:
            left = max(0, int(plan.expires_at - time.time()))
            print(
                f"{plan.id}  {plan.action:<14} {plan.state:<9} expires in {left:>3}s  "
                f"executable={plan.executable} blockers={','.join(plan.blockers) or '-'}"
            )
        return EXIT_OK

    return asyncio.run(_with_store(settings, run))


def cmd_show(settings: Settings, plan_id: str) -> int:
    async def run(store: StateStore) -> int:
        plan = await store.get_plan(plan_id)
        if plan is None:
            print("No such plan.", file=sys.stderr)
            return EXIT_FAIL
        print(render_plan(plan))
        return EXIT_OK

    return asyncio.run(_with_store(settings, run))


def cmd_approve(settings: Settings, plan_id: str) -> int:
    async def run(store: StateStore) -> int:
        try:
            approver = await approve_plan(
                store,
                plan_id,
                current_fingerprint=dvr_fingerprint(settings.dvr_url),
                interactive=_interactive(),
                input_fn=input,
            )
        except ChannelsError as exc:
            print(f"Not approved: {exc.message}", file=sys.stderr)
            return EXIT_FAIL
        print(f"Approved by {approver}. The plan can now be executed once, before it expires.")
        return EXIT_OK

    return asyncio.run(_with_store(settings, run))


def cmd_reject(settings: Settings, plan_id: str) -> int:
    async def run(store: StateStore) -> int:
        ok = await reject_plan(store, plan_id)
        print("Rejected." if ok else "Plan not found or not pending.")
        return EXIT_OK if ok else EXIT_FAIL

    return asyncio.run(_with_store(settings, run))


def cmd_operations(settings: Settings) -> int:
    async def run(store: StateStore) -> int:
        for op in await store.list_operations(50):
            when = datetime.fromtimestamp(op.created_at, tz=UTC).isoformat(timespec="seconds")
            print(f"{op.id}  {op.action:<14} {op.state:<10} {when}")
        return EXIT_OK

    return asyncio.run(_with_store(settings, run))


def cmd_resolve(settings: Settings, operation_id: str, outcome: str) -> int:
    async def run(store: StateStore) -> int:
        ok = await resolve_operation(store, operation_id, outcome, operator_identity())
        print("Recorded." if ok else "Operation not found or not in the unknown state.")
        return EXIT_OK if ok else EXIT_FAIL

    return asyncio.run(_with_store(settings, run))


def cmd_verify(settings: Settings, series_id: str, exercise_create: bool) -> int:
    if settings.private_api_profile is None:
        raise ConfigError("verify requires private_api_profile.")
    if exercise_create and not _interactive():
        print("--exercise-create needs an interactive terminal.", file=sys.stderr)
        return EXIT_FAIL
    effective = settings.model_copy(update={"enable_writes": True}) if exercise_create else settings

    async def run(store: StateStore) -> int:
        client = DvrClient(effective, preview_enabled=lambda: True)
        await client.start()
        try:
            build = await PrivateApi(client).build_string() or settings.dvr_profile_build
            report = await run_verification(
                settings=settings,
                client=client,
                store=store,
                fingerprint=dvr_fingerprint(settings.dvr_url),
                series_id=series_id,
                exercise_create=exercise_create,
                operator=operator_identity(),
                build=build,
                confirm=input if exercise_create else None,
            )
        finally:
            await client.close()
        print("\n".join(report.lines))
        return EXIT_OK if report.ok else EXIT_FAIL

    return asyncio.run(_with_store(settings, run))


def cmd_healthcheck(port_override: int | None) -> int:
    port = port_override or 8101
    req = urllib.request.Request(f"http://127.0.0.1:{port}/healthz", headers={"Host": "127.0.0.1"})
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:  # noqa: S310
            body = json.loads(resp.read(1024))
            return EXIT_OK if resp.status == 200 and body.get("status") == "ok" else EXIT_FAIL
    except (urllib.error.URLError, OSError, ValueError):
        return EXIT_FAIL


def cmd_check_config(settings: Settings) -> int:
    target = parse_dvr_url(settings.dvr_url)
    problems: list[str] = []

    async def probe() -> None:
        ips = await resolve_and_validate(target, parse_networks(settings.allowed_dvr_ips))
        print(f"DVR target     {target.origin} -> {', '.join(str(i) for i in ips)} (allowed)")

    try:
        asyncio.run(probe())
    except ConfigError as exc:
        problems.append(str(exc))
    print(f"Transport      {settings.transport}")
    print(f"Writes         {'ENABLED' if settings.enable_writes else 'disabled (read-only)'}")
    print(f"Destructive    {'ENABLED' if settings.enable_destructive else 'disabled'}")
    print(f"Private API    {settings.private_api_profile or 'not configured'}")
    print(f"State dir      {settings.state_dir or 'not configured (plans disabled)'}")
    if settings.enable_writes and not settings.allowed_actions:
        print("warning: enable_writes is true but allowed_actions is empty: nothing can execute")
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)
    return EXIT_FAIL if problems else EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "serve"
    try:
        if command == "fake-dvr":
            from .fake_dvr import run_fake_dvr

            run_fake_dvr(args.host, args.fake_port)
            return EXIT_OK
        if command == "healthcheck":
            return cmd_healthcheck(args.healthcheck_port or args.port)
        settings = _settings(args)
        if command == "serve":
            return cmd_serve(settings)
        if command == "plans":
            return cmd_plans(settings)
        if command == "show":
            return cmd_show(settings, args.plan_id)
        if command == "approve":
            return cmd_approve(settings, args.plan_id)
        if command == "reject":
            return cmd_reject(settings, args.plan_id)
        if command == "operations":
            return cmd_operations(settings)
        if command == "resolve":
            return cmd_resolve(settings, args.operation_id, args.outcome)
        if command == "verify":
            return cmd_verify(settings, args.series_id, args.exercise_create)
        if command == "check-config":
            return cmd_check_config(settings)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    parser.error(f"unknown command {command!r}")
    return EXIT_FAIL  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
