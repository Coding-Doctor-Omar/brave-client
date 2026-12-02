"""In-page ``fetch()`` bridge.

Every HTTP request is made by ``fetch()`` running inside the browser page, so
the TLS handshake, HTTP/2 settings and default headers are the browser's own.
This module only does two things:

- carry a request description into the page and bring the result back
- turn a streaming response into batches of lines the transport can iterate

It knows nothing about proxies, sessions or error mapping; those live in
:mod:`brave_client._internal.http`.

The JavaScript object is created once per page and kept as a ``JSHandle``,
so streaming state survives between calls regardless of which execution
context the browser driver evaluates in.
"""

# The page object comes from patchright, which ships no usable type stubs for
# the parts used here.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

from __future__ import annotations

import base64
import itertools
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, cast
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from patchright.async_api import JSHandle, Page

MultipartFiles = dict[str, tuple[str, bytes, str]]

# Headers the browser owns. ``fetch()`` either drops them silently or, for
# ``Referer``, takes the value through the ``referrer`` option instead.
_BROWSER_MANAGED_PREFIXES: Final[tuple[str, ...]] = ("sec-",)
_BROWSER_MANAGED_NAMES: Final[frozenset[str]] = frozenset(
    {
        "accept-encoding",
        "connection",
        "content-length",
        "cookie",
        "host",
        "origin",
        "priority",
        "referer",
        "user-agent",
    }
)

_FACTORY_JS: Final[str] = r"""
() => {
  const buildInit = (req, signal) => {
    const init = { method: req.method, headers: req.headers, signal };
    if (req.referrer) init.referrer = req.referrer;
    if (req.form) {
      const fd = new FormData();
      for (const f of req.form.files) {
        const bytes = Uint8Array.from(atob(f.b64), (c) => c.charCodeAt(0));
        fd.append(f.name, new Blob([bytes], { type: f.type }), f.filename);
      }
      for (const [k, v] of req.form.fields) fd.append(k, v);
      init.body = fd;
    } else if (req.body !== null && req.body !== undefined) {
      init.body = req.body;
    }
    return init;
  };
  const failure = (e) => ({
    ok: false,
    timeout: !!(e && e.name === "AbortError"),
    error: String((e && e.message) || e),
  });

  return {
    streams: new Map(),

    async fetchOnce(req) {
      const ctl = new AbortController();
      const timer = req.timeoutMs > 0 ? setTimeout(() => ctl.abort(), req.timeoutMs) : null;
      try {
        const res = await fetch(req.url, buildInit(req, ctl.signal));
        const text = await res.text();
        return { ok: true, status: res.status, text };
      } catch (e) {
        return failure(e);
      } finally {
        if (timer !== null) clearTimeout(timer);
      }
    },

    start(id, req) {
      const ctl = new AbortController();
      const st = {
        ctl, queue: [], done: false, status: null, text: null,
        error: null, timeout: false, wake: null, timer: null,
      };
      this.streams.set(id, st);
      const wake = () => {
        if (st.wake) { const w = st.wake; st.wake = null; w(); }
      };
      if (req.timeoutMs > 0) st.timer = setTimeout(() => ctl.abort(), req.timeoutMs);
      (async () => {
        try {
          const res = await fetch(req.url, buildInit(req, ctl.signal));
          st.status = res.status;
          if (res.status >= 400) {
            st.text = await res.text();
            return;
          }
          const reader = res.body.getReader();
          const decoder = new TextDecoder();
          let buf = "";
          for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            buf += decoder.decode(value, { stream: true });
            const parts = buf.split("\n");
            buf = parts.pop();
            for (const p of parts) st.queue.push(p.endsWith("\r") ? p.slice(0, -1) : p);
            wake();
          }
          buf += decoder.decode();
          if (buf) st.queue.push(buf);
        } catch (e) {
          const f = failure(e);
          st.error = f.error;
          st.timeout = f.timeout;
        } finally {
          st.done = true;
          if (st.timer !== null) clearTimeout(st.timer);
          wake();
        }
      })();
    },

    async next(id) {
      const st = this.streams.get(id);
      if (!st) {
        const error = "unknown stream";
        return { status: null, lines: [], done: true, error, timeout: false, text: null };
      }
      if (st.queue.length === 0 && !st.done) await new Promise((r) => { st.wake = r; });
      const lines = st.queue.splice(0);
      const done = st.done && st.queue.length === 0;
      if (done) this.streams.delete(id);
      return {
        status: st.status, lines, done, error: st.error, timeout: st.timeout, text: st.text,
      };
    },

    cancel(id) {
      const st = this.streams.get(id);
      if (!st) return;
      st.ctl.abort();
      if (st.timer !== null) clearTimeout(st.timer);
      this.streams.delete(id);
    },
  };
}
"""

