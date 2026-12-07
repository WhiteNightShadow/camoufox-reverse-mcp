"""Captured-request replay, including the TLS-fingerprint send path.

``replay_request`` is exercised with a fake capture buffer and a patched
``_send_request`` / ``_send_request_impersonated`` so nothing leaves the process.
The fingerprint path is checked for routing, argument forwarding and refusal of
names the install cannot honour — never for a real TLS handshake.
"""
import json
from collections import deque
from types import SimpleNamespace

import pytest

from camoufox_reverse_mcp.tools import replay


def captured_row(rid=1, url="https://api.example.test/v1/list?a=1&b=2&c=3&sig=zzz",
                 method="GET", cookie="sid=CAPTURED-SECRET", headers=None):
    request_headers = {
        "Accept": "application/json",
        "Host": "api.example.test",
        "Content-Length": "0",
        "Connection": "keep-alive",
    }
    if cookie:
        request_headers["Cookie"] = cookie
    request_headers.update(headers or {})
    return {"id": rid, "url": url, "method": method, "request_headers": request_headers}


def replay_manager(rows, epoch=7):
    return SimpleNamespace(
        _network_requests=deque(rows),
        _browser_instance_id="fixture-session",
        session_epoch=epoch,
        browser=None,
    )


def patch_send(monkeypatch, status=200, body=b'{"status_code":0,"data":[]}',
               headers=None, record=None):
    async def fake_send(method, url, send_headers, timeout_ms):
        if record is not None:
            record.append({"method": method, "url": url,
                           "headers": dict(send_headers), "timeout_ms": timeout_ms})
        response_headers = {"content-type": "application/json; charset=utf-8"} if headers is None else dict(headers)
        return status, body, response_headers

    monkeypatch.setattr(replay, "_send_request", fake_send)


async def test_replay_keeps_query_order_when_adding_and_removing(monkeypatch):
    calls = []
    patch_send(monkeypatch, record=calls)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(7)]))

    result = await replay.replay_request(request_id=7, set_params={"d": "4"}, remove_params=["b"])

    expected = "https://api.example.test/v1/list?a=1&c=3&sig=zzz&d=4"
    assert result["request_url"] == expected
    assert result["method"] == "GET"
    assert calls == [{"method": "GET", "url": expected,
                      "headers": {"Accept": "application/json", "Cookie": "sid=CAPTURED-SECRET"},
                      "timeout_ms": 30000}]
    assert result["http"] == 200 and result["business_code"] == 0
    assert result["class"] == "accepted"
    assert result["content_type"] == "application/json; charset=utf-8"
    assert result["session_epoch"] == 7


async def test_replay_session_epoch_follows_the_manager(monkeypatch):
    patch_send(monkeypatch)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)], epoch=3))
    assert (await replay.replay_request(request_id=1))["session_epoch"] == 3
    # a manager without the epoch attribute still replays instead of raising
    manager = replay_manager([captured_row(1)])
    del manager.session_epoch
    monkeypatch.setattr(replay, "browser_manager", manager)
    assert (await replay.replay_request(request_id=1))["session_epoch"] == 0


async def test_replay_replaces_existing_param_in_place(monkeypatch):
    patch_send(monkeypatch)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))
    assert (await replay.replay_request(request_id=1, set_params={"c": "9"}))["request_url"] == (
        "https://api.example.test/v1/list?a=1&b=2&c=9&sig=zzz"
    )
    assert (await replay.replay_request(request_id=1, remove_params=["a", "sig"]))["request_url"] == (
        "https://api.example.test/v1/list?b=2&c=3"
    )


async def test_replay_url_only_uses_get_and_edits_query(monkeypatch):
    calls = []
    patch_send(monkeypatch, status=204, body=b"", headers={}, record=calls)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([]))

    result = await replay.replay_request(url="https://x.test/api?k=1", set_params={"k": "2"})
    assert result["method"] == "GET" and result["request_url"] == "https://x.test/api?k=2"
    assert result["class"] == "empty_body" and result["bytes"] == 0
    assert result["content_type"] is None
    assert calls[0]["headers"] == {}


