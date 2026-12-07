"""Replay one already-captured (or explicitly given) HTTP request.

The tool sends and classifies. It never decides which parameter, header or
cookie the remote side "needs": that judgement belongs to the caller, who knows
the site. Nothing here invents values either — every edit comes from the
arguments.

Two send paths exist, and which one runs is the caller's choice alone:

* browser (default) — the active page's ``BrowserContext.request``
  APIRequestContext, i.e. the same browser, its context, its proxy and its
  cookies. No second browser is launched, and nothing is written back into the
  capture buffer.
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
import json
from urllib.parse import quote_plus, unquote_plus, urlsplit, urlunsplit

from ..server import mcp, browser_manager

# Response body prefix returned inline; long enough to recognise a payload,
# short enough that a replay result never floods a transcript.
RESPONSE_HEAD_CHARS = 300

MIN_TIMEOUT_MS = 1
MAX_TIMEOUT_MS = 300_000

# Keys probed on the parsed JSON top level, in this order. First one present wins.
BUSINESS_CODE_KEYS = ("status_code", "code", "err_no")

# Request headers that must not be replayed verbatim: they either describe the
# original connection instead of the payload (host/content-length/connection/
# transfer-encoding), would fight the transport-level cookie jar (cookie is
# handled separately), or would make the API client return encoded bytes
# (accept-encoding).
_DROPPED_HEADERS = frozenset({
    "host",
    "content-length",
    "connection",
    "transfer-encoding",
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

    Numeric strings are normalised to numbers so ``"0"`` and ``0`` classify the
    same way; the value is otherwise returned exactly as the server sent it.
    """
    if not body_text:
        return None
    try:
        data = json.loads(body_text)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    for key in BUSINESS_CODE_KEYS:
        if key in data:
            value = data[key]
            if isinstance(value, str):
                try:
                    return float(value)
                except ValueError:
                    return value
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
        return value == 0
    if isinstance(value, str):
        try:
            return float(value) == 0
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
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == wanted.lower():
            return value
    return None


def _replay_headers(captured: dict | None, overrides: dict[str, str] | None) -> dict[str, str]:
    merged: dict[str, str] = {}
    for key, value in (captured or {}).items():
        if not isinstance(key, str) or key.lower() in _DROPPED_HEADERS:
            continue
        merged[key] = value
    for key, value in (overrides or {}).items():
        merged[str(key)] = str(value)
    return merged


async def _send_request(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout_ms: int,
) -> tuple[int, bytes, dict]:
    """Send one request through the active context and return (status, body, headers).

    Isolated on purpose: tests replace this coroutine, so no test has to launch a
    browser, and the tool has exactly one place that touches the network.
    """
    page = await browser_manager.get_active_page()
    ctx = page.context
    response = await ctx.request.fetch(
        url,
        method=method,
        headers=headers,
        timeout=timeout_ms,
        # A 4xx/5xx is data for the caller, not a transport failure.
        fail_on_status_code=False,
    )
    body = await response.body()
    try:
        response_headers = dict(response.headers)
    except Exception:
        response_headers = {}
    return int(response.status), body, response_headers


