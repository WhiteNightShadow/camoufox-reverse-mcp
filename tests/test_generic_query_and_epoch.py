"""Structured query params, live capture state on launch/navigate, and session epochs.

No real browser is started: a fake ``camoufox.async_api`` module drives the real
launch code, and capture entries are appended directly to the manager deque.
"""

import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from camoufox_reverse_mcp.browser import BrowserManager
from camoufox_reverse_mcp.tools import navigation, network

LONG_VALUE = "v" * 250


def entry(rid, url="https://example.test/api?fp=1&fp=2&n=1", **kwargs):
    row = {"id": rid, "url": url, "method": "GET"}
    row.update(kwargs)
    return row


@pytest.fixture
def manager(monkeypatch):
    manager = BrowserManager()
    monkeypatch.setattr(network, "browser_manager", manager)
    monkeypatch.setattr(navigation, "browser_manager", manager)
    return manager


class _FakePage:
    url = "about:blank"

    def on(self, *_args):
        pass

    async def title(self):
        return "fixture"

    async def goto(self, *_args, **_kwargs):
        return SimpleNamespace(status=200)

    async def reload(self, *_args, **_kwargs):
        return SimpleNamespace(status=200)


class _FakeContext:
    pages = [_FakePage()]

    def on(self, *_args):
        pass

    async def add_init_script(self, *_args, **_kwargs):
        pass


@pytest.fixture
def fake_browser(manager, monkeypatch):
    """Real launch path against a fake Camoufox entry point."""

    class FakeCamoufox:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return SimpleNamespace(contexts=[_FakeContext()])

        async def __aexit__(self, *_args):
            pass

    module = types.ModuleType("camoufox.async_api")
    module.AsyncCamoufox = FakeCamoufox
    monkeypatch.setitem(sys.modules, "camoufox.async_api", module)
    monkeypatch.setattr(BrowserManager, "default_config", {})
    return manager


# --- A1: structured query -------------------------------------------------


async def test_query_params_keep_complete_keys_and_cap_only_values(manager):
    url = f"https://example.test/api?fp=1&fp=2&long={LONG_VALUE}&empty=&n=1"
    manager._network_requests.append(entry(1, url=url))
    summary = (await network.list_network_requests())[0]

    assert set(summary["query_params"]) == {"fp", "long", "empty", "n"}
    assert summary["query_params"]["fp"] == "2"  # duplicate key keeps the last value
    assert summary["query_params"]["empty"] == ""
    assert summary["query_params"]["n"] == "1"
    assert summary["query_params"]["long"] == "v" * network.URL_PREVIEW_CHARS + "…"
    assert summary["query_params"]["long"].endswith("…")
    assert summary["query_param_multi"] == {"fp": 2}
    # The URL preview itself is still cut, which is exactly why the keys matter.
    assert summary["url_truncated"] is True


async def test_url_without_query_returns_empty_dicts(manager):
    manager._network_requests.append(entry(1, url="https://example.test/api"))
    manager._network_requests.append(entry(2, url=""))
    rows = await network.list_network_requests()
    assert all(row["query_params"] == {} for row in rows)
    assert all(row["query_param_multi"] == {} for row in rows)


async def test_full_url_opt_in_returns_the_complete_url(manager):
    url = f"https://example.test/api?fp=1&fp=2&long={LONG_VALUE}"
    manager._network_requests.append(entry(1, url=url))

    preview = (await network.list_network_requests())[0]
    assert preview["url_truncated"] is True
    assert preview["url"].endswith("…")
    assert preview["url_length"] == len(url)

    full = (await network.list_network_requests(full_url=True))[0]
    assert full["url"] == url
    assert full["url_truncated"] is False
    assert full["url_length"] == len(url)
    assert full["query_params"] == preview["query_params"]


async def test_malformed_url_does_not_break_the_listing(manager):
    manager._network_requests.append(entry(1, url="https://example.test/[broken?x=1"))
    row = (await network.list_network_requests())[0]
    assert isinstance(row["query_params"], dict)