def test_edit_query_preserves_duplicates_and_raw_encoding():
    url = "https://h.test/p?a=1&a=2&space=hello+world&z"
    assert replay.edit_query(url, {"b": "3"}) == "https://h.test/p?a=1&a=2&space=hello+world&z&b=3"
    assert replay.edit_query(url, None, ["a"]) == "https://h.test/p?space=hello+world&z"
    assert replay.edit_query("https://h.test/p", {"q": "a b"}) == "https://h.test/p?q=a+b"
    assert replay.edit_query(url) == url


async def test_replay_uses_captured_cookie_without_echoing_it(monkeypatch):
    seen = {}
    patch_send(monkeypatch)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))

    async def capture_send(method, url, send_headers, timeout_ms):
        seen.clear()
        seen.update(send_headers)
        return 200, b'{"code":0}', {"content-type": "application/json"}

    monkeypatch.setattr(replay, "_send_request", capture_send)

    result = await replay.replay_request(request_id=1)
    assert seen["Cookie"] == "sid=CAPTURED-SECRET"
    assert "CAPTURED-SECRET" not in json.dumps(result)
    # hop-by-hop / transport headers are never copied from the capture
    assert "Host" not in seen and "Content-Length" not in seen and "Connection" not in seen

    override = await replay.replay_request(request_id=1, cookie="sid=MANUAL", headers={"X-Trace": "1"})
    assert seen["Cookie"] == "sid=MANUAL" and seen["X-Trace"] == "1"
    assert "MANUAL" not in json.dumps(override) and "sid=" not in json.dumps(override)


@pytest.mark.parametrize("status,body,expected_class,expected_code", [
    (200, b'{"status_code":0,"data":[]}', "accepted", 0),
    (200, b'{"code":0}', "accepted", 0),
    (200, b'{"code":"0"}', "accepted", 0.0),
    (200, b"", "empty_body", None),
    (500, b"", "empty_body", None),
    (500, b'{"code":0}', "biz_error", 0),
    (200, b'{"err_no":1001}', "biz_error", 1001),
    (403, b'{"msg":"forbidden"}', "biz_error", None),
    (302, b"moved", "accepted", None),
])
async def test_replay_classifies_every_http_branch(monkeypatch, status, body, expected_class, expected_code):
    patch_send(monkeypatch, status=status, body=body, headers={"content-type": "text/plain"})
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))
    result = await replay.replay_request(request_id=1)
    assert result["class"] == expected_class
    assert result["http"] == status
    assert result["bytes"] == len(body)
    assert result["business_code"] == expected_code
    assert result["response_head"] == body.decode()[:300]


async def test_replay_reports_transport_error(monkeypatch):
    async def boom(method, url, send_headers, timeout_ms):
        raise TimeoutError("Timeout 30000ms exceeded")

    monkeypatch.setattr(replay, "_send_request", boom)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))

    result = await replay.replay_request(request_id=1)
    assert result["class"] == "transport_error"
    assert result["http"] == 0 and result["bytes"] == 0 and result["response_head"] == ""
    assert "TimeoutError" in result["error"]


@pytest.mark.parametrize("kwargs", [
    {},
    {"request_id": 1, "url": "https://api.example.test/v1/list"},
    {"request_id": 99},
    {"request_id": 1, "timeout_ms": 0},
    {"request_id": 1, "timeout_ms": 300001},
    {"url": "ftp://api.example.test/v1/list"},
])
async def test_replay_sends_nothing_on_bad_arguments(monkeypatch, kwargs):
    sent = []
    patch_send(monkeypatch, record=sent)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))

    result = await replay.replay_request(**kwargs)
    assert result["class"] == "not_sent"
    assert result["http"] == 0 and result["bytes"] == 0
    assert result["error"]
    assert sent == []


async def test_replay_does_not_mutate_the_capture_buffer(monkeypatch):
    row = captured_row(1)
    before = json.dumps(row, sort_keys=True)
    patch_send(monkeypatch)
    manager = replay_manager([row])
    monkeypatch.setattr(replay, "browser_manager", manager)

    await replay.replay_request(request_id=1, set_params={"a": "9"}, remove_params=["b"])
    assert json.dumps(row, sort_keys=True) == before
    assert len(manager._network_requests) == 1