_FETCH_ONCE_JS: Final[str] = "(bridge, req) => bridge.fetchOnce(req)"
_START_JS: Final[str] = "(bridge, a) => bridge.start(a.id, a.req)"
_NEXT_JS: Final[str] = "(bridge, id) => bridge.next(id)"
_CANCEL_JS: Final[str] = "(bridge, id) => bridge.cancel(id)"


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Outcome of one non-streaming ``fetch()``.

    ``ok`` is False when the request itself failed (network error, abort);
    HTTP error statuses are ``ok=True`` with a 4xx/5xx ``status``.
    """

    ok: bool
    status: int = 0
    text: str = ""
    error: str = ""
    timeout: bool = False


@dataclass(frozen=True, slots=True)
class StreamBatch:
    """Lines (and terminal state) delivered by one :meth:`FetchBridge.read_stream`."""

    status: int | None
    lines: list[str]
    done: bool
    error: str | None
    timeout: bool
    text: str | None


def split_headers(
    headers: dict[str, str] | None, *, origin: str
) -> tuple[dict[str, str], str | None]:
    """Split *headers* into ``(fetch headers, referrer)``.

    Browser-managed headers are removed. ``Referer`` is returned separately
    because ``fetch()`` only accepts it as the ``referrer`` option, and only
    for a same-origin URL.
    """
    kept: dict[str, str] = {}
    referrer: str | None = None
    for name, value in (headers or {}).items():
        lowered = name.lower()
        if lowered == "referer":
            if _same_origin(value, origin):
                referrer = value
            continue
        if lowered in _BROWSER_MANAGED_NAMES or lowered.startswith(_BROWSER_MANAGED_PREFIXES):
            continue
        kept[lowered] = value
    return kept, referrer


def _same_origin(url: str, origin: str) -> bool:
    candidate, reference = urlsplit(url), urlsplit(origin)
    return (candidate.scheme, candidate.netloc) == (reference.scheme, reference.netloc)


def build_request(
    *,
    url: str,
    method: str,
    headers: dict[str, str],
    referrer: str | None,
    body: str | None = None,
    files: MultipartFiles | None = None,
    data: dict[str, str] | None = None,
    timeout: float | None,
) -> dict[str, Any]:
    """Build the JSON-serializable request description sent to the page."""
    request: dict[str, Any] = {
        "url": url,
        "method": method,
        "headers": headers,
        "referrer": referrer,
        "body": body,
        "form": None,
        "timeoutMs": int(timeout * 1000) if timeout else 0,
    }
    if files is not None or data is not None:
        request["form"] = {
            "files": [
                {
                    "name": field,
                    "filename": filename,
                    "type": mime_type,
                    "b64": base64.b64encode(content).decode("ascii"),
                }
                for field, (filename, content, mime_type) in (files or {}).items()
            ],
            "fields": [[key, value] for key, value in (data or {}).items()],
        }
        request["body"] = None
    return request


class FetchBridge:
    """Drives ``fetch()`` inside one page."""

    def __init__(self, handle: JSHandle) -> None:
        self._handle = handle
        self._ids = itertools.count(1)

    @classmethod
    async def create(cls, page: Page) -> FetchBridge:
        handle = await page.evaluate_handle(_FACTORY_JS)
        return cls(handle)

    async def fetch(self, request: dict[str, Any]) -> FetchResult:
        raw = cast(dict[str, Any], await self._handle.evaluate(_FETCH_ONCE_JS, request))
        return FetchResult(
            ok=bool(raw.get("ok")),
            status=int(raw.get("status", 0)),
            text=str(raw.get("text", "")),
            error=str(raw.get("error", "")),
            timeout=bool(raw.get("timeout")),
        )

    async def open_stream(self, request: dict[str, Any]) -> str:
        stream_id = f"s{next(self._ids)}"
        await self._handle.evaluate(_START_JS, {"id": stream_id, "req": request})
        return stream_id

    async def read_stream(self, stream_id: str) -> StreamBatch:
        raw = cast(dict[str, Any], await self._handle.evaluate(_NEXT_JS, stream_id))
        status = raw.get("status")
        return StreamBatch(
            status=int(status) if status is not None else None,
            lines=[str(line) for line in raw.get("lines", [])],
            done=bool(raw.get("done")),
            error=cast("str | None", raw.get("error")),
            timeout=bool(raw.get("timeout")),
            text=cast("str | None", raw.get("text")),
        )

    async def cancel_stream(self, stream_id: str) -> None:
        await self._handle.evaluate(_CANCEL_JS, stream_id)

    async def dispose(self) -> None:
        await self._handle.dispose()


__all__ = [
    "FetchBridge",
    "FetchResult",
    "MultipartFiles",
    "StreamBatch",
    "build_request",
    "split_headers",
]