async def test_data_urls_and_huge_keyless_beacons_stay_bounded(manager):
    data_url = "data:image/svg+xml,<svg>?payload=" + ("X" * 10000)
    beacon_url = "https://example.test/beacon?" + ("B" * 5000)
    many_keys_url = "https://example.test/api?" + "&".join(f"k{i}=1" for i in range(150))
    manager._network_requests.extend([
        entry(1, url=data_url),
        entry(2, url=beacon_url),
        entry(3, url=many_keys_url),
    ])
    rows = {r["id"]: r for r in await network.list_network_requests()}
    assert rows[1]["query_params"] == {} and rows[1]["query_param_multi"] == {}
    assert len(rows[2]["query_params"]) == 1
    only_key = next(iter(rows[2]["query_params"]))
    assert len(only_key) == network.URL_PREVIEW_CHARS + 1 and only_key.endswith("…")
    assert len(rows[3]["query_params"]) == network.MAX_QUERY_PARAM_KEYS


# --- A6: session_epoch ----------------------------------------------------


async def test_epoch_is_on_every_summary_and_on_request_detail(manager):
    manager.session_epoch = 3
    manager._network_requests.extend([entry(1), entry(2)])
    rows = await network.list_network_requests()
    assert [row["session_epoch"] for row in rows] == [3, 3]
    assert (await network.get_network_request(1))["session_epoch"] == 3
    assert (await network.get_network_request(9))["session_epoch"] == 3


async def test_epoch_starts_at_zero_and_increments_per_launch(manager, fake_browser):
    assert manager.session_epoch == 0

    first = await navigation.launch_browser()
    assert first["status"] == "launched" and first["session_epoch"] == 1

    again = await navigation.launch_browser()
    assert again["status"] == "already_running" and again["session_epoch"] == 1

    await manager.close()
    second = await navigation.launch_browser()
    assert second["session_epoch"] == 2


# --- A5: real capture state on launch/navigate ----------------------------


async def test_launch_reports_the_real_buffer_not_just_the_flag(manager, fake_browser):
    fresh = await navigation.launch_browser()
    assert fresh["capture_active"] is False
    assert fresh["capture_pattern"] == "**/*"
    assert fresh["buffer_size"] == 0

    # The flag says "capturing" while the buffer is empty: the shape must show it.
    manager._capturing = True
    empty = (await network.network_capture("status"))["buffer_size"]
    relaunch = await navigation.launch_browser()
    assert relaunch["capture_active"] is True
    assert relaunch["buffer_size"] == empty == 0

    manager._network_requests.append(entry(1))
    populated = await navigation.launch_browser()
    assert populated["buffer_size"] == len(manager._network_requests) == 1
    assert populated["session_epoch"] == relaunch["session_epoch"]


async def test_navigate_reports_post_clear_capture_state(manager):
    page = _FakePage()
    manager.get_active_page = AsyncMock(return_value=page)
    manager.session_epoch = 5
    manager._capturing = True
    manager._capture_pattern = "**/api/*"
    manager._network_requests.append(entry(1))

    cleared = await navigation.navigate("https://example.test/")
    assert cleared["capture_active"] is True
    assert cleared["capture_pattern"] == "**/api/*"
    assert cleared["buffer_size"] == 0  # the stale entry was cleared before goto
    assert cleared["session_epoch"] == 5
    assert any("cleared" in warning for warning in cleared["warnings"])

    manager._network_requests.append(entry(2))
    kept = await navigation.navigate("https://example.test/", clear_network_capture=False)
    assert kept["buffer_size"] == 1


async def test_navigate_goto_error_still_reports_epoch(manager):
    page = SimpleNamespace(
        url="https://example.test/",
        goto=AsyncMock(side_effect=RuntimeError("Page.goto: NS_ERROR_CONNECTION_REFUSED")),
    )
    manager.get_active_page = AsyncMock(return_value=page)
    manager.session_epoch = 2
    result = await navigation.navigate("https://example.test/")
    assert result["phase"] == "goto"
    assert result["session_epoch"] == 2
    assert result["capture_active"] is False and result["buffer_size"] == 0
