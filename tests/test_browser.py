"""Tests for BrowserSession (against a fake ShardX), the fetch bridge helpers and the CLI."""

from __future__ import annotations

import base64
import sys
import types
from typing import Any

import pytest

from brave_client import cli
from brave_client._internal import browser as browser_module
from brave_client._internal.bridge import build_request, split_headers
from brave_client._internal.browser import BrowserSession, host_platform

ORIGIN = "https://search.brave.com"


class FakeProfile:
    def __init__(self, id: str, config: dict[str, Any] | None = None) -> None:
        self.id = id
        self.config = config or {}

    def with_override(self, **overrides: Any) -> FakeProfile:
        return FakeProfile(self.id, {**self.config, **overrides})


class FakePage:
    def __init__(self) -> None:
        self.routes: list[str] = []
        self.visited: list[str] = []
        self.unrouted = 0
        self._closed = False

    async def route(self, url: str, handler: Any) -> None:
        self.routes.append(url)

    async def goto(self, url: str, **_: Any) -> None:
        assert self.routes and not self.unrouted, "page must be routed while loading"
        self.visited.append(url)

    async def unroute_all(self) -> None:
        self.unrouted += 1

    def is_closed(self) -> bool:
        return self._closed


class FakeBrowserHandle:
    def __init__(self, page: FakePage) -> None:
        self.contexts = [types.SimpleNamespace(pages=[page])]


class FakeSessionCM:
    def __init__(self, sdk: FakeShardX, profile: FakeProfile, options: dict[str, Any]) -> None:
        self.sdk, self.profile, self.options = sdk, profile, options

    async def __aenter__(self) -> FakeBrowserHandle:
        print("[shardx] profile launching")  # the real SDK prints here
        self.sdk.events.append("enter")
        return FakeBrowserHandle(self.sdk.page)

    async def __aexit__(self, *_: object) -> None:
        self.sdk.events.append("exit")


class FakeShardX:
    instances: list[FakeShardX] = []

    def __init__(self) -> None:
        self.page = FakePage()
        self.events: list[str] = []
        self.created_platform: str | None = None
        self.session_cm: FakeSessionCM | None = None
        self.deleted: list[str] = []
        FakeShardX.instances.append(self)

    def create_profile(self, platform: str | None = None) -> FakeProfile:
        self.created_platform = platform
        self.events.append("create")
        return FakeProfile("profile-1")

    def session(self, profile: FakeProfile, **options: Any) -> FakeSessionCM:
        self.session_cm = FakeSessionCM(self, profile, options)
        return self.session_cm

    def delete_profile(self, id: str) -> None:
        self.events.append("delete")
        self.deleted.append(id)


@pytest.fixture
def fake_shardx(monkeypatch: pytest.MonkeyPatch) -> type[FakeShardX]:
    FakeShardX.instances = []
    module = types.ModuleType("shardx")
    module.ShardX = FakeShardX  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "shardx", module)
    return FakeShardX


class TestHostPlatform:
    @pytest.mark.parametrize(
        ("sys_platform", "expected"),
        [("win32", "Windows"), ("darwin", "macOS"), ("linux", "Linux"), ("freebsd13", "Linux")],
    )
    def test_maps_os_to_shardx_label(
        self, monkeypatch: pytest.MonkeyPatch, sys_platform: str, expected: str
    ) -> None:
        monkeypatch.setattr(browser_module.sys, "platform", sys_platform)
        assert host_platform() == expected


