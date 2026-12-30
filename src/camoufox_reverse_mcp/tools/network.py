from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

from ..utils.domains import domain_matches
from ..utils.evidence import (
    URL_PREVIEW_CHARS,
    normalize_url_text,
    preview as _preview_evidence,
    resolve_output_path,
    sanitize_surrogates,
    url_preview_fields,
    write_text_evidence,
)

from ..server import mcp, browser_manager
from ..utils.worlds import evaluate_in_world


MAX_QUERY_PARAM_KEYS = 100
_QUERY_SUMMARY_SCHEMES = frozenset({"", "http", "https", "ws", "wss"})


def _query_param_summary(raw_url: str) -> tuple[dict[str, str], dict[str, int]]:
    """Split an HTTP/WS request URL's query into keys with preview-capped values.

    Normal parameter keys stay intact even when the URL exceeds the 200-char
    preview budget; pathological keyless blobs (``?30KB_payload``) and non-HTTP
    schemes (``data:``, ``blob:``, ``javascript:``) are bounded so a single row
    can never dump multi-kilobyte payloads into ``list_network_requests``.

    Duplicate keys keep the last value (matching most server-side parsers) and
    the repeat count is reported separately, so ``fp=1&fp=2`` is visibly
    repeated instead of silently collapsed.
    """
    try:
        # Normalise first: a lone surrogate in the raw URL would otherwise reach
        # the parsed values and break a caller's json.dumps/encode later.
        raw_url = normalize_url_text(raw_url)
        parts = urlsplit(raw_url)
        if parts.scheme.lower() not in _QUERY_SUMMARY_SCHEMES or not parts.query:
            return {}, {}
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except Exception:
        return {}, {}
    params: dict[str, str] = {}
    counts: dict[str, int] = {}
    for raw_key, value in pairs:
        key = (
            raw_key[:URL_PREVIEW_CHARS] + "…"
            if len(raw_key) > URL_PREVIEW_CHARS
            else raw_key
        )
        if key not in params and len(params) >= MAX_QUERY_PARAM_KEYS:
            continue
        counts[key] = counts.get(key, 0) + 1
        params[key] = (
            value[:URL_PREVIEW_CHARS] + "…" if len(value) > URL_PREVIEW_CHARS else value
        )
    multi = {key: count for key, count in counts.items() if count > 1}
    return params, multi


def _session_epoch() -> int:
    """Current browser session epoch (0 before the first successful launch)."""
    return int(getattr(browser_manager, "session_epoch", 0) or 0)


@mcp.tool()
async def network_capture(
    action: str,
    url_pattern: str = "**/*",
    capture_body: bool = False,
    max_body_size: int = 200000,
    wait_timeout_ms: int = 0,
) -> dict:
    """Unified network capture control (v0.9.0).

    Replaces start_network_capture / stop_network_capture.

    Args:
        action:
          "start"  — begin capturing network events
          "stop"   — stop capturing (buffer retained)
          "clear"  — clear the capture buffer
          "status" — return current capture state
        url_pattern: Glob pattern for "start" (default "**/*" captures all).
        capture_body: For "start" only; capture response bodies (more memory).
        max_body_size: For start; retained characters per response, 0..2000000.
            Playwright still reads the complete response before truncation.
        wait_timeout_ms: For stop; wait up to 30000ms for captured responses.
            New requests stop immediately; unfinished work is reported, not replayed.
            Clear cancels pending work; IDs remain monotonic until browser close.

    Returns:
        dict with action result + current status snapshot.
    """
    if not 0 <= wait_timeout_ms <= 30000:
        return {"error": "wait_timeout_ms must be between 0 and 30000"}
    if action == "start":
        if not 0 <= max_body_size <= 2_000_000:
            return {"error": "max_body_size must be between 0 and 2000000"}
        browser_manager._capture_body_limit = max_body_size
        browser_manager._capturing = True
        browser_manager._capture_pattern = url_pattern
        browser_manager._capture_body = capture_body
        return {"status": "capturing", "pattern": url_pattern,
                "capture_body": capture_body}
    elif action == "stop":
        browser_manager._capturing = False
        deadline = asyncio.get_running_loop().time() + wait_timeout_ms / 1000
        while (browser_manager._request_entries or browser_manager._capture_tasks):
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.02, remaining))
        return {"status": "stopped",
                "total_requests": len(browser_manager._network_requests),
                **browser_manager.capture_status()}
    elif action == "clear":
        count = browser_manager.clear_network_capture()
        return {"status": "cleared", "cleared_count": count}
    elif action == "status":
        return browser_manager.capture_status()
    else:
        return {"error": f"unknown action: {action}. Use start/stop/clear/status"}


