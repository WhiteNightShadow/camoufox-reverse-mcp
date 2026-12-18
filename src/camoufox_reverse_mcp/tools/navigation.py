from __future__ import annotations

import asyncio
import base64

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ..server import browser_manager, mcp
from ..utils.evidence import url_preview_fields
from ..utils.frames import list_frame_metadata
from ..utils.jsvmp_hooks import main_world_init_script, proxy_probe, transparent_probe
from ..utils.presets import canonical_preset, preset_expression
from ..utils.worlds import native_main_world_available

_PRE_INJECT_REGISTER_TIMEOUT = 10.0


def _session_epoch() -> int:
    """Current browser session epoch (0 before the first successful launch)."""
    return int(getattr(browser_manager, "session_epoch", 0) or 0)


def _capture_state() -> dict:
    """Real capture-buffer state, from the same source as network_capture(status).

    Read at call time, not from the ``capturing`` flag alone: after a relaunch
    the flag can look live while the buffer is empty, which used to make "the
    request never happened" indistinguishable from "nothing is buffered yet".
    """
    try:
        status = browser_manager.capture_status()
        return {
            "capture_active": bool(status.get("active", False)),
            "capture_pattern": status.get("pattern"),
            "buffer_size": int(status.get("buffer_size") or 0),
        }
    except Exception:
        return {"capture_active": False, "capture_pattern": None, "buffer_size": 0}


def _with_session_state(result: dict) -> dict:
    """Attach the live capture state and the evidence epoch to a tool result."""
    result.update(_capture_state())
    result.setdefault("session_epoch", _session_epoch())
    return result