def _impersonation_profiles() -> list[str] | None:
    """Named TLS/HTTP2 fingerprints this install can replay, or None if unavailable.

    ``None`` means the optional dependency is missing; an empty list is never
    returned, because a client that advertises the feature without a profile is
    indistinguishable from one that cannot send at all.
    """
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
            "(pip install curl_cffi); this install cannot replay a named fingerprint"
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
) -> tuple[int, bytes, dict]:
    """Send one request with a named TLS/HTTP2 fingerprint and return (status, body, headers).

    Blocking on purpose: ``curl_cffi`` is synchronous, so the async caller runs
    this in a worker thread. Isolated like ``_send_request`` so tests never touch
    the network. Redirects are followed, matching the browser path, and a 4xx/5xx
    is returned as data rather than raised.
    """
    from curl_cffi import requests as curl_requests

    response = curl_requests.request(
        str(method).upper(),
        url,
        headers=headers,
        timeout=max(timeout_ms, 1) / 1000.0,
        impersonate=impersonate,
    )
    try:
        response_headers = dict(response.headers)
    except Exception:
        response_headers = {}
    return int(response.status_code), response.content or b"", response_headers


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
    timeout_ms: int = 30000,
    impersonate: str | None = None,
) -> dict:
    """Replay one captured request, optionally with edited query/headers/cookie.

    Sends and classifies only. It makes no judgement about which parameter,
    header or cookie the site requires — you decide that from ``class``,
    ``http`` and ``business_code``.

    Args:
        request_id: Id from list_network_requests. The original URL, method,
            headers and Cookie header are read from ``browser_manager
            ._network_requests``. The captured Cookie value is used for this send
            only and is never echoed back in the return value.
        url: Explicit target URL (alternative to request_id, which wins for the
            method: with url only, GET is used).
        set_params: Query parameters to add or overwrite. An existing key keeps
            its position in the query string; new keys are appended at the end.
        remove_params: Query parameter names to delete. Parameters not listed
            keep their original order, duplicates and raw encoding.
        headers: Request headers to add or overwrite, applied on top of the
            captured headers. ``host``, ``content-length``, ``connection``,
            ``transfer-encoding``, ``cookie`` and ``accept-encoding`` are never
            copied from the capture (`cookie` is handled by the cookie
            argument instead, the rest describe the original connection).
        cookie: ``Cookie:`` header value for this send. Overrides the captured
            cookie. Never returned.
        timeout_ms: Send timeout, 1..300000.
        impersonate: Send with a named TLS/HTTP2 fingerprint instead of the
            browser's own transport, e.g. ``"firefox147"`` or ``"chrome131"``.
            A gateway that rejects a mismatched transport answers 403/empty for
            a payload that a matching one accepts, so replaying the same payload
            under two fingerprints is what separates "payload wrong" from
            "transport wrong". Supported names are the profiles of the optional
            ``curl_cffi`` dependency; an unknown name is refused with the list.
            This path does NOT inherit the browser cookie jar or proxy — pass
            ``cookie=`` and any needed headers explicitly, including
            ``user-agent`` when the site binds it.

    Returns:
        {"http": int, "bytes": int, "content_type": str|None,
         "business_code": <parsed top-level status_code / code / err_no, else None>,
         "class": "accepted"|"empty_body"|"biz_error"|"transport_error"|"not_sent",
         "response_head": str,  # first 300 characters of the body
         "request_url": str, "method": str, "session_epoch": int,
         "transport": str}  # "browser" or "curl_cffi:<profile>"

        ``bytes`` is the body length as returned to this tool, and
        ``content_type`` is the response ``content-type`` value verbatim
        (charset parameter included). ``session_epoch`` is the browser session
        this send belongs to — the same number ``list_network_requests`` reports,
        so a replay can be attributed to a session across relaunches.
        ``transport`` says which send path ran, so two replays of one payload
        under different fingerprints are never confused in a transcript.
        ``not_sent`` and ``transport_error`` add an ``error`` string; for
        ``not_sent`` nothing was sent at all.

        ``class`` rules, site-independent and in this order:
          * validation failure, nothing sent -> ``not_sent``
          * exception/timeout/connection failure -> ``transport_error``
          * ``bytes == 0`` -> ``empty_body``
          * ``http >= 400`` -> ``biz_error``
          * a parsed ``business_code`` numerically != 0 -> ``biz_error``
          * other 2xx with a body -> ``accepted``
          (1xx/3xx with a body also report ``accepted``; read ``http`` yourself.)

        ``empty_body`` means "the site sent nothing back": on many sites that is
        a gate/anti-bot rejection, but the criterion is the caller's to choose.
        This tool does not interpret it for you.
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
            # Refuse before sending: a silent fallback to the browser transport
            # would answer a question the caller did not ask.
            return _not_sent(
                _impersonation_unknown(impersonate),
                request_url=url or "",
                epoch=epoch,
                transport=f"curl_cffi:{impersonate}",
            )
        transport = f"curl_cffi:{impersonate}"

    captured: dict | None = None
    method = "GET"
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
            )
        url = captured.get("url") or ""
        method = (captured.get("method") or "GET").upper()

    if not url.startswith(("http://", "https://")):
        return _not_sent(
            "url must be absolute http(s)",
            request_url=url or "",
            method=method,
            epoch=epoch,
        )

    try:
        replay_url = edit_query(url, set_params, remove_params)
    except Exception as exc:  # malformed set_params/remove_params types
        return _not_sent(
            f"cannot edit query parameters: {exc}",
            request_url=url,
            method=method,
            epoch=epoch,
        )

    captured_headers = captured.get("request_headers") if captured else None
    send_headers = _replay_headers(captured_headers if isinstance(captured_headers, dict) else None, headers)
    cookie_value = cookie if cookie is not None else _header_value(captured_headers, "cookie")
    if cookie_value:
        send_headers["Cookie"] = cookie_value

    try:
        if impersonate is None:
            status, body, response_headers = await _send_request(
                method, replay_url, send_headers, timeout_ms
            )
        else:
            status, body, response_headers = await asyncio.to_thread(
                _send_request_impersonated,
                method,
                replay_url,
                send_headers,
                timeout_ms,
                impersonate,
            )
    except Exception as exc:
        result = _not_sent(
            f"{type(exc).__name__}: {exc}",
            request_url=replay_url,
            method=method,
            epoch=epoch,
            transport=transport,
        )
        result["class"] = "transport_error"
        return result

    raw = b"" if body is None else body
    size = len(raw)
    body_text = _decode_body(raw) if size else ""
    code = business_code_of(body_text) if size else None
    return {
        "http": int(status),
        "bytes": size,
        "content_type": _header_value(response_headers, "content-type"),
        "business_code": code,
        "class": classify(int(status), size, code),
        "response_head": body_text[:RESPONSE_HEAD_CHARS],
        "request_url": replay_url,
        "method": method,
        "session_epoch": epoch,
        "transport": transport,
    }