@mcp.tool()
async def list_network_requests(
    url_filter: str | None = None,
    url_contains_domain: str | None = None,
    method: str | None = None,
    resource_type: str | None = None,
    status_code: int | None = None,
    limit: int | None = None,
    after_id: int | None = None,
    full_url: bool = False,
) -> list[dict]:
    """List captured network requests with optional filters.

    Args:
        url_filter: Substring filter for request URLs.
        url_contains_domain: Host/subdomain boundary filter (e.g. "example.com").
        method: HTTP method filter (e.g. "GET", "POST").
        resource_type: Resource type filter (e.g. "xhr", "fetch", "script", "document").
        status_code: HTTP status code filter.
        limit: Optional page size (1..2000); omitted preserves the full list.
        after_id: Return IDs greater than this cursor, in capture order.
            Check network_capture(status).dropped_requests for lost history.
        full_url: Return the complete ``url`` instead of the preview
            (``url_truncated`` is then False). Costs tokens on long signed URLs.

    Returns:
        List of request summaries. Legacy size is retained body characters;
        size_unit is characters and body_bytes is the retained decoded entity
        byte count when encoding is known. Not compressed wire bytes.

        ``url`` is a preview capped at URL_PREVIEW_CHARS (200). When it is cut,
        the value ends with "…" and ``url_truncated`` is True while
        ``url_length`` reports the real length. Never read a query parameter,
        signature or token out of a truncated preview: read ``query_params``
        (below), or call get_network_request(request_id=...) for the complete URL.

        ``query_params`` (dict[str, str]) is the parsed query of the request
        URL, so parameter triage no longer needs the full URL: every key is
        complete even when ``url`` is cut, and values keep the same
        URL_PREVIEW_CHARS budget with a trailing "…" when shortened. A URL
        without a query yields ``{}`` (never None). Inspect keys here, then ask
        for the exact value with get_network_request().

        ``query_param_multi`` (dict[str, int]) reports only keys that appear
        more than once (e.g. ``{"fp": 2}``); ``query_params`` keeps the last
        value for those keys. Empty dict when no key repeats.

        ``session_epoch`` (int) appears on every summary and is the browser
        session the entry belongs to: evidence from different epochs must not
        be mixed (ids and buffers are reset by relaunch). Entries inside one
        response always carry the same value.
    """
    try:
        if limit is not None and not 1 <= limit <= 2000:
            return [{"error": "limit must be between 1 and 2000"}]
        if after_id is not None and after_id < 0:
            return [{"error": "after_id must be non-negative"}]
        reqs = list(browser_manager._network_requests)
        if after_id is not None:
            reqs = [r for r in reqs if r["id"] > after_id]
        if url_filter:
            reqs = [r for r in reqs if url_filter in normalize_url_text(r.get("url"))]
        if url_contains_domain:
            reqs = [
                r for r in reqs
                if domain_matches(urlsplit(normalize_url_text(r.get("url"))).hostname or "", url_contains_domain)
            ]
        if method:
            reqs = [r for r in reqs if str(r.get("method") or "").upper() == method.upper()]
        if resource_type:
            reqs = [r for r in reqs if r.get("resource_type") == resource_type]
        if status_code is not None:
            reqs = [r for r in reqs if r.get("status") == status_code]

        if limit is not None:
            reqs = reqs[:limit]
        epoch = _session_epoch()
        summaries = []
        for r in reqs:
            body_size = len(r["response_body"]) if r.get("response_body") else 0
            url_meta = url_preview_fields(r.get("url"), limit=URL_PREVIEW_CHARS, full_url=full_url)
            query_params, query_param_multi = _query_param_summary(r.get("url"))
            summaries.append({
                "id": r.get("id"),
                **url_meta,
                "query_params": query_params,
                "query_param_multi": query_param_multi,
                "method": r.get("method"),
                "status": r.get("status"), "type": r.get("resource_type"),
                "ms": r.get("duration"), "size": body_size,
                "size_unit": "characters",
                "body_bytes": (len(r["response_body"].encode(r["response_body_encoding"]))
                               if r.get("response_body") is not None and r.get("response_body_encoding") in ("utf-8", "latin-1") else None),
                "has_body": r.get("response_body") is not None,
                "state": r.get("state"), "body_state": r.get("body_state"),
                "failure": r.get("failure"),
                "body_truncated": r.get("response_body_capture_truncated", False),
                "session_epoch": epoch,
            })
        return summaries
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
async def get_network_request(
    request_id: int,
    include_body: bool = False,
    include_headers: bool = True,
    max_body_size: int = 5000,
) -> dict:
    """Get full details of a specific captured network request.

    Args:
        request_id: The ID of the request (from list_network_requests).
        include_body: Include response body (default False).
        include_headers: Include request/response headers (default True).
        max_body_size: Max chars of body when include_body=True. Pass -1 for unlimited.

    Returns:
        dict with request and response details.

        ``session_epoch`` (int) is the browser session this entry belongs to.
        Evidence from different epochs must not be mixed: a relaunch resets ids
        and buffers, so an id read in an earlier epoch may not resolve later.
    """
    try:
        for r in browser_manager._network_requests:
            if r["id"] == request_id:
                result = dict(r)
                result["response_body_size_unit"] = "characters"
                result["session_epoch"] = _session_epoch()
                if not include_body:
                    body = result.pop("response_body", None)
                    result["response_body_available"] = body is not None
                    if body:
                        result["response_body_size"] = len(body)
                else:
                    body = result.get("response_body")
                    if body is not None:
                        capture_truncated = bool(r.get("response_body_capture_truncated",
                                                       r.get("response_body_truncated", False)))
                        return_truncated = max_body_size >= 0 and len(body) > max_body_size
                        returned = body[:max_body_size] if return_truncated else body
                        result.update(
                            response_body=returned,
                            response_body_truncated=capture_truncated or return_truncated,
                            response_body_capture_truncated=capture_truncated,
                            response_body_return_truncated=return_truncated,
                            response_body_original_size=r.get("response_body_total_size", len(body)),
                            response_body_stored_size=len(body),
                            response_body_size_returned=len(returned),
                        )
                if not include_headers:
                    result.pop("request_headers", None)
                    result.pop("response_headers", None)
                return result
        return {"error": f"Request ID {request_id} not found",
                "session_epoch": _session_epoch()}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def extract_script(
    request_id: int | None = None,
    body: str | None = None,
    json_path: str = "data.data",
    output_file: str | None = None,
    overwrite: bool = False,
    allow_partial: bool = False,
    preview_chars: int = 120,
    max_inline_chars: int = 20000,
) -> dict:
    """Pull a script string out of a captured response and (optionally) save it.

    Use this for SDK code that reaches the page through ``fetch`` + ``eval``
    instead of a ``<script src>`` tag: such code has no script resource, so
    source search cannot see it and route rewriting cannot reach it. Extract it
    here, patch it locally, then serve the patched file back with
    ``intercept_request(action="mock", mock_response={"body_file": ...})``.

    Args:
        request_id: Captured request to read ``response_body`` from. Requires the
            body to have been captured (network_capture(capture_body=True)).
        body: Raw response text to use instead of a captured request (mutually
            exclusive with request_id).
        json_path: Dotted/bracketed JSON path to the script string, e.g. ``data.data``
            or ``items[0].script``. Pass an empty string when the body itself is
            the script.
        output_file: Write the extracted script here (UTF-8, regular file only).
        overwrite: Allow replacing an existing output_file.
        allow_partial: Allow extracting from a response body truncated by
            ``network_capture(max_body_size=...)`` (default False).
        preview_chars: Preview length in the response (never the whole script).
        max_inline_chars: Refuse to inline a script larger than this; ask for
            output_file instead.

    Returns:
        dict with ``chars``, ``sha256``, ``preview``, ``partial``, and, when written,
        ``output`` = {path, bytes, sha256, encoding, chars}.
    """
    from ..utils.payload import PayloadExtractError, extract_json_path, looks_like_script

    try:
        if request_id is not None and body is not None:
            return {"error": "Pass either request_id or body, not both"}
        if request_id is None and body is None:
            return {"error": "Provide request_id or body"}
        if output_file is not None:
            resolve_output_path(output_file, overwrite=overwrite, create_parents=False)

        partial = False
        if body is None:
            entry = next((r for r in browser_manager._network_requests
                          if r.get("id") == request_id), None)
            if entry is None:
                return {"error": f"Request ID {request_id} not found in the capture buffer"}
            body = entry.get("response_body")
            body_state = entry.get("body_state")
            if body is None:
                hint = (
                    "Response body is still arriving; wait for the request to settle before extracting."
                    if body_state == "pending"
                    else "Restart capture with network_capture(action='start', capture_body=True), "
                    "reproduce the request, then retry."
                )
                return {
                    "error": f"Request {request_id} has no captured response body",
                    "body_state": body_state,
                    "hint": hint,
                }
            partial = bool(
                entry.get("response_body_capture_truncated", entry.get("response_body_truncated", False))
            )
            if partial and not allow_partial:
                return {
                    "error": f"Request {request_id} response body is truncated ({len(body)} chars captured)",
                    "partial": True,
                    "stored_chars": len(body),
                    "original_chars": entry.get("response_body_total_size"),
                    "hint": "Increase network_capture(max_body_size=...) and recapture, or pass allow_partial=True.",
                }
        if not isinstance(body, str):
            return {"error": f"body must be text, got {type(body).__name__}"}

        try:
            raw_script = (
                await asyncio.to_thread(extract_json_path, body, json_path)
                if json_path
                else body
            )
        except PayloadExtractError as exc:
            return {
                "error": str(exc),
                "hint": "Check the JSON path with get_network_request(include_body=True); "
                        "pass json_path='' when the body is already the script.",
            }
        if not raw_script.strip():
            return {"error": "extracted script is empty"}

        script, surrogates_replaced = sanitize_surrogates(raw_script)
        clamped_preview = max(0, int(preview_chars))
        warnings: list[str] = []
        if surrogates_replaced > 0:
            warnings.append(
                f"Replaced {surrogates_replaced} lone UTF-16 surrogate code unit(s) with U+FFFD for UTF-8 safety."
            )
        if not looks_like_script(script):
            warnings.append(
                "Extracted text does not start with common JS syntax tokens; verify json_path if this is unexpected."
            )

        encoded_bytes = script.encode("utf-8")
        result: dict[str, object] = {
            "chars": len(script),
            "sha256": hashlib.sha256(encoded_bytes).hexdigest(),
            "preview": _preview_evidence(script, clamped_preview) if clamped_preview > 0 else "",
            "json_path": json_path,
            "partial": partial,
        }
        if warnings:
            result["warnings"] = warnings
        if output_file is not None:
            target = await asyncio.to_thread(
                write_text_evidence, output_file, script, overwrite=overwrite
            )
            result["output"] = target
            return result
        if len(script) > max_inline_chars:
            result["error"] = (
                f"script is {len(script)} chars (> max_inline_chars={max_inline_chars}); "
                "pass output_file to save it instead of inlining"
            )
            return result
        result["script"] = script
        return result
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def get_request_initiator(request_id: int) -> dict:
    """Get the JS call stack that initiated a network request.

    Returns a URL-matched hook stack as an investigation lead, not exact request attribution.
    Repeated/concurrent URLs can match a different invocation; corroborate with captured inputs.
    Requires inject_hook_preset("xhr"/"fetch") BEFORE navigating.

    KNOWN LIMITATIONS (v0.8.1+):
      1. For requests modified by an interceptor registered BEFORE MCP's
         hooks (e.g. SDKs loaded via sync <script>), the initiator will be
         the interceptor's call, not the original business code.
         Workaround: use instrumentation(action='reload').
      2. For fetch on Firefox, Playwright-native initiator is often null.
         Requires inject_hook_preset('fetch', persistent=True).

    Args:
        request_id: The ID of the request.

    Returns:
        dict with url, initiator_stack, source, diagnostics and match_confidence.
        match_confidence is heuristic or unavailable; it never asserts exact identity.
    """
    try:
        target_entry = None
        for r in browser_manager._network_requests:
            if r["id"] == request_id:
                target_entry = r
                break
        if target_entry is None:
            return {"error": f"Request ID {request_id} not found"}

        page = await browser_manager.get_active_page()
        req_url = target_entry["url"]
        escaped_url = json.dumps(req_url)

        # The xhr/fetch presets log in the page main world (v1.10.0).
        result, _, _ = await evaluate_in_world(page, f"""() => {{
            const reqUrl = {escaped_url};
            function searchLogs(logs, type) {{
                if (!logs || !logs.length) return null;
                for (let i = logs.length - 1; i >= 0; i--) {{
                    const log = logs[i];
                    const logUrl = log.url || '';
                    if (!logUrl) continue;
                    if (reqUrl === logUrl || reqUrl.includes(logUrl) || logUrl.includes(reqUrl)) {{
                        return {{
                            url: logUrl, stack: log.stack || null, type: type,
                            method: log.method, headers: log.headers,
                            body: log.body ? String(log.body).substring(0, 2000) : null,
                            timestamp: log.timestamp
                        }};
                    }}
                    try {{
                        const u1 = new URL(reqUrl, location.origin);
                        const u2 = new URL(logUrl, location.origin);
                        if (u1.pathname === u2.pathname && u1.host === u2.host) {{
                            return {{
                                url: logUrl, stack: log.stack || null, type: type,
                                method: log.method, headers: log.headers,
                                body: log.body ? String(log.body).substring(0, 2000) : null,
                                timestamp: log.timestamp
                            }};
                        }}
                    }} catch(e) {{}}
                }}
                return null;
            }}
            const xhrResult = searchLogs(window.__mcp_xhr_log, 'xhr');
            if (xhrResult) return xhrResult;
            const fetchResult = searchLogs(window.__mcp_fetch_log, 'fetch');
            if (fetchResult) return fetchResult;
            const fetchInitLog = window.__mcp_fetch_initiator_log || [];
            for (let i = fetchInitLog.length - 1; i >= 0; i--) {{
                const entry = fetchInitLog[i];
                const logUrl = entry.url || '';
                if (!logUrl) continue;
                if (reqUrl === logUrl || reqUrl.includes(logUrl) || logUrl.includes(reqUrl)) {{
                    return {{ url: logUrl, stack: entry.stack || null, type: 'fetch_hook',
                              method: entry.method, timestamp: entry.ts }};
                }}
                try {{
                    const u1 = new URL(reqUrl, location.origin);
                    const u2 = new URL(logUrl, location.origin);
                    if (u1.pathname === u2.pathname && u1.host === u2.host) {{
                        return {{ url: logUrl, stack: entry.stack || null, type: 'fetch_hook',
                                  method: entry.method, timestamp: entry.ts }};
                    }}
                }} catch(e) {{}}
            }}
            return {{
                url: reqUrl, stack: null, type: 'unknown',
                diagnostics: {{
                    xhr_hook_active: !!window.__mcp_xhr_hooked,
                    fetch_hook_active: !!window.__mcp_fetch_hooked,
                    hint: !window.__mcp_xhr_hooked && !window.__mcp_fetch_hooked
                        ? 'No hooks detected. Call inject_hook_preset("xhr"/"fetch") BEFORE navigating.'
                        : 'Hooks active but no matching URL found in logs.'
                }}
            }};
        }}""", "main")

        source = result.get("type", "unknown")
        return {
            "url": result.get("url"),
            "initiator_stack": result.get("stack"),
            "initiator_type": source,
            "match_confidence": "heuristic" if result.get("stack") else "unavailable",
            "matching_basis": "hook_log_url",
            "evidence_warning": "URL-based hook matching is not exact request attribution; corroborate repeated/concurrent requests with independent input evidence.",
            "source": source,
            "method": result.get("method"),
            "request_headers": result.get("headers"),
            "request_body": result.get("body"),
            "diagnostics": result.get("diagnostics"),
            "diagnostic": (
                {
                    "likely_causes": [
                        "hook registered after SDK (try instrumentation reload)",
                        "request made inside a sync-loaded SDK interceptor",
                        "fetch_hook.js not injected",
                    ],
                    "recommended_action": "Use instrumentation(action='reload') or inject hooks before navigate.",
                }
                if source in ("unknown", None) else None
            ),
        }
    except Exception as e:
        return {"error": str(e)}


