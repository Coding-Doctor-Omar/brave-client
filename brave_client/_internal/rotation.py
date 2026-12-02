"""Session rotation for the browser-backed transport.

A browser session is bound to one profile and one proxy, so "try again from
somewhere else" means "start a new session". Two decorators wrap the
transport's request methods and do that automatically:

- :func:`rotate_on_failure` for coroutines that return one response
- :func:`rotate_stream_on_failure` for async generators that stream lines

What triggers a rotation:

- a **4xx response**: the session (profile and proxy) was rejected, so it is
  replaced; the proxy stays in the pool because the proxy itself worked
- a **lost session** (browser crashed or closed): replaced, proxy untouched
- a **transport failure through a proxy**: that proxy is quarantined and the
  next candidate is used; direct connections are never rotated because a
  fresh session would reach the same network

Everything else (5xx, parse errors, a failure after a stream already
produced data) propagates unchanged, so non-idempotent work is never replayed
because of a server-side problem. The number of rotations per call is bounded
by ``ClientConfig.max_retries``.
"""

from __future__ import annotations

import contextlib
import functools
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any, Literal, ParamSpec, Protocol, TypeVar

from ..exceptions import BraveAPIError, HTTPStatusError, TransportError
from .constants import CLIENT_ERROR_MAX, CLIENT_ERROR_MIN

logger = logging.getLogger("brave_client.rotation")

P = ParamSpec("P")
T = TypeVar("T")
Reason = Literal["client_error", "session_lost", "proxy_failure"]


class SessionLostError(TransportError):
    """The browser or its page went away while a request was in flight."""


class SupportsRotation(Protocol):
    """What the decorators need from the transport they wrap."""

    @property
    def generation(self) -> int: ...

    @property
    def current_proxy(self) -> str | None: ...

    @property
    def max_rotations(self) -> int: ...

    async def ensure_open(self) -> None: ...

    async def rotate(
        self, seen_generation: int, *, reason: str, quarantine: str | None = None
    ) -> None: ...


def classify(exc: BraveAPIError, proxy: str | None) -> Reason | None:
    """Return why *exc* warrants a new session, or ``None`` to propagate it."""
    if isinstance(exc, HTTPStatusError):
        if CLIENT_ERROR_MIN <= exc.status_code <= CLIENT_ERROR_MAX:
            return "client_error"
        return None
    if isinstance(exc, SessionLostError):
        return "session_lost"
    if isinstance(exc, TransportError) and proxy is not None:
        return "proxy_failure"
    return None


async def _rotate(
    transport: SupportsRotation,
    exc: BraveAPIError,
    *,
    generation: int,
    proxy: str | None,
    rotations: int,
    operation: str,
) -> bool:
    """Rotate for *exc* if allowed. Returns False when *exc* must propagate."""
    reason = classify(exc, proxy)
    if reason is None or rotations >= transport.max_rotations:
        return False
    logger.warning(
        "%s failed (%s); starting a new browser session (%d/%d)",
        operation,
        reason,
        rotations + 1,
        transport.max_rotations,
    )
    await transport.rotate(
        generation,
        reason=reason,
        quarantine=proxy if reason == "proxy_failure" else None,
    )
    return True


def rotate_on_failure(
    func: Callable[P, Awaitable[T]],
) -> Callable[P, Awaitable[T]]:
    """Decorate a transport coroutine so it retries on a fresh session."""

    @functools.wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        transport: SupportsRotation = args[0]  # pyright: ignore[reportAssignmentType]
        rotations = 0
        while True:
            await transport.ensure_open()
            generation, proxy = transport.generation, transport.current_proxy
            try:
                return await func(*args, **kwargs)
            except BraveAPIError as exc:
                if not await _rotate(
                    transport,
                    exc,
                    generation=generation,
                    proxy=proxy,
                    rotations=rotations,
                    operation=func.__name__,
                ):
                    raise
                rotations += 1

    return wrapper


def rotate_stream_on_failure(
    func: Callable[P, AsyncGenerator[Any, None]],
) -> Callable[P, AsyncGenerator[Any, None]]:
    """Decorate a transport async generator so it restarts on a fresh session.

    Rotation only happens before the first item is yielded; once the consumer
    has received data a failure is raised as is.
    """

    @functools.wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> AsyncGenerator[Any, None]:
        transport: SupportsRotation = args[0]  # pyright: ignore[reportAssignmentType]
        rotations = 0
        while True:
            await transport.ensure_open()
            generation, proxy = transport.generation, transport.current_proxy
            yielded = False
            try:
                async with contextlib.aclosing(func(*args, **kwargs)) as source:
                    async for item in source:
                        yielded = True
                        yield item
                return
            except BraveAPIError as exc:
                if yielded or not await _rotate(
                    transport,
                    exc,
                    generation=generation,
                    proxy=proxy,
                    rotations=rotations,
                    operation=func.__name__,
                ):
                    raise
                rotations += 1

    return wrapper


__all__ = [
    "SessionLostError",
    "SupportsRotation",
    "classify",
    "rotate_on_failure",
    "rotate_stream_on_failure",
]
