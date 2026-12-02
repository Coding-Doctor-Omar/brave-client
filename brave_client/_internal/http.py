"""HTTP transport built on a ShardX browser session.

Responsibilities, and only these:

- manage the :class:`~brave_client._internal.browser.BrowserSession` lifecycle
  (launch, replace, close) and the proxy bound to it
- run every request as ``fetch()`` inside the page, so the traffic carries the
  browser's own fingerprint
- translate every low-level failure into the :mod:`brave_client.exceptions`
  hierarchy (fetch/launch errors -> ``TransportError``, non-2xx ->
  ``HTTPStatusError``, bad JSON -> ``ResponseParseError``)
- enforce the per-client concurrency limit (one semaphore per attempt/stream)
- start a fresh session, on the next proxy, when a request gets a 4xx
  response or the transport fails (see :mod:`brave_client._internal.rotation`)

Semantic failures (``HTTPStatusError`` other than 4xx, ``ResponseParseError``
and friends) are never treated as proxy failures, so non-idempotent requests
are never replayed through a different proxy because of a server-side or
parsing problem.
"""

# patchright is only partially typed.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import asyncio
import contextlib
import json as json_module
import logging
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any, Literal, cast
from urllib.parse import urlencode, urlsplit

from ..config import ClientConfig
from ..exceptions import HTTPStatusError, ResponseParseError, TransportError
from .bridge import (
    FetchBridge,
    MultipartFiles,
    StreamBatch,
    build_request,
    split_headers,
)
from .browser import BrowserSession
from .constants import PATH_PRIME
from .proxy import ProxyPool
from .rotation import SessionLostError, rotate_on_failure, rotate_stream_on_failure

Method = Literal["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD", "PATCH"]

logger = logging.getLogger("brave_client.transport")


def _proxy_label(proxy: str | None) -> str:
    """Human-readable proxy label that never includes credentials."""
    if proxy is None:
        return "direct connection"
    parsed = urlsplit(proxy)
    host = parsed.hostname or "<invalid>"
    port = parsed.port or "<default>"
    return f"{parsed.scheme}://{host}:{port}"


@dataclass(frozen=True, slots=True)
class FetchResponse:
    """Response of a non-streaming request."""

    status_code: int
    text: str

    @property
    def content(self) -> bytes:
        return self.text.encode("utf-8")