@mcp.tool()
async def launch_browser(
    headless: bool | None = None,
    os_type: str | None = None,
    locale: str | None = None,
    proxy: str | None = None,
    humanize: bool | None = None,
    geoip: bool | None = None,
    block_images: bool | None = None,
    block_webrtc: bool | None = None,
    enable_trace: bool = False,
    trace_objects: list[str] | None = None,
    trace_max_events: int = 100000,
    ws_endpoint: str | None = None,
    browser_version: str | None = None,
) -> dict:
    """Launch the Camoufox anti-detection browser, or attach to a running one.

    Leave out any option you do not need to change. It then keeps the value the
    server was started with (for example --headless), or the default below if
    the server did not set one. An option passed here wins for this launch.

    Args:
        headless: Run in headless mode (default False).
        os_type: OS fingerprint - "auto", "windows", "macos", or "linux"
            (default "auto").
        locale: Browser locale (e.g. "zh-CN"). "auto" detects system locale
            (default "auto").
        proxy: Proxy server URL (e.g. "http://127.0.0.1:7890").
        humanize: Enable humanized mouse movement.
        geoip: Auto-infer geolocation from proxy IP.
        block_images: Block image loading.
        block_webrtc: Block WebRTC to prevent IP leaks.
        enable_trace: Enable engine-level property access tracing.
            Requires camoufox-reverse custom browser build.
            When enabled, use trace_property_access() to capture DOM access.
        trace_objects: Optional exact native object-name allowlist (for example
            ["navigator", "screen", "webgl"]). Empty traces all native sites
            declared by the selected reverse build.
        trace_max_events: Per Firefox process/session event cap (1..200000).
        browser_version: Select one already-installed Camoufox 0.5+ browser
            without changing its persistent active version. Use a repo-qualified
            selector such as "official/beta.30" or
            "whitenightshadow/152.0.4-beta.30-reverse.5". Omit it to preserve the
            active/default behavior, including Camoufox 0.4.x installations.
            The selected browser must match the active browser's exact
            version/build because Camoufox reads shared resources from active.
        ws_endpoint: Attach to an already-running Camoufox server instead of
            launching a new browser. Start the server with
            `python -m camoufox server`, copy its "Websocket endpoint:
            ws://127.0.0.1:<port>/<guid>" line, and pass that full URL here.
            When set, all other launch args (os_type/locale/proxy/...) are
            ignored — fingerprint config is owned by the running server. Start the
            server with an os fingerprint matching the host for font-metric parity
            (attach mode cannot inject the host/os font-fallback shim that launch
            mode does). close_browser() will only disconnect; the server keeps running.

    Returns:
        dict with status, config, and page list, plus the live capture state
        (``capture_active`` bool, ``capture_pattern`` str|None, ``buffer_size``
        int) read from the same source as network_capture(action="status"), so
        a relaunch that leaves the buffer empty is visible immediately instead
        of looking like "the request never happened". ``session_epoch`` (int)
        identifies this browser session; evidence from different epochs must
        not be mixed. When a connected browser had lost every usable page,
        in-place tab recovery sets ``healed_page=True`` on ``already_running``.
    """
    try:
        if ws_endpoint:
            # Attach mode: only the endpoint matters; the server owns the config.
            result = await browser_manager.launch({"ws_endpoint": ws_endpoint})
            if result.get("status") == "already_running":
                result.setdefault("warnings", []).append(
                    "A browser is already active. Call close_browser() before attaching."
                )
            return _with_session_state(result)

        config = {
            "enable_trace": enable_trace,
            "trace_objects": trace_objects or [],
            "trace_max_events": trace_max_events,
        }
        # Only values the caller passed go in, so the rest keep the startup options.
        options = {
            "headless": headless, "os": os_type, "locale": locale,
            "humanize": humanize, "geoip": geoip,
            "block_images": block_images, "block_webrtc": block_webrtc,
        }
        passed_overrides = {key: value for key, value in options.items() if value is not None}
        config.update(passed_overrides)
        if browser_version:
            config["browser_version"] = browser_version
        if proxy:
            config["proxy"] = {"server": proxy}
        explicit_launch_overrides = bool(
            passed_overrides
            or browser_version
            or proxy
            or enable_trace
            or trace_objects
        )
        result = await browser_manager.launch(config)

        if result.get("status") == "already_running":
            result["persistent_scripts_count"] = len(browser_manager._persistent_scripts)
            result["active_captures"] = browser_manager._capturing
            result["captured_requests_count"] = len(browser_manager._network_requests)
            from .instrumentation import _active_routes
            intercept_handlers = getattr(browser_manager, "_route_handlers", None) or {}
            result["active_routes"] = len(_active_routes) + len(intercept_handlers)
            has_residuals = (
                len(browser_manager._persistent_scripts) > 0
                or len(browser_manager._network_requests) > 0
                or len(_active_routes) > 0
                or len(intercept_handlers) > 0
            )
            if has_residuals:
                result.setdefault("warnings", []).append(
                    "browser already running with residual state. "
                    "Call reset_browser_state() or close_browser() + launch_browser()."
                )
            if explicit_launch_overrides:
                result.setdefault("warnings", []).append(
                    "Launch-time options passed to an already-running browser were ignored; "
                    "call close_browser() first to apply new launch options."
                )

        return _with_session_state(result)
    except Exception as e:
        return {"error": str(e)}


async def _close_browser_impl() -> dict:
    """Close the Camoufox browser and release all resources."""
    try:
        from .instrumentation import (
            _active_routes,
            _source_site_registry,
            _stop,
        )

        route_count = len(_active_routes)
        site_count = len(_source_site_registry)
        await _stop(None)
        _source_site_registry.clear()
        result = await browser_manager.close()
        result["instrumentation_routes_cleared"] = route_count
        result["source_sites_cleared"] = site_count
        return result
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def close_browser() -> dict:
    """Close the browser after serializing any native trace transition."""
    async with browser_manager._trace_action_lock:
        return await _close_browser_impl()


