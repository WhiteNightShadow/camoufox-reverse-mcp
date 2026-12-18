"""Tests for stale-session detection and RDP tab polling (no browser needed)."""
from __future__ import annotations

import asyncio

import pytest

from camoufox_reverse_mcp.browser import BrowserManager
from camoufox_reverse_mcp.debugger_rdp_tools import FireFoxDebugger, RdpError


class _Page:
    def __init__(self, closed: bool = False):
        self._closed = closed

    def is_closed(self) -> bool:
        return self._closed


class _Browser:
    def __init__(self, connected: bool = True):
        self._connected = connected
        self.closed = False

    def is_connected(self) -> bool:
        return self._connected

    async def close(self):
        self.closed = True


def test_alive_session_is_usable():
    mgr = BrowserManager()
    mgr.browser = _Browser(connected=True)
    mgr.pages = {"default": _Page()}
    assert asyncio.run(mgr._session_is_usable()) is True


def test_disconnected_browser_is_dead():
    mgr = BrowserManager()
    mgr.browser = _Browser(connected=False)
    mgr.pages = {"default": _Page()}
    assert asyncio.run(mgr._session_is_usable()) is False


def test_all_pages_closed_is_dead():
    mgr = BrowserManager()
    mgr.browser = _Browser(connected=True)
    mgr.pages = {"default": _Page(closed=True)}
    assert asyncio.run(mgr._session_is_usable()) is False


def test_untracked_pages_are_not_called_dead():
    mgr = BrowserManager()
    mgr.browser = _Browser(connected=True)
    mgr.pages = {}
    assert asyncio.run(mgr._session_is_usable()) is True


def test_objects_without_liveness_methods_count_as_alive():
    """Fakes/older Playwright must not be treated as a dead session."""

    class _Bare:
        pass

    class _BarePage:
        pass

    mgr = BrowserManager()
    mgr.browser = _Bare()
    mgr.pages = {"default": _BarePage()}
    assert asyncio.run(mgr._session_is_usable()) is True


def test_get_active_page_rejects_closed_page():
    mgr = BrowserManager()

    async def _ensure():
        return None

    mgr._ensure_browser = _ensure  # type: ignore[assignment]
    mgr.active_page_name = "default"
    mgr.pages = {"default": _Page(closed=True)}
    with pytest.raises(RuntimeError) as exc:
        asyncio.run(mgr.get_active_page())
    assert "dead session" in str(exc.value)


class _FakeRdp:
    def __init__(self, tabs_sequence):
        self._tabs = list(tabs_sequence)
        self.calls = 0

    def call(self, request, timeout):
        self.calls += 1
        tabs = self._tabs.pop(0) if self._tabs else []
        return {"tabs": tabs}


def test_wait_for_tabs_polls_until_a_tab_appears():
    dbg = object.__new__(FireFoxDebugger)
    rdp = _FakeRdp([[], [], [{"actor": "tab1", "url": "http://x/", "title": "x"}]])
    tabs = dbg._wait_for_tabs(rdp, timeout=2.0)
    assert tabs and tabs[0]["actor"] == "tab1"
    assert rdp.calls >= 3


def test_wait_for_tabs_returns_empty_after_timeout():
    dbg = object.__new__(FireFoxDebugger)
    rdp = _FakeRdp([])
    assert dbg._wait_for_tabs(rdp, timeout=0.2) == []


def test_wait_for_tabs_survives_rdp_errors():
    class _Boom:
        def call(self, request, timeout):
            raise RdpError("boom")

    dbg = object.__new__(FireFoxDebugger)
    assert dbg._wait_for_tabs(_Boom(), timeout=0.1) == []


class _NoTabsRdp:
    def call(self, request, timeout):
        return {"tabs": []}


class _OneTabRdp:
    def call(self, request, timeout):
        return {"tabs": [{"actor": "t1", "url": "http://x/", "title": "x"}]}


def _debugger_with(rdp):
    import threading

    dbg = object.__new__(FireFoxDebugger)
    dbg.rdp = rdp
    dbg.port = 1234
    dbg._cancel = threading.Event()
    return dbg


