"""Tests for the browser-backed Transport: lifecycle, rotation and header handling."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from brave_client import ClientConfig, HTTPStatusError, TransportError
from brave_client._internal import http as http_module
from brave_client._internal.bridge import FetchResult, StreamBatch
from brave_client._internal.http import Transport

BASE = "https://search.brave.com"

Script = Callable[[dict[str, Any]], Any]


def script(fn: Script) -> Script:
    """Give a lambda the Script signature so its parameters are typed."""
    return fn


class FakeBrowser:
    """Stand-in for BrowserSession; records its lifecycle."""

    instances: list[FakeBrowser] = []
    fail_launch_for: set[str | None] = set()

    def __init__(self, *, proxy: str | None, headless: bool, timeout: float) -> None:
        self.proxy = proxy
        self.headless = headless
        self.timeout = timeout
        self.entered = False
        self.exited = 0
        self.primed: str | None = None
        self.page = object()
        FakeBrowser.instances.append(self)

    async def __aenter__(self) -> FakeBrowser:
        if self.proxy in FakeBrowser.fail_launch_for:
            raise RuntimeError(f"launch failed for {self.proxy}")
        self.entered = True
        return self

    async def __aexit__(self, *_: object) -> None:
        self.exited += 1

    async def prime(self, url: str) -> None:
        self.primed = url


class FakeBridge:
    """Serves scripted results; the script is shared across sessions."""

    requests: list[dict[str, Any]] = []

    def __init__(self, scripted: Script) -> None:
        self._script = scripted
        self.disposed = False
        self.cancelled: list[str] = []
        self._streams: dict[str, list[StreamBatch]] = {}
        self._n = 0

    async def fetch(self, request: dict[str, Any]) -> FetchResult:
        await asyncio.sleep(0)  # let concurrent requests interleave, as real I/O would
        FakeBridge.requests.append(request)
        outcome = self._script(request)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, FetchResult):
            return outcome
        return FetchResult(ok=True, status=int(outcome), text="{}")

    async def open_stream(self, request: dict[str, Any]) -> str:
        FakeBridge.requests.append(request)
        outcome = self._script(request)
        self._n += 1
        stream_id = f"s{self._n}"
        self._streams[stream_id] = list(outcome)
        return stream_id

    async def read_stream(self, stream_id: str) -> StreamBatch:
        return self._streams[stream_id].pop(0)

    async def cancel_stream(self, stream_id: str) -> None:
        self.cancelled.append(stream_id)

    async def dispose(self) -> None:
        self.disposed = True


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    FakeBrowser.instances = []
    FakeBrowser.fail_launch_for = set()
    FakeBridge.requests = []
    state: dict[str, Any] = {"script": script(lambda _request: 200), "bridges": []}

    async def create(_page: object) -> FakeBridge:
        bridge = FakeBridge(lambda request: state["script"](request))
        state["bridges"].append(bridge)
        return bridge

    monkeypatch.setattr(http_module, "BrowserSession", FakeBrowser)
    monkeypatch.setattr(http_module.FetchBridge, "create", staticmethod(create))
    return state


def _sequence(*outcomes: Any) -> Script:
    items = list(outcomes)

    def script(_request: dict[str, Any]) -> Any:
        return items.pop(0) if len(items) > 1 else items[0]

    return script


def _config(**kwargs: Any) -> ClientConfig:
    kwargs.setdefault("max_retries", 3)
    return ClientConfig(**kwargs)


class TestLifecycle:
    async def test_open_launches_primes_and_close_exits(self, harness: dict[str, Any]) -> None:
        transport = Transport(_config(headless=False))
        assert not transport.is_open
        await transport.open()
        browser = FakeBrowser.instances[0]
        assert transport.is_open and browser.entered
        assert browser.primed == f"{BASE}/ask"
        assert browser.headless is False and browser.proxy is None
        await transport.close()
        await transport.close()  # idempotent
        assert browser.exited == 1
        assert harness["bridges"][0].disposed
        assert not transport.is_open

    async def test_request_opens_lazily_and_defaults_to_headless(
        self, harness: dict[str, Any]
    ) -> None:
        transport = Transport(_config())
        response = await transport.request("GET", f"{BASE}/ask")
        assert response.status_code == 200
        assert FakeBrowser.instances[0].headless is True
        assert len(FakeBrowser.instances) == 1
        await transport.close()

    async def test_reopen_after_close_uses_a_new_session(self, harness: dict[str, Any]) -> None:
        transport = Transport(_config())
        await transport.open()
        await transport.close()
        await transport.open()
        assert len(FakeBrowser.instances) == 2
        assert transport.generation == 2
        await transport.close()


class TestRotation:
    async def test_4xx_starts_a_new_session_and_retries(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(403, 200)
        transport = Transport(_config())
        response = await transport.request("GET", f"{BASE}/ask/__data.json")
        assert response.status_code == 200
        first, second = FakeBrowser.instances
        assert first.exited == 1 and second.exited == 0
        assert transport.generation == 2
        await transport.close()

    async def test_every_4xx_rotates(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(404, 429, 400, 200)
        transport = Transport(_config(max_retries=3))
        assert (await transport.request("GET", f"{BASE}/x")).status_code == 200
        assert len(FakeBrowser.instances) == 4
        await transport.close()

    async def test_gives_up_after_max_retries_and_raises_status_error(
        self, harness: dict[str, Any]
    ) -> None:
        harness["script"] = _sequence(403)
        transport = Transport(_config(max_retries=2))
        with pytest.raises(HTTPStatusError) as info:
            await transport.request("GET", f"{BASE}/x")
        assert info.value.status_code == 403
        assert len(FakeBrowser.instances) == 3  # first session + two rotations
        await transport.close()

    async def test_5xx_does_not_rotate(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(503)
        transport = Transport(_config())
        with pytest.raises(HTTPStatusError) as info:
            await transport.request("GET", f"{BASE}/x")
        assert info.value.status_code == 503
        assert len(FakeBrowser.instances) == 1
        await transport.close()

    async def test_direct_transport_failure_is_not_rotated(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(FetchResult(ok=False, error="net::ERR_FAILED"))
        transport = Transport(_config())
        with pytest.raises(TransportError, match="net::ERR_FAILED"):
            await transport.request("GET", f"{BASE}/x")
        assert len(FakeBrowser.instances) == 1
        await transport.close()

    async def test_timeout_is_reported_as_transport_error(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(FetchResult(ok=False, timeout=True, error="aborted"))
        transport = Transport(_config())
        with pytest.raises(TransportError, match="timed out"):
            await transport.request("GET", f"{BASE}/x")
        await transport.close()

    async def test_lost_session_is_replaced(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(RuntimeError("Target closed"), 200)
        transport = Transport(_config())
        assert (await transport.request("GET", f"{BASE}/x")).status_code == 200
        assert len(FakeBrowser.instances) == 2
        await transport.close()

    async def test_concurrent_failures_rotate_once(self, harness: dict[str, Any]) -> None:
        # Only the first session is rejected; both requests start on it.
        harness["script"] = script(lambda _request: 403 if len(harness["bridges"]) == 1 else 200)
        transport = Transport(_config())
        await transport.open()
        results = await asyncio.gather(
            transport.request("GET", f"{BASE}/a"), transport.request("GET", f"{BASE}/b")
        )
        assert [r.status_code for r in results] == [200, 200]
        assert len(FakeBrowser.instances) == 2  # one shared rotation, not two
        await transport.close()


class TestProxies:
    async def test_each_session_takes_the_next_proxy(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(403, 403, 200)
        transport = Transport(_config(proxies=["http://a:1", "http://b:2"]))
        await transport.request("GET", f"{BASE}/x")
        assert [b.proxy for b in FakeBrowser.instances] == [
            "http://a:1",
            "http://b:2",
            "http://a:1",
        ]
        await transport.close()

    async def test_proxy_stays_in_pool_after_4xx(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(403, 200)
        transport = Transport(_config(proxies=["http://a:1"]))
        await transport.request("GET", f"{BASE}/x")
        assert [b.proxy for b in FakeBrowser.instances] == ["http://a:1", "http://a:1"]
        await transport.close()

    async def test_transport_failure_quarantines_the_proxy(self, harness: dict[str, Any]) -> None:
        harness["script"] = _sequence(FetchResult(ok=False, error="proxy down"), 200)
        transport = Transport(_config(proxies=["http://a:1", "http://b:2"]))
        await transport.request("GET", f"{BASE}/x")
        assert [b.proxy for b in FakeBrowser.instances] == ["http://a:1", "http://b:2"]
        await transport.close()
        # "a" never comes back
        await transport.open()
        assert FakeBrowser.instances[-1].proxy == "http://b:2"
        await transport.close()

    async def test_failed_launch_disables_proxy_and_falls_back_to_direct(
        self, harness: dict[str, Any]
    ) -> None:
        FakeBrowser.fail_launch_for = {"http://a:1"}
        transport = Transport(_config(proxies=["http://a:1"]))
        await transport.open()
        assert [b.proxy for b in FakeBrowser.instances] == ["http://a:1", None]
        assert FakeBrowser.instances[0].exited == 1  # the failed launch was cleaned up
        assert transport.current_proxy is None
        await transport.close()

    async def test_failed_direct_launch_raises_transport_error(
        self, harness: dict[str, Any]
    ) -> None:
        FakeBrowser.fail_launch_for = {None}
        transport = Transport(_config())
        with pytest.raises(TransportError, match="Failed to start browser session"):
            await transport.open()
        assert FakeBrowser.instances[0].exited == 1
        assert not transport.is_open


class TestRequests:
    async def test_headers_params_and_json_body(self, harness: dict[str, Any]) -> None:
        transport = Transport(_config(extra_headers={"X-Team": "a"}))
        await transport.request(
            "POST",
            f"{BASE}/api/tap/v1/run_tool",
            params={"symmetric_key": "k", "q": "a b"},
            headers={
                "referer": f"{BASE}/ask?q=hi",
                "accept": "application/json",
                "origin": BASE,
                "sec-fetch-mode": "cors",
                "sec-fetch-site": "same-origin",
                "priority": "u=1, i",
                "user-agent": "forced",
                "accept-encoding": "gzip",
            },
            json={"a": 1},
        )
        sent = FakeBridge.requests[0]
        assert sent["url"] == f"{BASE}/api/tap/v1/run_tool?symmetric_key=k&q=a+b"
        assert sent["method"] == "POST"
        assert sent["body"] == '{"a": 1}'
        assert sent["referrer"] == f"{BASE}/ask?q=hi"
        assert sent["headers"] == {
            "x-team": "a",
            "accept": "application/json",
            "content-type": "application/json",
        }
        assert sent["timeoutMs"] == int(transport._config.timeout * 1000)  # pyright: ignore[reportPrivateUsage]
        await transport.close()

    async def test_no_default_headers_are_forced(self, harness: dict[str, Any]) -> None:
        transport = Transport(_config())
        await transport.request("GET", f"{BASE}/ask")
        assert FakeBridge.requests[0]["headers"] == {}
        assert FakeBridge.requests[0]["referrer"] is None
        await transport.close()

    async def test_get_json_parses_object(self, harness: dict[str, Any]) -> None:
        harness["script"] = script(lambda _r: FetchResult(ok=True, status=200, text='{"id": "x"}'))
        transport = Transport(_config())
        assert await transport.get_json(f"{BASE}/new") == {"id": "x"}
        await transport.close()

    async def test_get_json_rejects_non_json(self, harness: dict[str, Any]) -> None:
        from brave_client import ResponseParseError

        harness["script"] = script(lambda _r: FetchResult(ok=True, status=200, text="<html>"))
        transport = Transport(_config())
        with pytest.raises(ResponseParseError):
            await transport.get_json(f"{BASE}/new")
        await transport.close()


def _batch(
    *lines: str, done: bool = False, status: int | None = 200, error: str | None = None
) -> StreamBatch:
    return StreamBatch(
        status=status, lines=list(lines), done=done, error=error, timeout=False, text=None
    )


class TestStreaming:
    async def test_yields_lines_and_cancels_the_stream(self, harness: dict[str, Any]) -> None:
        harness["script"] = script(lambda _r: [_batch("a", "b"), _batch("c", done=True)])
        transport = Transport(_config())
        lines = [line async for line in transport.stream(f"{BASE}/api/tap/v1/stream")]
        assert lines == ["a", "b", "c"]
        assert harness["bridges"][0].cancelled == ["s1"]
        await transport.close()

    async def test_4xx_before_data_rotates(self, harness: dict[str, Any]) -> None:
        blocked = StreamBatch(
            status=403, lines=[], done=True, error=None, timeout=False, text="blocked"
        )
        outcomes = [[blocked], [_batch("ok", done=True)]]
        harness["script"] = script(lambda _r: outcomes.pop(0))
        transport = Transport(_config())
        lines = [line async for line in transport.stream(f"{BASE}/api/tap/v1/stream")]
        assert lines == ["ok"]
        assert len(FakeBrowser.instances) == 2
        await transport.close()

    async def test_failure_after_data_is_not_replayed(self, harness: dict[str, Any]) -> None:
        harness["script"] = script(
            lambda _r: [_batch("a"), _batch(error="reset", done=True, status=200)]
        )
        transport = Transport(_config(proxies=["http://a:1"]))
        seen: list[str] = []
        with pytest.raises(TransportError, match="reset"):
            async for line in transport.stream(f"{BASE}/api/tap/v1/stream"):
                seen.append(line)
        assert seen == ["a"]
        assert len(FakeBrowser.instances) == 1
        await transport.close()

    async def test_multipart_sends_files_as_form(self, harness: dict[str, Any]) -> None:
        harness["script"] = script(lambda _r: [_batch("x", done=True)])
        transport = Transport(_config())
        lines = [
            line
            async for line in transport.stream_multipart(
                f"{BASE}/api/tap/v1/stream_multimodal",
                headers={"origin": BASE, "accept": "application/json"},
                files={"image_file": ("a.jpg", b"\xff\xd8", "image/jpeg")},
                data={"k": "v"},
            )
        ]
        assert lines == ["x"]
        sent = FakeBridge.requests[0]
        assert sent["form"]["fields"] == [["k", "v"]]
        assert sent["form"]["files"][0]["filename"] == "a.jpg"
        assert sent["headers"] == {"accept": "application/json"}
        await transport.close()