MAX_MOCK_BODY_BYTES = 10 * 1024 * 1024

_MOCK_CONTENT_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".cjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def resolve_mock_body_file(value) -> tuple[Path | None, str | None]:
    """Resolve and confine `mock_response.body_file`; relative paths use the server workdir."""
    from ..utils.evidence import _canonicalize_and_confine

    if not isinstance(value, str) or not value.strip():
        return None, "mock_response.body_file must be a non-empty path string"
    try:
        canonical, _ = _canonicalize_and_confine(value, label="mock_response.body_file")
    except (ValueError, OSError) as exc:
        return None, str(exc)
    return canonical, None


def read_mock_body_file(path: Path, max_bytes: int | None = None) -> tuple[str | None, str | None]:
    """Read a regular UTF-8 mock body file within `max_bytes`; return `(text, error)`."""
    import os
    import stat
    from ..utils.evidence import _canonicalize_and_confine

    limit = MAX_MOCK_BODY_BYTES if max_bytes is None else max_bytes
    try:
        try:
            canonical, _ = _canonicalize_and_confine(str(path), label="mock_response.body_file")
        except (ValueError, OSError) as exc:
            return None, str(exc)
        if canonical.is_dir():
            # Windows raises PermissionError on os.open() for a directory; check first.
            return None, f"mock_response.body_file is a directory: {canonical}"
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        fd = os.open(canonical, flags)
        try:
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode):
                return None, f"mock_response.body_file is a directory: {path}"
            if not stat.S_ISREG(st.st_mode):
                return None, f"mock_response.body_file must be a regular file: {path}"
            if st.st_size > limit:
                return None, (f"mock_response.body_file exceeds {limit} bytes "
                              f"({st.st_size} bytes): {path}")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, min(65536, limit - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    return None, (f"mock_response.body_file exceeds {limit} bytes: {path}")
                chunks.append(chunk)
            raw = b"".join(chunks)
        finally:
            os.close(fd)
        return raw.decode("utf-8"), None
    except FileNotFoundError:
        return None, (f"mock_response.body_file not found: {path} "
                      f"(relative paths resolve against the server working directory {Path.cwd()})")
    except IsADirectoryError:
        return None, f"mock_response.body_file is a directory: {path}"
    except UnicodeDecodeError as exc:
        return None, f"mock_response.body_file is not valid UTF-8: {path}: {exc}"
    except OSError as exc:
        return None, f"mock_response.body_file could not be read: {path}: {exc}"


def _mock_headers(resp: dict, body_file: Path | None) -> tuple[dict | None, str | None]:
    """Explicit headers win; a body_file without headers gets a suffix-based type."""
    headers = resp.get("headers")
    if headers is not None:
        if not isinstance(headers, dict):
            return None, "mock_response.headers must be an object mapping header names to strings"
        return {str(k): str(v) for k, v in headers.items()}, None
    if body_file is not None:
        return {"content-type": _MOCK_CONTENT_TYPES.get(body_file.suffix.lower(),
                                                        "application/octet-stream")}, None
    return {"content-type": "application/json"}, None


def _mock_status(resp: dict) -> tuple[int | None, str | None]:
    raw_status = resp.get("status", 200)
    if isinstance(raw_status, bool):
        return None, "mock_response.status must be an HTTP status integer (100..599)"
    try:
        code = int(raw_status)
    except (TypeError, ValueError):
        return None, f"mock_response.status must be an HTTP status integer (100..599), got {raw_status!r}"
    if not (100 <= code <= 599):
        return None, f"mock_response.status out of range (100..599): {code}"
    return code, None


@mcp.tool()
async def intercept_request(
    url_pattern: str,
    action: str = "log",
    modify_headers: dict | None = None,
    modify_body: str | None = None,
    mock_response: dict | None = None,
) -> dict:
    """Intercept network requests matching a pattern.

    Args:
        url_pattern: URL glob pattern (e.g. "**/api/login*").
        action: "log", "block", "modify", "mock", or "stop" (unroute).
        modify_headers: Headers to add/override (action="modify").
        modify_body: Request body replacement (action="modify").
        mock_response: Dict for action="mock": "status", "headers", and at most
            one body source —
            "body" (inline text) or "body_file" (regular UTF-8 file up to 10 MiB;
            relative paths resolve against the server working directory). Passing
            both is an error. The file is re-read on every request in a worker
            thread, so editing a patched script and reloading the page picks up
            changes immediately; a missing or unreadable file returns a readable
            error from the tool call (and aborts that request during serving).
            When "headers" is omitted, body_file infers the content type from its
            suffix (.js/.json/.html/.css/...).
            Security note: fulfilled responses are readable by scripts in the
            matching page/origin — only point `body_file` at intended mock or
            instrumented assets, never at credentials or private local files.

    Returns:
        dict with the interception status; for action="mock" with body_file it
        also reports the resolved absolute path and its current byte size.
    """
    try:
        if action not in ("log", "block", "modify", "mock", "stop"):
            return {"error": f"unknown action {action!r}; expected log/block/modify/mock/stop"}
        page = await browser_manager.get_active_page()

        route_handlers = getattr(browser_manager, "_route_handlers", None)
        if action == "stop":
            if url_pattern:
                if isinstance(route_handlers, dict):
                    route_handlers.pop(url_pattern, None)
                await page.unroute(url_pattern)
                return {"status": "stopped", "pattern": url_pattern}
            else:
                patterns = list(route_handlers.keys()) if isinstance(route_handlers, dict) else []
                if isinstance(route_handlers, dict):
                    route_handlers.clear()
                for pat in patterns:
                    try:
                        await page.unroute(pat)
                    except Exception:
                        pass
                await page.unroute("**/*")
                return {"status": "stopped_all"}

        if mock_response is not None and not isinstance(mock_response, dict):
            return {"error": "mock_response must be an object", "pattern": url_pattern}
        resp = dict(mock_response or {})
        body_file: Path | None = None
        body_file_bytes: int | None = None
        mock_status_code: int = 200
        resolved_headers: dict = {"content-type": "application/json"}
        if action == "mock":
            status_val, status_err = _mock_status(resp)
            if status_err:
                return {"error": status_err, "pattern": url_pattern}
            mock_status_code = status_val
            inline_body = resp.get("body")
            has_body_file = "body_file" in resp and resp["body_file"] is not None
            if inline_body is not None and has_body_file:
                return {"error": "mock_response: pass exactly one of body or body_file",
                        "pattern": url_pattern}
            if has_body_file:
                body_file, problem = resolve_mock_body_file(resp["body_file"])
                if problem:
                    return {"error": problem, "pattern": url_pattern}
                text, problem = await asyncio.to_thread(read_mock_body_file, body_file)
                if problem:
                    return {"error": problem, "body_file": str(body_file),
                            "pattern": url_pattern}
                body_file_bytes = len(text.encode("utf-8"))
            elif inline_body is not None and not isinstance(inline_body, str):
                return {"error": "mock_response.body must be a string; use body_file "
                                 "for large or on-disk bodies", "pattern": url_pattern}
            hdrs, hdr_err = _mock_headers(resp, body_file)
            if hdr_err:
                return {"error": hdr_err, "pattern": url_pattern}
            resolved_headers = hdrs

        async def handler(route):
            try:
                if action == "log":
                    browser_manager._console_logs.append({
                        "level": "info",
                        "text": f"[INTERCEPT:log] {route.request.method} {route.request.url}",
                        "timestamp": time.time() * 1000, "location": None,
                    })
                    await route.continue_()
                elif action == "block":
                    await route.abort()
                elif action == "modify":
                    overrides = {}
                    if modify_headers:
                        overrides["headers"] = {**dict(route.request.headers), **modify_headers}
                    if modify_body:
                        overrides["post_data"] = modify_body
                    await route.continue_(**overrides)
                elif action == "mock":
                    if body_file is not None:
                        text, problem = await asyncio.to_thread(read_mock_body_file, body_file)
                        if problem:
                            browser_manager._console_logs.append({
                                "level": "error",
                                "text": f"[INTERCEPT:mock] {problem}",
                                "timestamp": time.time() * 1000, "location": None,
                            })
                            await route.abort("failed")
                            return
                        await route.fulfill(
                            status=mock_status_code,
                            headers=resolved_headers,
                            body=text,
                        )
                        return
                    await route.fulfill(
                        status=mock_status_code,
                        headers=resolved_headers,
                        body=resp.get("body", "{}"),
                    )
            except Exception as exc:
                browser_manager._console_logs.append({
                    "level": "error",
                    "text": f"[INTERCEPT:{action}] {type(exc).__name__}: {exc}",
                    "timestamp": time.time() * 1000, "location": None,
                })

        if isinstance(route_handlers, dict) and url_pattern in route_handlers:
            try:
                await page.unroute(url_pattern)
            except Exception:
                pass
        await page.route(url_pattern, handler)
        if isinstance(route_handlers, dict):
            route_handlers[url_pattern] = handler
        result = {"status": "intercepting", "pattern": url_pattern, "action": action}
        if action == "mock":
            result["mock"] = {
                "status": mock_status_code,
                "headers": resolved_headers,
                "body_file": str(body_file) if body_file is not None else None,
                "body_file_bytes": body_file_bytes,
                "inline_body": bool(body_file is None and resp.get("body") is not None),
                "body_reread_per_request": body_file is not None,
            }
        return result
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def export_network_capture(
    save_path: str,
    include_body: bool = False,
    include_sensitive: bool = False,
    url_filter: str | None = None,
) -> dict:
    """Export a versioned JSON snapshot of this manager's retained capture.

    Args:
        save_path: New local JSON path; existing files are never overwritten.
        include_body: Include captured request/response bodies only together
            with include_sensitive=True. Does not fetch or replay requests.
        include_sensitive: Opt in to original headers, query values and bodies.
            Default masks all header/query values, removes URL credentials and
            fragments, and omits bodies. URL paths are retained: this is not full
            anonymization. Keep original captures out of public repositories.
        url_filter: Optional URL substring filter.

    Returns:
        Path, count, redaction mode and capture status including pending/dropped
        work. For a settled snapshot call network_capture(stop, wait_timeout_ms).
    """
    try:
        from ..utils.evidence import resolve_output_path, write_text_evidence

        if include_body and not include_sensitive:
            return {"error": "include_body requires include_sensitive=True"}
        resolve_output_path(save_path, overwrite=False, create_parents=False)
        rows = []
        for entry in browser_manager._network_requests:
            if url_filter and url_filter not in entry["url"]:
                continue
            row = dict(entry)
            if not include_body:
                row.pop("request_post_data", None)
                row.pop("response_body", None)
            if not include_sensitive:
                parts = urlsplit(row["url"])
                row["url"] = urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1],
                    parts.path, urlencode([(key, "[REDACTED]") for key, _ in
                                            parse_qsl(parts.query, keep_blank_values=True)]), ""))
                for field in ("request_headers", "response_headers"):
                    row[field] = {key: "[REDACTED]" for key in (row.get(field) or {})}
                # Transport error strings can contain original URLs.
                for field in ("failure", "headers_error", "body_error", "request_post_data_error"):
                    if row.get(field):
                        row[field] = "[REDACTED]"
            rows.append(row)
        from .. import __version__
        status = browser_manager.capture_status()
        payload = {"schema_version": 1, "mcp_version": __version__,
                   "exported_at": int(time.time() * 1000),
                   "include_sensitive": include_sensitive, "include_body": include_body,
                   "capture": status, "requests": rows}
        if not include_sensitive:
            payload["capture"] = {**status, "pattern": "[REDACTED]"}
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        # Exclusive atomic create prevents overwriting existing files or following symlinks.
        meta = write_text_evidence(
            save_path,
            encoded,
            overwrite=False,
            mode=0o600 if include_sensitive else 0o644,
        )
        return {"status": "exported", "path": meta["path"], "count": len(rows),
                "schema_version": 1, "redacted": not include_sensitive,
                "capture": payload["capture"]}
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
async def compare_network_requests(
    request_ids: list[int],
    include_headers: bool = True,
    include_body: bool = True,
    max_value_chars: int = 200,
    max_fields: int = 100,
) -> dict:
    """Compare 2..10 captured requests without issuing requests or launching a browser.

    Args:
        request_ids: Distinct IDs from list_network_requests in this capture.
        include_headers: Compare available request headers; incompleteness warns.
        include_body: Compare exact request body text plus top-level JSON fields.
        max_value_chars: Preview characters per value (0..2000); digests always
            cover full values in canonical JSON. Each string also includes raw_utf8
            byte length/SHA-256; use that for exact body byte checks. Results may
            contain credentials; keep them private.
        max_fields: Maximum changed rows and constant field names (1..200).

    Returns:
        Changed fields, constant names and completeness limits. Query duplicates,
        value order and raw URL encoding are preserved. Missing differs from null.
        A varying field is evidence, not proof that it participates in signing.
    """
    try:
        if not 2 <= len(request_ids) <= 10 or len(set(request_ids)) != len(request_ids):
            raise ValueError("request_ids must contain 2..10 distinct captured IDs")
        if not 0 <= max_value_chars <= 2000 or not 1 <= max_fields <= 200:
            raise ValueError("max_value_chars must be 0..2000 and max_fields 1..200")
        by_id = {r["id"]: r for r in browser_manager._network_requests}
        missing = [rid for rid in request_ids if rid not in by_id]
        if missing:
            return {"error": "Request IDs unavailable (cleared/evicted or wrong capture)", "missing_ids": missing}
        from ..utils.network_evidence import compare_requests
        return compare_requests([by_id[rid] for rid in request_ids], include_headers=include_headers,
                                include_body=include_body, max_value_chars=max_value_chars, max_fields=max_fields)
    except Exception as exc:
        return {"error": str(exc)}