def test_wait_first_page_raises_when_no_tab_appears():
    dbg = _debugger_with(_NoTabsRdp())
    with pytest.raises(RdpError) as exc:
        dbg._wait_first_page(0.2)
    assert "no usable tab" in str(exc.value)


def test_wait_first_page_returns_when_a_tab_exists():
    dbg = _debugger_with(_OneTabRdp())
    dbg._wait_first_page(0.2)  # must not raise


def test_active_page_fallback_repairs_closed_active_tab():
    mgr = BrowserManager()

    async def _ensure():
        return None

    mgr._ensure_browser = _ensure  # type: ignore[assignment]
    open_page = _Page(closed=False)
    mgr.pages = {"default": open_page, "secondary": _Page(closed=True)}
    mgr.active_page_name = "secondary"
    mgr.browser = _Browser(connected=True)

    assert asyncio.run(mgr._session_is_usable()) is True
    resolved = asyncio.run(mgr.get_active_page())
    assert resolved is open_page
    assert mgr.active_page_name == "default"
    assert "secondary" not in mgr.pages


def test_enable_uses_wait_for_tabs_and_respects_cancel():
    import threading

    class _EnableRdp:
        def __init__(self):
            self.list_calls = 0

        def call(self, request, timeout):
            t = request.get("type")
            if t == "listTabs":
                self.list_calls += 1
                if self.list_calls < 3:
                    return {"tabs": []}
                return {"tabs": [{"actor": "tabA", "url": "https://example.test/", "title": "t"}]}
            if t == "getTarget":
                return {"frame": {"actor": "frameA", "consoleActor": "conA", "threadActor": "thA"}}
            if t == "attach":
                return {"type": "paused"}
            if t == "isAttached":
                return {"value": True}
            if t == "resume":
                return {}
            return {}

        def mark(self):
            return 0

        def wait_event(self, pred, timeout=0):
            return None

    dbg = FireFoxDebugger()
    dbg.rdp = _EnableRdp()  # type: ignore[assignment]
    info = dbg.enable()
    assert info["tab"] == "tabA"
    assert dbg.rdp.list_calls == 3

    cancelled_dbg = object.__new__(FireFoxDebugger)
    cancelled_dbg._cancel = threading.Event()
    cancelled_dbg._cancel.set()
    with pytest.raises(RdpError, match="cancelled"):
        cancelled_dbg._wait_for_tabs(_FakeRdp([[]]), timeout=1.0)


# ---- connected handle with zero usable pages (launch must not dead-end) ----


class _Context:
    """Minimal context double exposing ``new_page()``."""

    def __init__(self, pages=None, new_page_raises: bool = False):
        self.pages = list(pages or [])
        self._raises = new_page_raises
        self.created: list = []

    async def new_page(self):
        if self._raises:
            raise RuntimeError("target closed")
        page = _Page()
        self.pages.append(page)
        self.created.append(page)
        return page


def _manager_with_context(ctx):
    mgr = BrowserManager()
    mgr.browser = _Browser(connected=True)
    mgr.contexts = {"default": ctx}
    mgr.pages = {}
    mgr.active_page_name = "default"
    return mgr


def test_launch_heals_connected_handle_that_lost_every_page():
    """Regression: connected + zero pages used to answer ``already_running`` with an
    empty page map while ``get_active_page()`` raised "dead session" forever."""
    ctx = _Context()
    mgr = _manager_with_context(ctx)

    result = asyncio.run(mgr.launch({}))

    assert result["status"] == "already_running"
    assert result.get("healed_page") is True
    assert result["pages"], "a usable page must be reported after healing"
    assert mgr._recovered_stale_session is False


def test_healed_page_is_actually_usable():
    """The page created during healing must satisfy the same selector the tools use."""
    ctx = _Context()
    mgr = _manager_with_context(ctx)

    asyncio.run(mgr.launch({}))

    resolved = mgr._select_usable_page()
    assert resolved is not None
    assert resolved in ctx.created


