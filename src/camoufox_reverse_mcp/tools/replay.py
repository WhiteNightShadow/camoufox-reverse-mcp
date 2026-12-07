"""Replay one already-captured (or explicitly given) HTTP request.

The tool sends and classifies. It never decides which parameter, header or
cookie the remote side "needs": that judgement belongs to the caller, who knows
the site. Nothing here invents values either — every edit comes from the
arguments.

Two send paths exist, and which one runs is the caller's choice alone:

* browser (default) — the active page's ``BrowserContext.request``
  APIRequestContext, i.e. the same browser, its context, its proxy and its
  cookies (or a clean temporary request context when ``cookie=""`` explicitly
  suppresses cookies). No second browser is launched, and nothing is written
  back into the capture buffer.
* ``impersonate=<profile>`` — a separate HTTP client replaying a named TLS /
  HTTP2 fingerprint (``curl_cffi``). This is what lets a send differ from the
  browser's own fingerprint, which is the only way to tell "the payload is
  wrong" apart from "the transport is wrong": some gateways reject a request
  whose TLS fingerprint does not match the client it claims to be. This path
  does NOT inherit the browser cookie jar or proxy; pass ``cookie=`` and edit
  headers explicitly when the site needs them.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
import inspect
import json
import math
from urllib.parse import quote_plus, unquote_plus, urljoin, urlsplit, urlunsplit

from ..server import mcp, browser_manager

# Response body prefix returned inline; long enough to recognise a payload,
# short enough that a replay result never floods a transcript.
RESPONSE_HEAD_CHARS = 300

# Hard ceiling on retained response bytes so an oversized bundle or endless
# stream cannot exhaust MCP server memory.
MAX_REPLAY_BODY_BYTES = 2 * 1024 * 1024
MAX_REDIRECT_HOPS = 10

MIN_TIMEOUT_MS = 1
MAX_TIMEOUT_MS = 300_000

# Keys probed on the parsed JSON top level, in this order. First one present wins.
BUSINESS_CODE_KEYS = ("status_code", "code", "err_no")

# Request headers that must not be replayed verbatim: they either describe the
# original connection instead of the payload (host/content-length/connection/
# transfer-encoding/hop-by-hop headers), would fight the transport-level cookie
# handling (cookie is handled separately), or would make the API client return
# encoded bytes (accept-encoding). HTTP/2 pseudo-headers (:authority, :path,
# :method, :scheme) are dropped by prefix in _replay_headers.
_DROPPED_HEADERS = frozenset({
    "host",
    "content-length",
    "connection",
    "keep-alive",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "proxy-connection",
    "proxy-authorization",
    "cookie",
    "accept-encoding",
})

CLASSES = ("accepted", "empty_body", "biz_error", "transport_error", "not_sent")

# Reported as ``transport`` so two sends of the same payload can be told apart
# without guessing which path ran.
TRANSPORT_BROWSER = "browser"

# Names every impersonation profile in an error message, so a typo costs one
# round trip instead of a read of the dependency's source.
_IMPERSONATION_HINT_CHARS = 900


def _session_epoch() -> int:
    """Browser session this send belongs to (0 when the manager predates epochs).

    Same source of truth as ``list_network_requests`` / ``navigate``: the manager
    bumps ``session_epoch`` whenever the browser is (re)launched, so two replays
    can be told apart across sessions.
    """
    return int(getattr(browser_manager, "session_epoch", 0) or 0)


def _has_control_chars(text: str) -> bool:
    return "\r" in text or "\n" in text or "\x00" in text


def _validate_http_url(raw_url: str) -> str | None:
    """Return None when ``raw_url`` is a safe absolute http(s) URL, else reason."""
    if not isinstance(raw_url, str) or not raw_url:
        return "url must be absolute http(s)"
    if _has_control_chars(raw_url):
        return "url must not contain CR/LF/NUL control characters"
    try:
        parts = urlsplit(raw_url)
    except Exception as exc:
        return f"invalid url: {exc}"
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return "url must be absolute http(s) with a non-empty host"
    return None


def _origin_key(raw_url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(raw_url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    default_port = 443 if scheme == "https" else 80
    try:
        port = parts.port or default_port
    except ValueError:
        port = None
    return scheme, host, port


def edit_query(
    url: str,
    set_params: dict[str, str] | None = None,
    remove_params: list[str] | None = None,
) -> str:
    """Add/remove query parameters while keeping the remaining ones in order.

    Edits happen on the raw query segments instead of a parse-and-rebuild, so
    unlisted parameters keep their original bytes, duplicates and order. A key in
    ``set_params`` replaces the value of its first occurrence in place (further
    duplicates of that key are collapsed away); keys that were absent are
    appended at the end in the order given.
    """
    parts = urlsplit(url)
    segments = parts.query.split("&") if parts.query else []

    def key_of(segment: str) -> str:
        return unquote_plus(segment.split("=", 1)[0])

    if remove_params:
        dropped = {str(name) for name in remove_params}
        segments = [segment for segment in segments if key_of(segment) not in dropped]

    if set_params:
        wanted = {str(key): value for key, value in set_params.items()}
        replaced: set[str] = set()
        kept: list[str] = []
        for segment in segments:
            key = key_of(segment)
            if key in wanted:
                if key in replaced:
                    continue  # collapse duplicate occurrences of a rewritten key
                replaced.add(key)
                kept.append(f"{quote_plus(key)}={quote_plus(str(wanted[key]))}")
            else:
                kept.append(segment)
        for key, value in wanted.items():
            if key not in replaced:
                kept.append(f"{quote_plus(key)}={quote_plus(str(value))}")
        segments = kept

    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(segments), parts.fragment))


def business_code_of(body_text: str) -> object | None:
    """Read the first business-status key from the JSON top level, else None.

    Numeric strings are normalised to finite numbers so ``"0"`` and ``0``
    classify the same way; non-finite strings (``"NaN"``, ``"Infinity"``) stay
    strings so the returned dict remains strict JSON.
    """
    if not body_text:
        return None
    stripped = body_text.lstrip()
    if not stripped.startswith("{"):
        return None
    try:
        data = json.loads(stripped)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    for key in BUSINESS_CODE_KEYS:
        if key in data:
            value = data[key]
            if isinstance(value, float) and not math.isfinite(value):
                return str(value)
            if isinstance(value, str):
                try:
                    parsed = float(value)
                except ValueError:
                    return value
                return parsed if math.isfinite(parsed) else value
            return value
    return None


def classify(http: int, size: int, business_code: object | None) -> str:
    """Site-independent classification of one replay result.

    Rules, in order:
      * ``size == 0`` -> ``empty_body`` (before any status rule: an empty 4xx/5xx
        body still tells you nothing about the payload);
      * ``http >= 400`` -> ``biz_error``;
      * ``business_code`` parsed and numerically != 0 -> ``biz_error``;
      * ``200 <= http < 300`` with a body -> ``accepted``;
      * anything else that reached us (1xx/3xx with a body) -> ``accepted``; the
        status itself stays in ``http`` for the caller to judge.
    """
    if size == 0:
        return "empty_body"
    if http >= 400:
        return "biz_error"
    if business_code is not None and not _is_zero(business_code):
        return "biz_error"
    return "accepted"


def _is_zero(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value == 0
    if isinstance(value, str):
        try:
            parsed = float(value)
            return math.isfinite(parsed) and parsed == 0
        except ValueError:
            return False
    return False


def _decode_body(raw: bytes | str) -> str:
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _header_value(headers: dict | None, wanted: str) -> str | None:
    if not headers:
        return None
    target = wanted.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == target:
            return value
    return None


def _remove_header_ci(headers: dict[str, str], wanted: str) -> None:
    target = wanted.lower()
    for existing in [k for k in headers if k.lower() == target]:
        del headers[existing]


def _replay_headers(captured: dict | None, overrides: dict[str, str] | None) -> dict[str, str]:
    """Merge captured and override headers case-insensitively without hop-by-hop or H2 pseudo-headers."""
    merged: dict[str, str] = {}
    lower_to_key: dict[str, str] = {}
    for key, value in (captured or {}).items():
        if not isinstance(key, str) or key.startswith(":"):
            continue
        low = key.lower()
        if low in _DROPPED_HEADERS:
            continue
        val_str = "" if value is None else str(value)
        if _has_control_chars(key) or _has_control_chars(val_str):
            continue
        prev = lower_to_key.get(low)
        if prev is not None and prev != key:
            merged.pop(prev, None)
        lower_to_key[low] = key
        merged[key] = val_str

    for raw_key, raw_value in (overrides or {}).items():
        key = str(raw_key)
        val_str = "" if raw_value is None else str(raw_value)
        if not key or key.startswith(":"):
            raise ValueError(f"invalid header name: {key!r}")
        if _has_control_chars(key) or _has_control_chars(val_str):
            raise ValueError(f"header {key!r} contains CR/LF/NUL control characters")
        low = key.lower()
        if low == "cookie":
            # Handled via cookie resolution so we never emit two Cookie headers.
            continue
        prev = lower_to_key.get(low)
        if prev is not None and prev != key:
            merged.pop(prev, None)
        lower_to_key[low] = key
        merged[key] = val_str
    return merged


def _accepts_kwarg(fn: object, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


async def _send_request(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout_ms: int,
    *,
    body: str | bytes | None = None,
    suppress_context_cookies: bool = False,
) -> tuple[int, bytes, dict]:
    """Send one request through Playwright and return (status, body, headers).

    Redirects are NOT followed automatically (``max_redirects=0``) so 302 gates
    are observed directly rather than silently followed to a 200 login/challenge
    page, and credentials are never forwarded onto arbitrary redirect schemes.
    """
    page = await browser_manager.get_active_page()
    ctx = page.context
    temp_req_ctx = None
    request_api = ctx.request
    pw = getattr(browser_manager, "_playwright", None)
    if suppress_context_cookies and pw is not None and hasattr(pw, "request"):
        temp_req_ctx = await pw.request.new_context()
        request_api = temp_req_ctx
    try:
        fetch_kwargs: dict = {
            "method": method,
            "headers": headers,
            "timeout": timeout_ms,
            "fail_on_status_code": False,
            "max_redirects": 0,
        }
        if body is not None:
            fetch_kwargs["data"] = body
        response = await request_api.fetch(url, **fetch_kwargs)
        raw_body = await response.body()
        try:
            response_headers = dict(response.headers)
        except Exception:
            response_headers = {}
        return int(response.status), raw_body, response_headers
    finally:
        if temp_req_ctx is not None:
            try:
                await temp_req_ctx.dispose()
            except Exception:
                pass


def _impersonation_profiles() -> list[str] | None:
    """Named TLS/HTTP2 fingerprints this install can replay, or None if unavailable."""
    try:
        from curl_cffi.requests import BrowserType
    except Exception:
        return None
    try:
        return sorted(target.value for target in BrowserType)
    except Exception:
        return None


def _impersonation_unknown(impersonate: str) -> str:
    profiles = _impersonation_profiles()
    if profiles is None:
        return (
            "impersonate requires the optional curl_cffi dependency "
            "(pip install 'camoufox-reverse-mcp[impersonate]' or pip install curl_cffi); "
            "this install cannot replay a named fingerprint"
        )
    joined = ", ".join(profiles)
    if len(joined) > _IMPERSONATION_HINT_CHARS:
        joined = joined[:_IMPERSONATION_HINT_CHARS] + ", ..."
    return f"unknown impersonate profile {impersonate!r}; supported: {joined}"


def _send_request_impersonated(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout_ms: int,
    impersonate: str,
    *,
    body: str | bytes | None = None,
) -> tuple[int, bytes, dict]:
    """Send one request with a named TLS/HTTP2 fingerprint and return (status, body, headers).

    Streams up to ``MAX_REPLAY_BODY_BYTES + 1`` bytes and disables automatic
    libcurl redirects so redirect hops can be validated or inspected safely.
    """
    from curl_cffi import requests as curl_requests

    req_kwargs: dict = {
        "headers": headers,
        "timeout": max(timeout_ms, 1) / 1000.0,
        "impersonate": impersonate,
        "allow_redirects": False,
        "stream": True,
    }
    if body is not None:
        req_kwargs["data"] = body.encode("utf-8") if isinstance(body, str) else body

    with closing(curl_requests.request(str(method).upper(), url, **req_kwargs)) as response:
        try:
            response_headers = dict(response.headers)
        except Exception:
            response_headers = {}
        chunks: list[bytes] = []
        total = 0
        limit = MAX_REPLAY_BODY_BYTES + 1
        iter_fn = getattr(response, "iter_content", None)
        if callable(iter_fn):
            for chunk in iter_fn():
                if not chunk:
                    continue
                buf = chunk if isinstance(chunk, bytes) else bytes(chunk)
                keep = min(len(buf), limit - total)
                if keep > 0:
                    chunks.append(buf[:keep])
                    total += keep
                if total >= limit:
                    break
            raw = b"".join(chunks)
        else:
            raw = (response.content or b"")[:limit]
        return int(response.status_code), raw, response_headers


async def _dispatch_once(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout_ms: int,
    impersonate: str | None,
    body: str | bytes | None,
    suppress_context_cookies: bool,
) -> tuple[int, bytes, dict]:
    if impersonate is None:
        extra: dict = {}
        if body is not None and _accepts_kwarg(_send_request, "body"):
            extra["body"] = body
        if suppress_context_cookies and _accepts_kwarg(_send_request, "suppress_context_cookies"):
            extra["suppress_context_cookies"] = True
        return await _send_request(method, url, headers, timeout_ms, **extra)
    extra_imp: dict = {}
    if body is not None and _accepts_kwarg(_send_request_impersonated, "body"):
        extra_imp["body"] = body
    return await asyncio.to_thread(
        _send_request_impersonated,
        method,
        url,
        headers,
        timeout_ms,
        impersonate,
        **extra_imp,
    )


def _not_sent(
    reason: str,
    request_url: str = "",
    method: str = "",
    epoch: int = 0,
    transport: str = TRANSPORT_BROWSER,
) -> dict:
    return {
        "http": 0,
        "bytes": 0,
        "content_type": None,
        "business_code": None,
        "class": "not_sent",
        "response_head": "",
        "request_url": request_url,
        "method": method,
        "session_epoch": epoch,
        "transport": transport,
        "error": reason,
    }


@mcp.tool()
async def replay_request(
    request_id: int | None = None,
    url: str | None = None,
    set_params: dict[str, str] | None = None,
    remove_params: list[str] | None = None,
    headers: dict[str, str] | None = None,
    cookie: str | None = None,
    body: str | None = None,
    timeout_ms: int = 30000,
    impersonate: str | None = None,
    allow_redirects: bool = False,
) -> dict:
    """Replay one captured request, optionally with edited query/headers/cookie/body.

    Sends and classifies only. It makes no judgement about which parameter,
    header or cookie the site requires — you decide that from ``class``,
    ``http`` and ``business_code``.

    Args:
        request_id: Id from list_network_requests. The original URL, method,
            headers, post body and Cookie header are read from
            ``browser_manager._network_requests``. The captured Cookie value is
            used for this send only and is never echoed back.
        url: Explicit target URL (alternative to request_id; defaults to GET, or
            POST when ``body`` is supplied).
        set_params: Query parameters to add or overwrite. An existing key keeps
            its position in the query string; new keys are appended at the end.
        remove_params: Query parameter names to delete. Parameters not listed
            keep their original order, duplicates and raw encoding.
        headers: Request headers to add or overwrite case-insensitively on top of
            captured headers. HTTP/2 pseudo-headers (``:authority`` etc.),
            hop-by-hop headers, ``content-length``, ``cookie`` and
            ``accept-encoding`` are stripped automatically.
        cookie: ``Cookie:`` header value for this send. Overrides any captured
            cookie; pass ``""`` to explicitly omit cookies. Never returned.
        body: Optional request body override (UTF-8 text). When omitted with
            ``request_id``, any captured ``request_post_data`` is replayed.
        timeout_ms: Send timeout, 1..300000.
        impersonate: Send with a named TLS/HTTP2 fingerprint instead of the
            browser's own transport, e.g. ``"firefox147"`` or ``"chrome131"``,
            via optional ``curl_cffi``. Unknown names or a missing dependency
            return ``class="not_sent"`` without falling back to the browser.
            Does NOT inherit the browser cookie jar or proxy — pass ``cookie=``
            and headers (especially ``user-agent`` when bound into a signature)
            explicitly when using ``url=``.
        allow_redirects: Follow HTTP 30x redirects up to 10 hops (default False,
            so 302 login/anti-bot redirects are observed directly instead of
            silently landing on a 200 HTML page; cross-origin hops strip
            ``Cookie`` / ``Authorization`` and enforce ``http(s)`` targets).

    Returns:
        {"http": int, "bytes": int, "content_type": str|None,
         "business_code": <parsed top-level status_code / code / err_no, else None>,
         "class": "accepted"|"empty_body"|"biz_error"|"transport_error"|"not_sent",
         "response_head": str,  # first 300 characters of the body
         "request_url": str, "method": str, "session_epoch": int,
         "transport": str}  # "browser" or "curl_cffi:<profile>"
        (plus ``location`` on unfollowed 3xx responses, ``final_url`` /
        ``redirect_count`` when redirects were followed, and
        ``response_truncated: True`` if the body exceeded 2 MiB.)
    """
    epoch = _session_epoch()

    if request_id is None and url is None:
        return _not_sent("pass exactly one of request_id or url", epoch=epoch)
    if request_id is not None and url is not None:
        return _not_sent("pass exactly one of request_id or url, not both", epoch=epoch)
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not (
        MIN_TIMEOUT_MS <= timeout_ms <= MAX_TIMEOUT_MS
    ):
        return _not_sent(
            f"timeout_ms must be an integer between {MIN_TIMEOUT_MS} and {MAX_TIMEOUT_MS}",
            request_url=url or "",
            epoch=epoch,
        )

    transport = TRANSPORT_BROWSER
    if impersonate is not None:
        if not isinstance(impersonate, str) or not impersonate.strip():
            return _not_sent(
                "impersonate must be a non-empty profile name",
                request_url=url or "",
                epoch=epoch,
            )
        impersonate = impersonate.strip()
        if impersonate not in (_impersonation_profiles() or []):
            return _not_sent(
                _impersonation_unknown(impersonate),
                request_url=url or "",
                epoch=epoch,
                transport=f"curl_cffi:{impersonate}",
            )
        transport = f"curl_cffi:{impersonate}"

    captured: dict | None = None
    method = "POST" if (request_id is None and body is not None) else "GET"
    if request_id is not None:
        captured = next(
            (row for row in browser_manager._network_requests if row.get("id") == request_id),
            None,
        )
        if captured is None:
            return _not_sent(
                f"request_id {request_id} is not in the capture buffer; call "
                "list_network_requests first (ids are never reused after clear)",
                epoch=epoch,
                transport=transport,
            )
        url = captured.get("url") or ""
        method = (captured.get("method") or "GET").upper()

    url_error = _validate_http_url(url or "")
    if url_error is not None:
        return _not_sent(
            url_error,
            request_url=url or "",
            method=method,
            epoch=epoch,
            transport=transport,
        )

    assert url is not None
    try:
        replay_url = edit_query(url, set_params, remove_params)
    except Exception as exc:
        return _not_sent(
            f"cannot edit query parameters: {exc}",
            request_url=url,
            method=method,
            epoch=epoch,
            transport=transport,
        )

    replay_url_error = _validate_http_url(replay_url)
    if replay_url_error is not None:
        return _not_sent(
            replay_url_error,
            request_url=replay_url,
            method=method,
            epoch=epoch,
            transport=transport,
        )

    post_body: str | bytes | None = body
    if post_body is None and captured is not None:
        if captured.get("request_post_data_error"):
            return _not_sent(
                f"captured request body was unavailable ({captured['request_post_data_error']}); "
                "pass body= explicitly to replay this request",
                request_url=replay_url,
                method=method,
                epoch=epoch,
                transport=transport,
            )
        if captured.get("request_post_data") is not None:
            post_body = captured.get("request_post_data")

    captured_headers = captured.get("request_headers") if captured else None
    captured_dict = captured_headers if isinstance(captured_headers, dict) else None
    try:
        send_headers = _replay_headers(captured_dict, headers)
    except ValueError as exc:
        return _not_sent(
            str(exc),
            request_url=replay_url,
            method=method,
            epoch=epoch,
            transport=transport,
        )

    cookie_from_override_headers = _header_value(headers, "cookie") if isinstance(headers, dict) else None
    if cookie is not None:
        if _has_control_chars(str(cookie)):
            return _not_sent(
                "cookie must not contain CR/LF/NUL control characters",
                request_url=replay_url,
                method=method,
                epoch=epoch,
                transport=transport,
            )
        cookie_value: str | None = str(cookie)
    elif cookie_from_override_headers is not None:
        cookie_value = str(cookie_from_override_headers)
    else:
        cookie_value = _header_value(captured_dict, "cookie")

    suppress_context_cookies = cookie is not None and cookie == ""
    if cookie_value:
        send_headers["Cookie"] = cookie_value

    current_url = replay_url
    current_method = method
    current_body = post_body
    current_headers = dict(send_headers)
    redirect_count = 0

    try:
        while True:
            status, raw_resp, response_headers = await _dispatch_once(
                current_method,
                current_url,
                current_headers,
                timeout_ms,
                impersonate,
                current_body,
                suppress_context_cookies,
            )
            location = _header_value(response_headers, "location")
            if (
                not allow_redirects
                or status not in (301, 302, 303, 307, 308)
                or not location
            ):
                break
            if redirect_count >= MAX_REDIRECT_HOPS:
                raise RuntimeError(f"maximum redirect hops ({MAX_REDIRECT_HOPS}) exceeded")
            next_url = urljoin(current_url, location)
            hop_err = _validate_http_url(next_url)
            if hop_err is not None:
                raise ValueError(f"unsafe redirect target {next_url!r}: {hop_err}")
            if _origin_key(next_url) != _origin_key(current_url):
                _remove_header_ci(current_headers, "cookie")
                _remove_header_ci(current_headers, "authorization")
                suppress_context_cookies = True
            if status in (301, 302, 303) and current_method not in ("GET", "HEAD"):
                current_method = "GET"
                current_body = None
                _remove_header_ci(current_headers, "content-type")
            current_url = next_url
            redirect_count += 1
    except Exception as exc:
        epoch = _session_epoch()
        result = _not_sent(
            f"{type(exc).__name__}: {exc}",
            request_url=replay_url,
            method=method,
            epoch=epoch,
            transport=transport,
        )
        result["class"] = "transport_error"
        return result

    epoch = _session_epoch()
    raw = b"" if raw_resp is None else (raw_resp.encode("utf-8") if isinstance(raw_resp, str) else bytes(raw_resp))
    response_truncated = len(raw) > MAX_REPLAY_BODY_BYTES
    retained = raw[:MAX_REPLAY_BODY_BYTES] if response_truncated else raw
    size = len(retained)
    head_text = _decode_body(retained[: RESPONSE_HEAD_CHARS * 4])[:RESPONSE_HEAD_CHARS] if size else ""

    code: object | None = None
    if size and not response_truncated and retained.lstrip()[:1] == b"{":
        full_text = _decode_body(retained)
        if size > 65_536:
            code = await asyncio.to_thread(business_code_of, full_text)
        else:
            code = business_code_of(full_text)

    out: dict = {
        "http": int(status),
        "bytes": size,
        "content_type": _header_value(response_headers, "content-type"),
        "business_code": code,
        "class": classify(int(status), size, code),
        "response_head": head_text,
        "request_url": replay_url,
        "method": method,
        "session_epoch": epoch,
        "transport": transport,
    }
    if response_truncated:
        out["response_truncated"] = True
    location_hdr = _header_value(response_headers, "location")
    if 300 <= int(status) < 400 and location_hdr is not None:
        out["location"] = location_hdr
    if redirect_count > 0:
        out["redirect_count"] = redirect_count
        out["final_url"] = current_url
    return out
