"""Browser session management built on the ShardX anti-detect browser.

:class:`BrowserSession` owns exactly one browser launch:

- creates a throw-away ShardX profile whose platform matches the host OS
- launches it (optionally through one proxy) and attaches patchright
- loads a blank stand-in for the target origin so that ``fetch()`` is
  same-origin without ever visiting the real site
- on exit, stops the browser and deletes the profile from disk

The ShardX session context manager is driven explicitly through
``__aenter__`` / ``__aexit__``, so its lifetime follows the owning
transport instead of a ``with`` block.
"""

# ShardX and patchright are only partially typed.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false, reportMissingTypeStubs=false

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import sys
from typing import TYPE_CHECKING, Any, Final

from .constants import PLATFORM_LINUX, PLATFORM_MACOS, PLATFORM_WINDOWS

if TYPE_CHECKING:
    from patchright.async_api import Browser, Page, Route
    from shardx import ShardX

logger = logging.getLogger("brave_client.browser")

_BLANK_PAGE: Final[str] = "<html><body></body></html>"


def host_platform() -> str:
    """Return the ShardX platform label for the OS this process runs on."""
    if sys.platform == "win32":
        return PLATFORM_WINDOWS
    if sys.platform == "darwin":
        return PLATFORM_MACOS
    return PLATFORM_LINUX


async def _fulfill_blank(route: Route) -> None:
    await route.fulfill(status=200, content_type="text/html", body=_BLANK_PAGE)


class BrowserSession:
    """One launched browser plus its profile.

    Use it as ``async with BrowserSession(...) as session`` or drive
    ``__aenter__`` / ``__aexit__`` by hand. ``__aexit__`` is idempotent and
    always deletes the profile.
    """

    def __init__(
        self,
        *,
        proxy: str | None = None,
        headless: bool = True,
        timeout: float = 120.0,
    ) -> None:
        self._proxy = proxy
        self._headless = headless
        self._timeout = timeout
        self._sdk: ShardX | None = None
        self._profile_id: str | None = None
        self._session: Any = None
        self._browser: Browser | None = None
        self._page: Page | None = None

    @property
    def proxy(self) -> str | None:
        return self._proxy

    @property
    def page(self) -> Page:
        if self._page is None:
            raise RuntimeError("browser session is not open")
        return self._page

    async def __aenter__(self) -> BrowserSession:
        if self._session is not None:
            return self
        from shardx import ShardX

        sdk = ShardX()
        try:
            profile = await asyncio.to_thread(self._create_profile, sdk)
            self._sdk, self._profile_id = sdk, profile.id
            launch_options: dict[str, Any] = {"headless": self._headless}
            if self._proxy is not None:
                launch_options["proxy"] = self._proxy
            session = sdk.session(profile, **launch_options)
            # ShardX prints launch progress to stdout; keep it out of the host
            # application (and out of the MCP stdio channel).
            with contextlib.redirect_stdout(io.StringIO()):
                self._browser = await session.__aenter__()
            self._session = session
            context = self._browser.contexts[0]
            self._page = context.pages[0] if context.pages else await context.new_page()
        except BaseException:
            await self._release()
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._release()

    @staticmethod
    def _create_profile(sdk: ShardX) -> Any:
        return sdk.create_profile(platform=host_platform()).with_override(
            timezone="auto",
            navigator={"language": "auto"},
            geolocation={"mode": "auto"},
        )

    async def prime(self, url: str) -> None:
        """Make *url*'s origin the page's origin without contacting the site.

        The URL is answered by a blank stand-in document, so ``fetch()`` calls
        that follow are same-origin and pass through the browser's own network
        stack.
        """
        page = self.page
        await page.route(url, _fulfill_blank)
        try:
            await page.goto(url, timeout=self._timeout * 1000)
        finally:
            await page.unroute_all()

    async def _release(self) -> None:
        session, self._session = self._session, None
        self._browser = self._page = None
        try:
            if session is not None:
                with contextlib.suppress(Exception):
                    await session.__aexit__(None, None, None)
        finally:
            sdk, profile_id = self._sdk, self._profile_id
            self._sdk = self._profile_id = None
            if sdk is not None and profile_id is not None:
                try:
                    await asyncio.to_thread(sdk.delete_profile, profile_id)
                except Exception:  # pragma: no cover - best-effort cleanup
                    logger.warning("Could not delete browser profile %s", profile_id)


__all__ = ["BrowserSession", "host_platform"]