def test_heal_missing_page_returns_none_when_new_page_raises():
    ctx = _Context(new_page_raises=True)
    mgr = _manager_with_context(ctx)
    assert asyncio.run(mgr._heal_missing_page()) is None


def test_heal_missing_page_returns_none_without_new_page_support():
    class _Bare:
        pages: list = []

    mgr = BrowserManager()
    mgr.contexts = {"default": _Bare()}
    mgr.pages = {}
    assert asyncio.run(mgr._heal_missing_page()) is None


def test_untracked_page_semantics_unchanged_for_liveness_probe():
    """``_session_is_usable`` still refuses to call an empty map dead; the launch
    layer is what decides a page must exist."""
    mgr = BrowserManager()
    mgr.browser = _Browser(connected=True)
    mgr.pages = {}
    assert asyncio.run(mgr._session_is_usable()) is True


def test_session_is_usable_is_read_only_and_idempotent_on_closed_page():
    """Calling ``_session_is_usable`` repeatedly must not mutate ``self.pages``."""
    mgr = BrowserManager()
    mgr.browser = _Browser(connected=True)
    closed_page = _Page(closed=True)
    mgr.pages = {"default": closed_page}

    assert asyncio.run(mgr._session_is_usable()) is False
    assert mgr.pages == {"default": closed_page}
    assert asyncio.run(mgr._session_is_usable()) is False


def test_immediate_launch_after_tab_close_heals_in_place_without_losing_state():
    """Calling ``launch`` directly while the closed page is still in ``self.pages``
    must heal in-place (preserving captures/epoch) instead of tearing down."""
    ctx = _Context()
    mgr = _manager_with_context(ctx)
    mgr.pages = {"default": _Page(closed=True)}
    mgr.session_epoch = 4
    mgr._network_requests.append({"id": 1, "url": "https://example.test/"})

    result = asyncio.run(mgr.launch({}))

    assert result["status"] == "already_running"
    assert result.get("healed_page") is True
    assert result["session_epoch"] == 4
    assert len(mgr._network_requests) == 1
    assert mgr._recovered_stale_session is False
    assert mgr.pages["default"] in ctx.created


def test_crash_event_marks_open_page_unusable_closes_it_and_heals_on_launch():
    """A Playwright ``crash`` event before ``is_closed()`` flips must mark the
    page unusable immediately, schedule ``page.close()``, and heal on launch."""

    class _CrashablePage:
        url = "about:blank"

        def __init__(self):
            self._closed = False
            self.close_calls = 0
            self.handlers: dict[str, list] = {}

        def is_closed(self) -> bool:
            return self._closed

        def on(self, event: str, cb):
            self.handlers.setdefault(event, []).append(cb)

        async def close(self):
            self.close_calls += 1
            self._closed = True

    class _CrashContext:
        def __init__(self, initial_page):
            self.pages = [initial_page]
            self.created: list = []

        async def new_page(self):
            replacement = _CrashablePage()
            self.pages.append(replacement)
            self.created.append(replacement)
            return replacement

    async def _scenario():
        crashed = _CrashablePage()
        ctx = _CrashContext(crashed)
        mgr = BrowserManager()
        mgr.browser = _Browser(connected=True)
        mgr.contexts = {"default": ctx}
        mgr.pages = {"default": crashed}
        mgr.active_page_name = "default"
        mgr._attach_listeners(crashed)
        # Idempotency check: attaching twice must not double-register handlers.
        mgr._attach_listeners(crashed)
        assert len(crashed.handlers["crash"]) == 1

        # Fire crash while _closed is still False.
        for cb in crashed.handlers["crash"]:
            cb(crashed)
        assert mgr._is_page_usable(crashed) is False
        assert await mgr._session_is_usable() is False
        await asyncio.sleep(0)
        assert crashed.close_calls == 1

        res = await mgr.launch({})
        assert res["status"] == "already_running"
        assert res.get("healed_page") is True
        assert mgr.pages["default"] in ctx.created

    asyncio.run(_scenario())