@mcp.tool()
async def navigate(
    url: str,
    wait_until: str = "load",
    pre_inject_hooks: list[str] | None = None,
    collect_response_chain: bool = True,
    clear_network_capture: bool = True,
) -> dict:
    """Navigate to a URL, with optional hook pre-injection and redirect tracing.

    Args:
        url: Target URL.
        wait_until: "load", "domcontentloaded", or "networkidle".
        pre_inject_hooks: Hook preset names to register before navigation.
        collect_response_chain: Record responses for final_status resolution.
        clear_network_capture: Clear stale network buffer before navigating.

    Returns:
        dict with url, title, initial_status, final_status, redirect_chain,
        hooks_injected, reloaded, warnings, plus the live capture state
        (``capture_active`` bool, ``capture_pattern`` str|None, ``buffer_size``
        int) read from the same source as network_capture(action="status") —
        after clear_network_capture=True this is the post-clear buffer, which is
        the state comparisons must use. ``session_epoch`` (int) identifies the
        browser session; evidence from different epochs must not be mixed.
    """
    try:
        page = await browser_manager.get_active_page()
        warnings: list[str] = []
        hooks_injected: list[str] = []

        if clear_network_capture:
            try:
                cleared_count = len(browser_manager._network_requests)
                if cleared_count > 0:
                    browser_manager.clear_network_capture()
                    warnings.append(f"cleared {cleared_count} stale network requests")
            except Exception:
                pass

        if collect_response_chain:
            browser_manager.reset_nav_responses()

        if pre_inject_hooks:
            for name in pre_inject_hooks:
                ok, msg = await _inject_hook_by_name(name, page)
                if ok:
                    hooks_injected.append(name)
                else:
                    warnings.append(f"hook '{name}' failed: {msg}")

        navigation_timed_out = False
        try:
            resp = await page.goto(url, wait_until=wait_until, timeout=30000)
        except Exception as e:
            if isinstance(e, (PlaywrightTimeoutError, asyncio.TimeoutError)):
                warnings.append(f"goto timeout for '{wait_until}'; checking usability")
                try:
                    dom_ready = await asyncio.wait_for(page.evaluate("document.readyState"), timeout=3.0)
                    current_url = page.url
                    if dom_ready in ("interactive", "complete") and current_url != "about:blank":
                        warnings.append(f"page usable (readyState={dom_ready})")
                        resp = None
                        navigation_timed_out = True
                    else:
                        raise
                except Exception:
                    raise
            else:
                # goto logs often contain "waiting until load" even for refused
                # connections. Preserve the original transport error rather than
                # masking it with a failed readyState probe on an error page.
                return _with_session_state({"error": str(e), "phase": "goto", "requested_url": url,
                        "current_url": page.url,
                        "guidance": "Inspect captured document failures and current page state; no automatic navigation replay was attempted."})
        initial_status = resp.status if resp else None

        reloaded = False
        if hooks_injected:
            try:
                if collect_response_chain:
                    browser_manager.reset_nav_responses()
                resp2 = await page.reload(wait_until=wait_until)
                reloaded = True
                if resp2:
                    initial_status = resp2.status
            except Exception as e:
                warnings.append(f"auto-reload failed: {e}")

        final_status = None
        chain = []
        if collect_response_chain:
            chain = list(browser_manager._nav_responses)
            for r in reversed(chain):
                if r["url"] == page.url or r.get("resource_type") == "document":
                    final_status = r["status"]
                    break

        return _with_session_state({
            "url": page.url, "title": await page.title(),
            "initial_status": initial_status,
            "final_status": final_status if final_status is not None else initial_status,
            "redirect_chain": chain if collect_response_chain else None,
            "hooks_injected": hooks_injected, "reloaded": reloaded,
            "navigation_timed_out": navigation_timed_out,
            "warnings": warnings if warnings else None,
        })
    except Exception as e:
        return {"error": str(e)}


async def _inject_hook_by_name(name: str, page=None) -> tuple[bool, str]:
    """Register a hook as a persistent context-level script.

    page tells the JSVMP probes whether Camoufox's native main-world channel is
    on; without one they assume it is.
    """
    try:
        # Probes and presets all go into the page main world (presets since
        # v1.10.0; in the isolated world they missed the page's own calls).
        if name in ("jsvmp_probe", "jsvmp_probe_transparent"):
            native = page is None or await native_main_world_available(page)
            probe = proxy_probe() if name == "jsvmp_probe" else transparent_probe()
            js = main_world_init_script(probe, native=native)
            persist_name = f"pre_inject:{name}"
        elif canonical_preset(name) is not None:
            native = page is None or await native_main_world_available(page)
            js = main_world_init_script(preset_expression(name), native=native, label="MCP preset")
            persist_name = f"pre_inject:{name}"
        else:
            return False, f"unknown hook name: {name}"
    except Exception as e:
        return False, f"prepare failed: {e}"
    try:
        await asyncio.wait_for(
            browser_manager.add_persistent_script(persist_name, js),
            timeout=_PRE_INJECT_REGISTER_TIMEOUT,
        )
        return True, "ok"
    except asyncio.TimeoutError:
        return False, "add_persistent_script timed out (10s)"
    except Exception as e:
        return False, f"add_persistent_script failed: {e}"