@mcp.tool()
async def save_response_body(request_id: int, save_path: str, allow_partial: bool = False) -> dict:
    """Save captured response bytes (JS/WASM/JSON/binary) without refetch/replay.

    Args:
        request_id: A captured ID with a completed body (capture_body=True).
        save_path: New file path. Never overwrites existing files.
        allow_partial: Explicitly permit a truncated body; default rejects it.

    Returns:
        Path, saved byte length, SHA-256 and partial flag. Bytes are Playwright's
        decoded HTTP response body (not original compression/wire bytes). If the
        body was missing or truncated, increase the capture limit and collect a
        new sample intentionally; this tool never triggers a new request.
    """
    try:
        from ..utils.evidence import resolve_output_path, write_bytes_evidence

        resolve_output_path(save_path, overwrite=False, create_parents=False)
        entry = next((r for r in browser_manager._network_requests if r["id"] == request_id), None)
        if entry is None:
            return {"error": f"Request ID {request_id} not found"}
        body = entry.get("response_body")
        encoding = entry.get("response_body_encoding")
        if body is None or encoding not in ("utf-8", "latin-1"):
            return {"error": "Captured bytes unavailable; start capture_body=True before the operation and wait for body completion",
                    "body_state": entry.get("body_state")}
        partial = bool(entry.get("response_body_capture_truncated", entry.get("response_body_truncated", False)))
        if partial and not allow_partial:
            return {"error": "Captured body is truncated; use a new intentional capture or explicitly allow_partial",
                    "partial": True, "original_bytes": entry.get("response_body_total_bytes")}
        data = body.encode(encoding)
        meta = write_bytes_evidence(save_path, data, overwrite=False)
        return {"status": "saved", "request_id": request_id, "path": meta["path"],
                "bytes_saved": len(data), "original_bytes": entry.get("response_body_total_bytes"),
                "sha256": meta["sha256"], "partial": partial,
                "content_type": (entry.get("response_headers") or {}).get("content-type")}
    except Exception as exc:
        return {"error": str(exc)}