def test_heal_prioritizes_active_context_and_reattaches_intercept_routes():
    """Healing must prefer ``active_page_name`` context and re-bind saved routes."""
    routed: list[tuple[str, object]] = []

    class _RoutablePage(_Page):
        url = "about:blank"

        async def route(self, pattern: str, handler):
            routed.append((pattern, handler))

    class _RoutableContext(_Context):
        async def new_page(self):
            page = _RoutablePage()
            self.pages.append(page)
            self.created.append(page)
            return page

    default_ctx = _RoutableContext()
    imported_ctx = _RoutableContext()
    mgr = BrowserManager()
    mgr.browser = _Browser(connected=True)
    mgr.contexts = {"default": default_ctx, "imported_1": imported_ctx}
    mgr.pages = {}
    mgr.active_page_name = "imported_1"
    sentinel_handler = object()
    mgr._route_handlers = {"**/api/*": sentinel_handler}

    result = asyncio.run(mgr.launch({}))

    assert result["status"] == "already_running"
    assert result["healed_page"] is True
    assert result["active_page"] == "imported_1"
    assert not default_ctx.created
    assert len(imported_ctx.created) == 1
    assert routed == [("**/api/*", sentinel_handler)]


def test_launch_browser_tool_surfaces_healed_page_capture_state_and_override_warning(monkeypatch):
    """Tool-level ``launch_browser`` must preserve epoch/capture state and warn on ignored overrides."""
    from camoufox_reverse_mcp.tools import navigation

    ctx = _Context()
    mgr = _manager_with_context(ctx)
    mgr.pages = {"default": _Page(closed=True)}
    mgr.session_epoch = 7
    mgr._capturing = True
    mgr._capture_pattern = "**/v1/*"
    mgr._network_requests.append({"id": 3, "url": "https://example.test/v1/x"})
    monkeypatch.setattr(navigation, "browser_manager", mgr)

    res = asyncio.run(navigation.launch_browser(proxy="http://127.0.0.1:9999"))

    assert res["status"] == "already_running"
    assert res["healed_page"] is True
    assert res["session_epoch"] == 7
    assert res["capture_active"] is True
    assert res["capture_pattern"] == "**/v1/*"
    assert res["buffer_size"] == 1
    assert any("ignored" in w for w in res.get("warnings", []))


def test_repeated_crash_close_gc_cycles_never_poison_healed_pages_via_id_reuse():
    """Garbage-collected crashed Page objects must never poison newly allocated
    replacement pages or skip listener attachment when Python reuses object ids."""
    import gc

    class _RealisticPage:
        url = "about:blank"

        def __init__(self, ctx):
            self._ctx = ctx
            self._closed = False
            self.handlers: dict[str, list] = {}

        def is_closed(self) -> bool:
            return self._closed

        def on(self, event: str, cb):
            self.handlers.setdefault(event, []).append(cb)

        async def close(self):
            if not self._closed:
                self._closed = True
                for cb in list(self.handlers.get("close", [])):
                    cb()
                self.handlers.clear()
                if self in self._ctx.pages:
                    self._ctx.pages.remove(self)

    class _RealisticContext:
        def __init__(self):
            self.pages: list = []

        async def new_page(self):
            p = _RealisticPage(self)
            self.pages.append(p)
            return p

    async def _scenario():
        mgr = BrowserManager()
        mgr.browser = _Browser(connected=True)
        ctx = _RealisticContext()
        mgr.contexts = {"default": ctx}
        p = await ctx.new_page()
        mgr._attach_listeners(p)
        mgr.pages["default"] = p
        mgr.active_page_name = "default"

        for _ in range(30):
            current = mgr.pages["default"]
            for cb in list(current.handlers.get("crash", [])):
                cb(current)
            await asyncio.sleep(0)
            del current
            res = await mgr.launch({})
            gc.collect()
            assert res["status"] == "already_running"
            assert res.get("healed_page") is True
            active = await mgr.get_active_page()
            assert mgr._is_page_usable(active) is True
            assert "crash" in active.handlers

    asyncio.run(_scenario())