class TestBrowserSession:
    async def test_lifecycle_and_profile_cleanup(
        self, fake_shardx: type[FakeShardX], capsys: pytest.CaptureFixture[str]
    ) -> None:
        session = BrowserSession(proxy="socks5://h:1", headless=False, timeout=30)
        await session.__aenter__()
        sdk = fake_shardx.instances[0]
        assert sdk.created_platform == host_platform()
        assert sdk.session_cm is not None
        assert sdk.session_cm.options == {"headless": False, "proxy": "socks5://h:1"}
        assert sdk.session_cm.profile.config == {
            "timezone": "auto",
            "navigator": {"language": "auto"},
            "geolocation": {"mode": "auto"},
        }
        assert capsys.readouterr().out == ""  # ShardX launch output is swallowed
        assert session.page is sdk.page

        await session.__aexit__(None, None, None)
        await session.__aexit__(None, None, None)  # idempotent
        assert sdk.events == ["create", "enter", "exit", "delete"]
        assert sdk.deleted == ["profile-1"]

    async def test_no_proxy_option_without_a_proxy(self, fake_shardx: type[FakeShardX]) -> None:
        async with BrowserSession() as session:
            assert session.proxy is None
            cm = fake_shardx.instances[0].session_cm
            assert cm is not None and cm.options == {"headless": True}

    async def test_failed_launch_still_deletes_the_profile(
        self, fake_shardx: type[FakeShardX], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def boom(self: FakeSessionCM) -> FakeBrowserHandle:
            raise RuntimeError("engine failed")

        monkeypatch.setattr(FakeSessionCM, "__aenter__", boom)
        session = BrowserSession()
        with pytest.raises(RuntimeError, match="engine failed"):
            await session.__aenter__()
        assert fake_shardx.instances[0].deleted == ["profile-1"]

    async def test_prime_serves_a_stand_in_page_then_unroutes(
        self, fake_shardx: type[FakeShardX]
    ) -> None:
        async with BrowserSession() as session:
            await session.prime(f"{ORIGIN}/ask")
            page = fake_shardx.instances[0].page
            assert page.routes == [f"{ORIGIN}/ask"]
            assert page.visited == [f"{ORIGIN}/ask"]
            assert page.unrouted == 1

    async def test_page_requires_open_session(self) -> None:
        with pytest.raises(RuntimeError, match="not open"):
            _ = BrowserSession().page


class TestBridgeHelpers:
    def test_split_headers_drops_browser_managed_and_maps_referer(self) -> None:
        headers, referrer = split_headers(
            {
                "Referer": f"{ORIGIN}/ask?q=1",
                "Accept": "*/*",
                "X-Custom": "1",
                "Origin": ORIGIN,
                "Sec-Fetch-Mode": "cors",
                "sec-ch-ua": "x",
                "User-Agent": "x",
                "Priority": "u=1",
                "Accept-Encoding": "gzip",
            },
            origin=ORIGIN,
        )
        assert headers == {"accept": "*/*", "x-custom": "1"}
        assert referrer == f"{ORIGIN}/ask?q=1"

    def test_cross_origin_referer_is_dropped(self) -> None:
        _, referrer = split_headers({"referer": "https://elsewhere.test/"}, origin=ORIGIN)
        assert referrer is None

    def test_build_request_encodes_files_and_timeout(self) -> None:
        request = build_request(
            url=f"{ORIGIN}/x",
            method="POST",
            headers={},
            referrer=None,
            files={"image_file": ("a.jpg", b"\x00\xff", "image/jpeg")},
            data={"k": "v"},
            timeout=2.5,
        )
        assert request["timeoutMs"] == 2500
        assert request["body"] is None
        assert request["form"] == {
            "files": [
                {
                    "name": "image_file",
                    "filename": "a.jpg",
                    "type": "image/jpeg",
                    "b64": base64.b64encode(b"\x00\xff").decode(),
                }
            ],
            "fields": [["k", "v"]],
        }

    def test_no_timeout_means_unlimited(self) -> None:
        request = build_request(
            url=f"{ORIGIN}/x", method="GET", headers={}, referrer=None, timeout=None
        )
        assert request["timeoutMs"] == 0 and request["form"] is None


class TestCli:
    def test_install_runs_shardx_install_then_browser_check(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        order: list[str] = []
        monkeypatch.setattr(cli, "_install_engine", lambda: order.append("install") or 0)

        async def smoke(_config: object) -> tuple[int | None, str]:
            order.append("smoke")
            return 200, '{"headers": {}}'

        monkeypatch.setattr(cli, "_smoke_test", smoke)
        assert cli.main(["install"]) == 0
        assert order == ["install", "smoke"]
        out = capsys.readouterr().out
        assert "https://httpbin.org/headers" in out and "HTTP 200" in out

    def test_failed_install_skips_the_browser_check(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli, "_install_engine", lambda: 3)

        async def smoke(_config: object) -> tuple[int | None, str]:
            raise AssertionError("must not run")

        monkeypatch.setattr(cli, "_smoke_test", smoke)
        assert cli.main(["install"]) == 3

    def test_failed_browser_check_returns_1(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(cli, "_install_engine", lambda: 0)

        async def smoke(_config: object) -> tuple[int | None, str]:
            raise RuntimeError("no display")

        monkeypatch.setattr(cli, "_smoke_test", smoke)
        assert cli.main(["install"]) == 1
        assert "no display" in capsys.readouterr().err

    async def test_smoke_test_visits_httpbin_and_deletes_the_profile(
        self, fake_shardx: type[FakeShardX], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def goto(self: FakePage, url: str, **_: Any) -> Any:
            self.visited.append(url)
            return types.SimpleNamespace(status=200)

        async def inner_text(self: FakePage, selector: str) -> str:
            return " headers "

        monkeypatch.setattr(FakePage, "goto", goto)
        monkeypatch.setattr(FakePage, "inner_text", inner_text, raising=False)
        status, body = await cli._smoke_test(cli.ClientConfig())  # pyright: ignore[reportPrivateUsage]
        sdk = fake_shardx.instances[0]
        assert (status, body) == (200, "headers")
        assert sdk.page.visited == ["https://httpbin.org/headers"]
        assert sdk.events[-2:] == ["exit", "delete"]
        assert sdk.created_platform == host_platform()

    def test_install_engine_reports_exceptions(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = types.ModuleType("shardx.cli")

        def failing_main(_argv: list[str]) -> int:
            raise OSError("offline")

        fake.main = failing_main  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "shardx.cli", fake)
        assert cli._install_engine() == 1  # pyright: ignore[reportPrivateUsage]
        assert "offline" in capsys.readouterr().err