async def test_replay_request_is_registered_as_a_tool():
    from camoufox_reverse_mcp.server import mcp

    tools = {tool.name: tool for tool in await mcp.list_tools()}
    assert "replay_request" in tools
    properties = tools["replay_request"].inputSchema["properties"]
    for name in ("request_id", "url", "set_params", "remove_params", "headers", "cookie", "timeout_ms"):
        assert name in properties
        assert "type" in properties[name]
    assert tools["replay_request"].inputSchema["properties"]["set_params"]["type"] == "object"
    # The fingerprint switch has to be visible to a client that never read a docstring.
    assert "impersonate" in properties
    assert "type" in properties["impersonate"]


async def test_replay_reports_the_browser_transport_by_default(monkeypatch):
    patch_send(monkeypatch)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))

    result = await replay.replay_request(request_id=1)
    assert result["transport"] == "browser"


async def test_replay_impersonate_uses_the_fingerprint_sender(monkeypatch):
    """A named profile must bypass the browser transport entirely."""
    monkeypatch.setattr(replay, "_impersonation_profiles", lambda: ["firefox147", "chrome131"])
    browser_sends, fingerprint_sends = [], []

    async def browser_send(method, url, send_headers, timeout_ms):
        browser_sends.append(url)
        return 200, b'{"code":0}', {}

    def fingerprint_send(method, url, send_headers, timeout_ms, impersonate):
        fingerprint_sends.append({"method": method, "url": url,
                                  "headers": dict(send_headers),
                                  "timeout_ms": timeout_ms,
                                  "impersonate": impersonate})
        return 403, b"", {"content-type": "text/plain"}

    monkeypatch.setattr(replay, "_send_request", browser_send)
    monkeypatch.setattr(replay, "_send_request_impersonated", fingerprint_send)
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))

    result = await replay.replay_request(
        request_id=1,
        impersonate="firefox147",
        headers={"user-agent": "UA-OF-THE-SIGNATURE"},
        cookie="sid=MANUAL",
    )

    assert browser_sends == []
    assert fingerprint_sends == [{
        "method": "GET",
        "url": "https://api.example.test/v1/list?a=1&b=2&c=3&sig=zzz",
        "headers": {"Accept": "application/json", "Cookie": "sid=MANUAL",
                    "user-agent": "UA-OF-THE-SIGNATURE"},
        "timeout_ms": 30000,
        "impersonate": "firefox147",
    }]
    assert result["transport"] == "curl_cffi:firefox147"
    # The fingerprint path classifies exactly like the browser path: a 403 with an
    # empty body is ``empty_body``, which is how a transport-level rejection
    # usually surfaces. The tool reports it; interpreting it stays with the caller.
    assert result["http"] == 403 and result["class"] == "empty_body"
    # The same cookie rule as the browser path: never echoed back.
    assert "MANUAL" not in json.dumps(result)


@pytest.mark.parametrize("impersonate", ["", "   ", "netscape0"])
async def test_replay_refuses_an_unusable_impersonate_name(monkeypatch, impersonate):
    sent = []
    monkeypatch.setattr(replay, "_impersonation_profiles", lambda: ["firefox147", "chrome131"])
    monkeypatch.setattr(replay, "_send_request",
                        lambda *a: sent.append(a) or (200, b"{}", {}))
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))

    result = await replay.replay_request(request_id=1, impersonate=impersonate)
    assert result["class"] == "not_sent"
    assert result["error"] and sent == []
    if impersonate.strip():
        # An unknown name must name the profiles that would have worked.
        assert "firefox147" in result["error"]
        assert result["transport"] == f"curl_cffi:{impersonate}"


async def test_replay_refuses_impersonate_when_the_dependency_is_missing(monkeypatch):
    monkeypatch.setattr(replay, "_impersonation_profiles", lambda: None)
    monkeypatch.setattr(replay, "_send_request", lambda *a: (200, b"{}", {}))
    monkeypatch.setattr(replay, "browser_manager", replay_manager([captured_row(1)]))

    result = await replay.replay_request(request_id=1, impersonate="firefox147")
    assert result["class"] == "not_sent"
    assert "curl_cffi" in result["error"]

