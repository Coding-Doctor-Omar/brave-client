"""``brave-client`` command line.

    brave-client install

Prepares the machine for the browser-backed client: downloads the ShardX
browser engine (the same as ``shardx install``), then starts one throw-away
profile on this OS's platform, loads a simple page to prove the browser works,
and removes the profile again.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from ._internal.browser import BrowserSession, host_platform
from ._internal.constants import SMOKE_TEST_URL
from ._version import __version__
from .config import ClientConfig


def _install_engine() -> int:
    """Run ``shardx install`` (in-process, so no PATH lookup is needed)."""
    from shardx.cli import main as shardx_main  # pyright: ignore[reportMissingTypeStubs]

    try:
        return shardx_main(["install"])
    except Exception as exc:
        print(f"shardx install failed: {exc}", file=sys.stderr)
        return 1


async def _smoke_test(config: ClientConfig) -> tuple[int | None, str]:
    """Open the browser once, visit :data:`SMOKE_TEST_URL`, and clean up."""
    session = BrowserSession(headless=config.headless, timeout=config.timeout)
    await session.__aenter__()
    try:
        response = await session.page.goto(SMOKE_TEST_URL, timeout=config.timeout * 1000)
        body = await session.page.inner_text("body")
        return (response.status if response is not None else None), body.strip()
    finally:
        await session.__aexit__(None, None, None)


def _install(config: ClientConfig) -> int:
    code = _install_engine()
    if code:
        return code
    platform = host_platform()
    print(f"Starting a {platform} profile to check the browser...", file=sys.stderr)
    try:
        status, body = asyncio.run(_smoke_test(config))
    except Exception as exc:
        print(f"Browser check failed: {exc}", file=sys.stderr)
        return 1
    print(f"Browser check passed: {SMOKE_TEST_URL} returned HTTP {status}.")
    if body:
        print(body)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="brave-client",
        description="brave-client command line.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "install",
        help="download the browser engine (shardx install) and verify it with a one-off launch",
    )
    args = parser.parse_args(argv)

    if args.command == "install":
        return _install(ClientConfig())
    return 2  # pragma: no cover - argparse enforces a known command


if __name__ == "__main__":
    sys.exit(main())