class Transport:
    """Browser-backed HTTP client with session rotation, retry-safe error
    mapping and concurrency limiting."""

    def __init__(self, config: ClientConfig) -> None:
        self._config = config
        self._browser: BrowserSession | None = None
        self._bridge: FetchBridge | None = None
        self._proxy: str | None = None
        self._generation = 0
        self._lifecycle_lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(config.max_concurrent)
        self._proxy_pool = ProxyPool(config.proxies)

    # -- lifecycle ---------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._browser is not None

    @property
    def generation(self) -> int:
        """Counts the sessions started so far; changes on every rotation."""
        return self._generation

    @property
    def current_proxy(self) -> str | None:
        return self._proxy

    @property
    def max_rotations(self) -> int:
        return self._config.max_retries

    async def open(self) -> None:
        """Start the browser session if it does not exist yet."""
        async with self._lifecycle_lock:
            await self._open_locked()

    async def close(self) -> None:
        """Close the browser session and delete its profile. Idempotent."""
        async with self._lifecycle_lock:
            await self._close_locked()

    async def ensure_open(self) -> None:
        if self._browser is None:
            await self.open()
        if self._browser is None:
            raise TransportError("Browser session could not be opened")

    async def rotate(
        self, seen_generation: int, *, reason: str, quarantine: str | None = None
    ) -> None:
        """Replace the session, unless another task already did.

        *seen_generation* is the generation the caller's failed attempt ran
        on; when it no longer matches, the session was already replaced and
        nothing is done.
        """
        async with self._lifecycle_lock:
            if quarantine is not None:
                await self._proxy_pool.disable(quarantine)
                logger.warning("Disabled failed proxy %s", _proxy_label(quarantine))
            if self._generation != seen_generation:
                return
            logger.debug("Rotating browser session (%s)", reason)
            await self._close_locked()
            await self._open_locked()

    async def _open_locked(self) -> None:
        if self._browser is not None:
            return
        for proxy in await self._proxy_pool.candidates():
            logger.debug("Starting browser session through %s", _proxy_label(proxy))
            browser = BrowserSession(
                proxy=proxy,
                headless=self._config.headless,
                timeout=self._config.timeout,
            )
            try:
                await browser.__aenter__()
                await browser.prime(self._config.build_referer(PATH_PRIME))
                bridge = await FetchBridge.create(browser.page)
            except Exception as exc:
                await browser.__aexit__(None, None, None)
                if proxy is None:
                    raise TransportError(f"Failed to start browser session: {exc}") from exc
                await self._proxy_pool.disable(proxy)
                logger.warning(
                    "Disabled failed proxy %s: %s",
                    _proxy_label(proxy),
                    exc,
                )
                continue
            except BaseException:
                await browser.__aexit__(None, None, None)
                raise
            self._browser, self._bridge, self._proxy = browser, bridge, proxy
            self._generation += 1
            return
        raise RuntimeError("proxy candidates exhausted")  # pragma: no cover

    async def _close_locked(self) -> None:
        browser, bridge = self._browser, self._bridge
        self._browser = self._bridge = None
        self._proxy = None
        if bridge is not None:
            with contextlib.suppress(Exception):
                await bridge.dispose()
        if browser is not None:
            await browser.__aexit__(None, None, None)

    # -- header helpers (public: used by the client facade) ----------------

    def _base_headers(self) -> dict[str, str]:
        return {**self._config.extra_headers}

    def build_headers(
        self,
        *,
        referer_suffix: str = "",
        accept: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "referer": self._config.build_referer(referer_suffix),
        }
        if accept is not None:
            headers["accept"] = accept
        if extra:
            headers.update(extra)
        return headers

    def build_cors_headers(
        self,
        *,
        referer_suffix: str = "",
        accept: str | None = None,
    ) -> dict[str, str]:
        return self.build_headers(referer_suffix=referer_suffix, accept=accept)

    # -- requests ----------------------------------------------------------

    @rotate_on_failure
    async def request(
        self,
        method: Method,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> FetchResponse:
        op = f"{method} {url}"
        payload = build_request(
            **self._prepare(
                method,
                url,
                params,
                headers,
                body=None if json is None else json_module.dumps(json),
                content_type="application/json" if json is not None else None,
            ),
            timeout=self._config.timeout,
        )
        async with self._semaphore:
            result = await self._fetch(payload, op)
        self._raise_for_status(result.status, result.text, op=op)
        return FetchResponse(status_code=result.status, text=result.text)

    async def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        method: Method = "POST" if json is not None else "GET"
        response = await self.request(method, url, params=params, headers=headers, json=json)
        try:
            raw_data = json_module.loads(response.content)
        except json_module.JSONDecodeError as exc:
            raise ResponseParseError(f"Response from {url} is not valid JSON: {exc}") from exc
        if not isinstance(raw_data, dict):
            raise ResponseParseError(
                f"Response from {url} is not a JSON object: {type(raw_data).__name__}"
            )
        return cast(dict[str, Any], raw_data)

    @rotate_stream_on_failure
    async def stream(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> AsyncGenerator[str, None]:
        payload = build_request(
            **self._prepare("GET", url, params, headers),
            timeout=self._config.stream_timeout,
        )
        async with self._semaphore:
            async for line in self._stream_lines(payload, f"GET {url}"):
                yield line

    @rotate_stream_on_failure
    async def stream_multipart(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        files: MultipartFiles | None = None,
        data: dict[str, str] | None = None,
    ) -> AsyncGenerator[str, None]:
        payload = build_request(
            **self._prepare("POST", url, params, headers, files=files or {}, data=data or {}),
            timeout=self._config.stream_timeout,
        )
        async with self._semaphore:
            async for line in self._stream_lines(payload, f"POST {url}"):
                yield line

    # -- internals ---------------------------------------------------------

    def _prepare(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None,
        headers: dict[str, str] | None,
        *,
        body: str | None = None,
        content_type: str | None = None,
        files: MultipartFiles | None = None,
        data: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Merge config and per-request headers into fetch() keyword arguments."""
        merged = {**self._base_headers(), **(headers or {})}
        if content_type is not None:
            merged.setdefault("content-type", content_type)
        fetch_headers, referrer = split_headers(merged, origin=self._config.base_url)
        return {
            "url": _with_params(url, params),
            "method": method,
            "headers": fetch_headers,
            "referrer": referrer,
            "body": body,
            "files": files,
            "data": data,
        }

    def _active_bridge(self) -> FetchBridge:
        bridge = self._bridge
        if bridge is None:
            raise SessionLostError("Browser session is closed")
        return bridge

    async def _fetch(self, payload: dict[str, Any], op: str) -> _Fetched:
        try:
            result = await self._active_bridge().fetch(payload)
        except TransportError:
            raise
        except Exception as exc:
            raise SessionLostError(f"{op} failed: browser session lost: {exc}") from exc
        if not result.ok:
            reason = "timed out" if result.timeout else result.error
            raise TransportError(f"{op} failed: {reason}")
        return _Fetched(status=result.status, text=result.text)

    async def _stream_lines(self, payload: dict[str, Any], op: str) -> AsyncGenerator[str, None]:
        bridge = self._active_bridge()
        try:
            stream_id = await bridge.open_stream(payload)
        except Exception as exc:
            raise SessionLostError(f"{op} failed: browser session lost: {exc}") from exc
        try:
            while True:
                try:
                    batch = await bridge.read_stream(stream_id)
                except Exception as exc:
                    raise SessionLostError(f"{op} failed: browser session lost: {exc}") from exc
                self._check_batch(batch, op)
                for line in batch.lines:
                    yield line
                if batch.error:
                    reason = "timed out" if batch.timeout else batch.error
                    raise TransportError(f"{op} failed: {reason}")
                if batch.done:
                    return
        finally:
            with contextlib.suppress(Exception):
                await bridge.cancel_stream(stream_id)

    def _check_batch(self, batch: StreamBatch, op: str) -> None:
        if batch.status is not None:
            self._raise_for_status(batch.status, batch.text or "", op=op)

    @staticmethod
    def _raise_for_status(status_code: int, text: str, *, op: str) -> None:
        if status_code < 400:
            return
        raise HTTPStatusError(
            f"{op} failed: HTTP {status_code}",
            status_code=status_code,
            response_text=text,
        )


@dataclass(frozen=True, slots=True)
class _Fetched:
    status: int
    text: str


def _with_params(url: str, params: dict[str, Any] | None) -> str:
    """Append *params* to *url*'s query string (no-op without params)."""
    if not params:
        return url
    query = urlencode({key: str(value) for key, value in params.items()}, doseq=False)
    separator = "&" if urlsplit(url).query else "?"
    return f"{url}{separator}{query}"


__all__ = ["FetchResponse", "Transport"]