@mcp.tool()
async def reload(wait_until: str = "load") -> dict:
    """Reload the current page, preserving any init scripts."""
    try:
        page = await browser_manager.get_active_page()
        current_url = page.url
        if not current_url or current_url == "about:blank":
            return {"error": "No page loaded to reload"}
        await page.goto(current_url, wait_until=wait_until)
        return {"url": page.url, "title": await page.title()}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def take_screenshot(full_page: bool = False, selector: str | None = None) -> dict:
    """Take a screenshot of the current page or a specific element.

    Args:
        full_page: Capture the entire scrollable page.
        selector: CSS selector of a specific element to capture.
    """
    try:
        page = await browser_manager.get_active_page()
        if selector:
            elem = await page.query_selector(selector)
            if not elem:
                return {"error": f"Element not found: {selector}"}
            data = await elem.screenshot()
        else:
            data = await page.screenshot(full_page=full_page)
        return {"screenshot_base64": base64.b64encode(data).decode(), "format": "png"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def take_snapshot(timeout_ms: int = 5000, max_nodes: int = 1000) -> dict:
    """Get a bounded accessibility tree, or a labelled DOM fallback.

    Args:
        timeout_ms: Maximum wait for snapshot collection (1..30000). A hung
            error-page accessibility query returns an error without restarting
            the browser or replaying navigation.
        max_nodes: Maximum retained tree containers (1..5000). Depth is capped
            at 16 and individual strings at 2000 characters; truncation is explicit.
    """
    if not 1 <= timeout_ms <= 30000 or not 1 <= max_nodes <= 5000:
        return {"error": "timeout_ms must be 1..30000 and max_nodes 1..5000"}
    try:
        page = await browser_manager.get_active_page()
        async def collect():
            try:
                return await page.accessibility.snapshot(), "accessibility"
            except AttributeError:
                return await page.evaluate("""(limit) => {
                    let visited = 0;
                    function walk(node, depth) {
                        if (!node) return null;
                        if (++visited > limit || depth > 16) return {truncated: true};
                        const item = {};
                        const tag = node.tagName ? node.tagName.toLowerCase() : '';
                        const role = node.getAttribute ? (node.getAttribute('role') || tag) : '';
                        if (role) item.role = role;
                        const name = node.getAttribute ? (node.getAttribute('aria-label')
                            || node.getAttribute('alt') || node.getAttribute('title')
                            || (node.tagName === 'INPUT' ? node.getAttribute('placeholder') : '') || '') : '';
                        if (name) item.name = name;
                        if (['INPUT','TEXTAREA','SELECT'].includes(node.tagName)) item.value = node.value || '';
                        const text = [], children = [];
                        for (const child of (node.childNodes || [])) {
                            if (visited >= limit) { item.truncated = true; break; }
                            if (child.nodeType === 3) { const t = child.textContent.trim(); if (t) text.push(t); }
                            else if (child.nodeType === 1) { const c = walk(child, depth + 1); if (c) children.push(c); }
                        }
                        if (text.length && !children.length) item.text = text.join(' ');
                        if (children.length) item.children = children;
                        return item;
                    }
                    return walk(document.body, 0);
                }""", max_nodes), "dom_fallback"
        snapshot, method = await asyncio.wait_for(collect(), timeout_ms / 1000)
        remaining = max_nodes
        truncated = False
        def trim(value, depth=0):
            nonlocal remaining, truncated
            if isinstance(value, (dict, list)):
                if remaining <= 0 or depth > 16:
                    truncated = True
                    return {"truncated": True}
                remaining -= 1
                if isinstance(value, dict):
                    if value.get("truncated") is True:
                        truncated = True
                    return {key: trim(item, depth + 1) for key, item in value.items()}
                result = []
                for item in value:
                    if remaining <= 0:
                        truncated = True
                        break
                    result.append(trim(item, depth + 1))
                return result
            if isinstance(value, str) and len(value) > 2000:
                truncated = True
                return value[:2000]
            return value
        result = trim(snapshot)
        return {"snapshot": result, "method": method, "truncated": truncated,
                "limits": {"max_nodes": max_nodes, "max_depth": 16, "max_text_chars": 2000}}
    except asyncio.TimeoutError:
        return {"error": "Snapshot timed out; inspect get_page_info and captured network failures instead of repeating the same snapshot.",
                "timeout_ms": timeout_ms, "automatic_retry": False}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def click(selector: str) -> dict:
    """Click on a page element."""
    try:
        page = await browser_manager.get_active_page()
        await page.click(selector)
        return {"status": "clicked", "selector": selector}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def type_text(selector: str, text: str, delay: int = 50) -> dict:
    """Type text into an input field with realistic keystroke delays."""
    try:
        page = await browser_manager.get_active_page()
        await page.type(selector, text, delay=delay)
        return {"status": "typed", "selector": selector, "text": text}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def wait_for(
    selector: str | None = None,
    url_pattern: str | None = None,
    timeout: int = 30000,
    mode: str = "auto",
    after_id: int | None = None,
    poll_interval_ms: int = 100,
) -> dict:
    """Wait for an element, a captured network request, or a navigation.

    Args:
        selector: CSS selector to wait for.
        url_pattern: URL substring (or shell-style glob when it contains
            ``*``) used by request/navigation modes.
        timeout: Max wait in milliseconds.
        mode: Which condition ``url_pattern`` means.
            "auto" (default) matches a captured request when network capture is
            already running, otherwise falls back to navigation.
            "request" only matches captured requests and reports a clear hint
            when nothing arrives, so "the request never fired" is not confused
            with "the page did not navigate".
            "navigation" keeps the previous behaviour (page.wait_for_url).
        after_id: Optional request id; only requests with a larger id match, so
            an already-captured request cannot satisfy a later wait.
        poll_interval_ms: Polling interval for request mode.

    Returns:
        dict with ``status`` plus ``mode``; request mode also returns the
        matched request summary (``id``/``url``/``method``/``status``/``ms``).
    """
    try:
        if mode not in ("auto", "request", "navigation"):
            return {"error": f"invalid mode: {mode}. Use auto/request/navigation"}
        if timeout < 0:
            return {"error": f"timeout must be >= 0, got {timeout}"}
        if after_id is not None and after_id < 0:
            return {"error": f"after_id must be >= 0, got {after_id}"}
        if selector and url_pattern:
            return {"error": "Provide either selector or url_pattern, not both"}
        page = await browser_manager.get_active_page()
        if selector:
            await page.wait_for_selector(selector, timeout=timeout)
            return {"status": "found", "mode": "selector", "selector": selector}
        if not url_pattern:
            return {"error": "Provide either selector or url_pattern"}

        loop = asyncio.get_running_loop()
        interval = max(int(poll_interval_ms), 10) / 1000.0
        capturing_live = bool(getattr(browser_manager, "_capturing", False))

        async def _poll_captured_request() -> dict | None:
            deadline = loop.time() + (timeout / 1000.0)
            while True:
                match = find_captured_request(
                    list(getattr(browser_manager, "_network_requests", []) or []),
                    url_pattern,
                    after_id=after_id,
                    require_settled=True,
                )
                if match is not None:
                    return match
                if loop.time() >= deadline:
                    return None
                await asyncio.sleep(min(interval, max(0.005, deadline - loop.time())))

        if mode == "request":
            match = await _poll_captured_request()
            if match is not None:
                return {
                    "status": "matched",
                    "mode": "request",
                    "url_pattern": url_pattern,
                    "request": _request_summary(match),
                }
            return {
                "error": f"Timeout {timeout}ms exceeded waiting for captured request matching {url_pattern!r}",
                "status": "timeout",
                "mode": "request",
                "url_pattern": url_pattern,
                "capture_active": capturing_live,
                "hint": (
                    "No captured request matched. Check that network_capture(action='start') "
                    "is running, reproduce the action that should trigger the request, and use "
                    "list_network_requests to confirm the URL. Pass mode='navigation' if you "
                    "really meant to wait for a page navigation."
                ),
            }

        if mode == "auto" and capturing_live:
            req_task = asyncio.create_task(_poll_captured_request())
            nav_task = asyncio.create_task(page.wait_for_url(url_pattern, timeout=timeout))
            done, pending = await asyncio.wait(
                {req_task, nav_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if nav_task in done and nav_task.exception() is None:
                req_task.cancel()
                await asyncio.gather(req_task, return_exceptions=True)
                return {"status": "matched", "mode": "navigation", "url_pattern": url_pattern}
            if req_task in done:
                match = req_task.result()
                if match is not None:
                    nav_task.cancel()
                    await asyncio.gather(nav_task, return_exceptions=True)
                    return {
                        "status": "matched",
                        "mode": "request",
                        "url_pattern": url_pattern,
                        "request": _request_summary(match),
                    }
                # Request polling reached deadline; wait for remaining navigation task or propagate its error
                await nav_task
                return {"status": "matched", "mode": "navigation", "url_pattern": url_pattern}
            # nav_task failed early while req_task is still polling within the shared timeout
            match = await req_task
            if match is not None:
                return {
                    "status": "matched",
                    "mode": "request",
                    "url_pattern": url_pattern,
                    "request": _request_summary(match),
                }
            raise nav_task.exception()  # type: ignore[misc]

        await page.wait_for_url(url_pattern, timeout=timeout)
        return {"status": "matched", "mode": "navigation", "url_pattern": url_pattern}
    except Exception as e:
        return {"error": str(e)}


def _request_summary(entry: dict) -> dict:
    """Stable subset of a captured request for tool responses."""
    body = entry.get("response_body")
    body_bytes = entry.get("response_body_bytes")
    if body_bytes is None and isinstance(body, str):
        body_bytes = len(body.encode("utf-8", "replace"))
    url_meta = url_preview_fields(entry.get("url"))
    summary: dict = {
        "id": entry.get("id"),
        **url_meta,
        "method": entry.get("method"),
        "status": entry.get("status"),
        "ms": entry.get("ms") if "ms" in entry else entry.get("duration"),
        "type": entry.get("type") if "type" in entry else entry.get("resource_type"),
        "size": entry.get("size") if "size" in entry else (len(body) if isinstance(body, str) else 0),
        "size_unit": entry.get("size_unit", "characters"),
        "body_bytes": body_bytes,
        "has_body": entry.get("has_body") if "has_body" in entry else (body is not None),
        "body_state": entry.get("body_state"),
        "body_truncated": bool(entry.get("response_body_capture_truncated", False)),
        "state": entry.get("state"),
    }
    if entry.get("failure") is not None:
        summary["failure"] = entry.get("failure")
    return {k: v for k, v in summary.items() if v is not None or k in ("status", "ms")}


def find_captured_request(
    entries: list[dict],
    pattern: str,
    *,
    after_id: int | None = None,
    require_settled: bool = False,
) -> dict | None:
    """Return the first captured entry matching ``pattern``.

    ``pattern`` is a substring match, or a shell-style glob when it contains
    ``*`` or ``?``. Entries are scanned oldest-first so repeated waits see new
    requests; when ``require_settled`` is true, in-flight entries with
    ``state == 'pending'`` or ``body_state == 'pending'`` are skipped until
    their response/body settles.
    """
    from ..debugger_rdp_tools import glob_match

    is_glob = "*" in pattern or "?" in pattern
    for entry in entries:
        if require_settled and (
            entry.get("state") == "pending" or entry.get("body_state") == "pending"
        ):
            continue
        url = str(entry.get("url", ""))
        if after_id is not None:
            rid = entry.get("id")
            if not isinstance(rid, int) or rid <= after_id:
                continue
        if (glob_match(pattern, url) if is_glob else pattern in url):
            return entry
    return None



@mcp.tool()
async def get_page_info() -> dict:
    """Get page metadata plus a zero-based frame list for targeted tools."""
    try:
        page = await browser_manager.get_active_page()
        viewport = page.viewport_size or {}
        return {
            "url": page.url, "title": await page.title(),
            "viewport_width": viewport.get("width"),
            "viewport_height": viewport.get("height"),
            "frames": list_frame_metadata(page),
        }
    except Exception as e:
        return {"error": str(e)}


async def _reset_browser_state_impl(
    clear_persistent_hooks: bool = True,
    clear_network_capture: bool = True,
    clear_active_routes: bool = True,
    stop_engine_trace: bool = True,
    clear_cookies: bool = False,
    clear_storage: bool = False,
) -> dict:
    """Reset MCP-side browser residual state without closing the browser.

    Args:
        clear_persistent_hooks: Remove all persistent init scripts.
        clear_network_capture: Clear network request buffer and stop captures.
        clear_active_routes: Clear instrumentation routes.
        stop_engine_trace: Stop only this launch's native PropertyTracer session.
        clear_cookies: ALSO clear browser cookies (destructive; default False).
        clear_storage: ALSO clear localStorage/sessionStorage (default False).
    """
    from typing import Any
    result: dict[str, Any] = {"status": "reset"}
    try:
        if clear_persistent_hooks:
            try:
                from .hooking import remove_hooks
                r = await remove_hooks(keep_persistent=False)
                result["hooks_removed"] = r
            except Exception as e:
                result["hooks_remove_error"] = str(e)
        if clear_network_capture:
            count = len(browser_manager._network_requests)
            browser_manager.clear_network_capture()
            browser_manager._capturing = False
            browser_manager._capture_body = False
            result["network_requests_cleared"] = count
        if clear_active_routes:
            try:
                from .instrumentation import (
                    _active_routes,
                    _source_site_registry,
                    _stop,
                )
                count = len(_active_routes)
                site_count = len(_source_site_registry)
                await _stop(None)
                _source_site_registry.clear()
                route_handlers = getattr(browser_manager, "_route_handlers", None)
                intercept_patterns = list(route_handlers.keys()) if isinstance(route_handlers, dict) else []
                if isinstance(route_handlers, dict):
                    route_handlers.clear()
                select_fn = getattr(browser_manager, "_select_usable_page", None)
                active_page = select_fn() if callable(select_fn) else None
                if active_page is not None and callable(getattr(active_page, "unroute", None)):
                    for pat in intercept_patterns:
                        try:
                            await active_page.unroute(pat)
                        except Exception:
                            pass
                result["instrumentation_routes_cleared"] = count
                result["intercept_routes_cleared"] = len(intercept_patterns)
                result["source_sites_cleared"] = site_count
            except Exception as e:
                result["instrumentation_clear_error"] = str(e)
        if stop_engine_trace:
            try:
                from ..property_trace import set_trace_state

                trace_base = getattr(browser_manager, "_trace_base_dir", None)
                if trace_base:
                    transition = await set_trace_state(
                        "off",
                        trace_base,
                        features=(browser_manager._runtime_browser or {}).get(
                            "property_trace_features", []
                        ),
                    )
                    result["engine_trace_processes_stopped"] = transition.get(
                        "count", 0
                    )
                    result["engine_trace_acknowledged"] = transition.get(
                        "acknowledged", False
                    )
                    if transition.get("error"):
                        result["engine_trace_stop_error"] = transition["error"]
                    browser_manager._trace_started_at = None
                else:
                    result["engine_trace_processes_stopped"] = 0
            except Exception as e:
                result["engine_trace_stop_error"] = str(e)
        if clear_cookies:
            try:
                ctx = browser_manager.contexts.get("default")
                if ctx:
                    await ctx.clear_cookies()
                    result["cookies_cleared"] = True
            except Exception as e:
                result["cookies_clear_error"] = str(e)
        if clear_storage:
            try:
                page = await browser_manager.get_active_page()
                await page.evaluate(
                    "() => { try { localStorage.clear(); } catch(e) {} "
                    "try { sessionStorage.clear(); } catch(e) {} }"
                )
                result["storage_cleared"] = True
            except Exception as e:
                result["storage_clear_error"] = str(e)
        return result
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def reset_browser_state(
    clear_persistent_hooks: bool = True,
    clear_network_capture: bool = True,
    clear_active_routes: bool = True,
    stop_engine_trace: bool = True,
    clear_cookies: bool = False,
    clear_storage: bool = False,
) -> dict:
    """Reset browser residual state after serializing trace transitions."""
    async with browser_manager._trace_action_lock:
        return await _reset_browser_state_impl(
            clear_persistent_hooks=clear_persistent_hooks,
            clear_network_capture=clear_network_capture,
            clear_active_routes=clear_active_routes,
            stop_engine_trace=stop_engine_trace,
            clear_cookies=clear_cookies,
            clear_storage=clear_storage,
        )
