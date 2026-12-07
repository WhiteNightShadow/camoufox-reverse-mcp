"""Realm diagnostics for ``evaluate_js`` and script-source filtering for
``trace_property_access``.

Everything here is driven with fakes/monkeypatches: no real browser is started.
The only external process is Node, and only where a wrapper's runtime behaviour
(exact-once execution, probe ordering) cannot be asserted statically.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from camoufox_reverse_mcp import property_trace
from camoufox_reverse_mcp.tools import debugging, trace


# ====================== A2: evaluate_js realm diagnostics ======================


def _fake_manager(page):
    return SimpleNamespace(get_active_page=AsyncMock(return_value=page))


def _patch_page(monkeypatch, payload, world="isolated"):
    """Serve ``payload`` from one fake page in the requested world."""
    page = SimpleNamespace(evaluate=AsyncMock(return_value=payload))
    monkeypatch.setattr(
        debugging.browser_manager, "get_active_page", AsyncMock(return_value=page)
    )
    monkeypatch.setattr(debugging, "resolve_frame", lambda *a, **k: (page, {"index": 0}))
    return page


async def test_evaluate_js_reports_isolated_realm_without_page_globals(monkeypatch):
    _patch_page(
        monkeypatch,
        {"result": 42, "type": "number", "realm_global_count": 76},
    )

    result = await debugging.evaluate_js("42")

    assert result["value"] == 42
    assert result["world"] == "isolated"
    assert result["realm"] == {
        "world": "isolated",
        "global_count": 76,
        "has_page_globals": False,
    }
    assert "realm_error" not in result


async def test_evaluate_js_reports_main_realm_with_page_globals(monkeypatch):
    monkeypatch.setattr(
        debugging,
        "evaluate_in_world",
        AsyncMock(
            return_value=(
                {"result": "ok", "type": "string", "realm_global_count": 1423},
                "camoufox_native",
                None,
            )
        ),
    )
    monkeypatch.setattr(
        debugging.browser_manager, "get_active_page", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(debugging, "resolve_frame", lambda *a, **k: (object(), {"index": 0}))

    result = await debugging.evaluate_js("window.siteGlobal", world="main")

    assert result["realm"] == {
        "world": "main",
        "global_count": 1423,
        "has_page_globals": True,
    }
    assert result["execution_backend"] == "camoufox_native"


@pytest.mark.parametrize(
    ("count", "expected"),
    [(0, False), (76, False), (299, False), (300, True), (1250, True)],
)
async def test_realm_heuristic_threshold_is_global_count_300(monkeypatch, count, expected):
    _patch_page(monkeypatch, {"result": 1, "type": "number", "realm_global_count": count})

    result = await debugging.evaluate_js("1")

    assert result["realm"]["global_count"] == count
    assert result["realm"]["has_page_globals"] is expected


async def test_evaluate_js_without_measurement_returns_none_realm_and_main_result(monkeypatch):
    """A transport that carries no diagnostics must not break the main result."""
    _patch_page(monkeypatch, {"result": "hello", "type": "string"})

    result = await debugging.evaluate_js("'hello'")

    assert result["realm"] is None
    assert "global_count" in result["realm_error"]
    assert result["value"] == "hello"
    assert result["type"] == "primitive"


async def test_evaluate_js_reports_probe_failure_as_realm_error(monkeypatch):
    _patch_page(
        monkeypatch,
        {
            "result": 7,
            "type": "number",
            "realm_global_count": None,
            "realm_probe_error": "no global object in this context",
        },
    )

    result = await debugging.evaluate_js("7")

    assert result["realm"] is None
    assert "no global object in this context" in result["realm_error"]
    assert result["value"] == 7


async def test_evaluate_js_error_payload_still_reports_realm(monkeypatch):
    _patch_page(
        monkeypatch,
        {"error": "custom error", "type": "error", "realm_global_count": 812},
    )

    result = await debugging.evaluate_js("throw new Error('custom')")

    assert result["type"] == "error"
    assert result["realm"]["global_count"] == 812
    assert result["realm"]["has_page_globals"] is True


async def test_realm_probe_rides_the_single_existing_evaluation(monkeypatch):
    """The probe must not add a round trip or replay the caller expression."""
    execution = AsyncMock(
        return_value=(
            {"result": 1, "type": "number", "realm_global_count": 90},
            "isolated",
            None,
        )
    )
    monkeypatch.setattr(debugging, "evaluate_in_world", execution)
    monkeypatch.setattr(
        debugging.browser_manager, "get_active_page", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(debugging, "resolve_frame", lambda *a, **k: (object(), {"index": 0}))

    await debugging.evaluate_js("sideEffect()")

    execution.assert_awaited_once()
    script = execution.await_args.args[1]
    assert script.count("sideEffect()") == 1
    assert "Object.getOwnPropertyNames" in script
    assert "realm_global_count" in script
    # names only: the probe must never read a property value
    assert "JSON.stringify(w" not in script


def test_realm_probe_uses_names_only():
    script = debugging._build_evaluate_script("1", True, "isolated")

    assert "Object.getOwnPropertyNames(w).length" in script
    assert "REALM" not in script
    assert debugging.REALM_GLOBAL_COUNT_THRESHOLD == 300


async def test_measure_realm_false_skips_window_enumeration(monkeypatch):
    execution = AsyncMock(
        return_value=({"result": 99, "type": "number"}, "camoufox_native", None)
    )
    monkeypatch.setattr(debugging, "evaluate_in_world", execution)
    monkeypatch.setattr(
        debugging.browser_manager, "get_active_page", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(debugging, "resolve_frame", lambda *a, **k: (object(), {"index": 0}))

    result = await debugging.evaluate_js("1 + 98", world="main", measure_realm=False)
    script = execution.await_args.args[1]
    assert "Object.getOwnPropertyNames" not in script
    assert result["value"] == 99
    assert result["realm"] is None
    assert "measure_realm=False" in result["realm_error"]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node unavailable")
def test_realm_probe_runs_expression_once_and_counts_at_entry():
    """Node proves the wrapper contract the browser relies on."""
    entry = debugging._build_evaluate_script(
        "(() => {globalThis.calls++; return 7;})()", True, "isolated"
    )
    control = debugging._build_evaluate_script("(() => 1)()", True, "isolated")
    code = (
        "globalThis.calls=0;"
        "Promise.all([(" + entry + ")(),(" + control + ")()])"
        ".then(([a,b])=>console.log(JSON.stringify({calls,a,b})));"
    )
    out = subprocess.run(
        ["node", "-e", code], capture_output=True, text=True, check=True
    )
    payload = json.loads(out.stdout)

    assert payload["calls"] == 1
    assert payload["a"]["result"] == 7
    assert isinstance(payload["a"]["realm_global_count"], int)
    assert payload["a"]["realm_global_count"] > 0
    # Measured at entry: the expression adding a global must not inflate it.
    assert payload["a"]["realm_global_count"] == payload["b"]["realm_global_count"]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node unavailable")
def test_realm_probe_survives_json_ascii_transport():
    script = debugging._build_evaluate_script(
        "(() => {globalThis.calls++; return 'x';})()", True, "isolated", "json_ascii"
    )
    code = (
        "globalThis.calls=0;(" + script + ")()"
        ".then(r=>console.log(JSON.stringify({calls,r})));"
    )
    out = subprocess.run(
        ["node", "-e", code], capture_output=True, text=True, check=True
    )
    payload = json.loads(out.stdout)

    assert payload["calls"] == 1
    assert payload["r"]["result"] == '"x"'
    assert isinstance(payload["r"]["realm_global_count"], int)


# ============== A3: trace_property_access script-source filtering ==============


def _configure_cache(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    monkeypatch.setattr(property_trace, "CACHE_DIR", cache)
    monkeypatch.setattr(property_trace, "CONTROL_DIR", cache / "control")
    monkeypatch.setattr(property_trace, "TRACES_DIR", cache / "traces")
    monkeypatch.setattr(property_trace, "RUNS_DIR", cache / "runs")
    return cache


def _prepare_run(monkeypatch, tmp_path, events):
    """One live-looking trace run with ``events`` already on disk."""
    _configure_cache(monkeypatch, tmp_path)
    run = property_trace.create_trace_run()
    property_trace.control_path_for(os.getpid(), run).write_text("on", encoding="utf-8")
    path = property_trace.traces_dir(run) / f"{os.getpid()}_0.jsonl"
    if events:
        path.write_text(
            "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
        )
    monkeypatch.setattr(trace.browser_manager, "browser", object())
    monkeypatch.setattr(trace.browser_manager, "_trace_base_dir", run)
    monkeypatch.setattr(trace.browser_manager, "_trace_started_at", None)
    monkeypatch.setattr(
        trace.browser_manager,
        "_runtime_browser",
        {
            "property_trace": True,
            "property_trace_protocol": 1,
            "property_trace_compatible": True,
            "property_trace_hooks": 75,
        },
    )
    monkeypatch.setattr(trace.browser_manager, "_trace_max_events", 100000)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(trace.asyncio, "sleep", no_sleep)
    return run, path


#: A build that records no page-script source, exactly like the native events
#: this repository ships: ``s`` is a native injection site, not a page script.
NATIVE_EVENTS = [
    {
        "o": "navigator", "p": "userAgent", "v": "", "t": 1, "k": 0,
        "u": 1000, "w": 1051000, "q": 0,
        "s": "navigator.userAgent@dom/base/Navigator.cpp",
    },
    {
        "o": "canvas", "p": "getContext", "v": "", "t": 2, "k": 2,
        "u": 2000, "w": 1061000, "q": 1,
        "s": "canvas.getContext@dom/html/HTMLCanvasElement.cpp",
    },
]

#: A hypothetical build that does attribute hits to page scripts.
ATTRIBUTED_EVENTS = [
    {
        "o": "navigator", "p": "userAgent", "v": "", "t": 1, "k": 0,
        "u": 1000, "w": 1051000, "q": 0, "script_url": "https://cdn.test/app.js",
    },
    {
        "o": "canvas", "p": "getContext", "v": "", "t": 2, "k": 2,
        "u": 2000, "w": 1061000, "q": 1, "script_url": "https://cdn.test/vendor.js",
    },
]


async def test_script_filter_reports_unavailable_and_returns_unfiltered_events(
    monkeypatch, tmp_path
):
    """An unsupported filter must never look like 'nothing matched'."""
    _prepare_run(monkeypatch, tmp_path, NATIVE_EVENTS)

    result = await trace.trace_property_access(
        action="stop", mode="sequence", script_url_pattern="**/app.js"
    )

    assert result["script_filter"] == {
        "applied": False,
        "pattern": "**/app.js",
        "note": property_trace.SCRIPT_ATTRIBUTION_UNAVAILABLE_NOTE,
    }
    assert result["raw_total_events"] == 2
    assert result["filtered_total_events"] == 2
    assert result["returned"] == 2
    assert result["events"], "unfiltered events must survive an ignored filter"
    assert all("script_url" not in event for event in result["events"])
    assert result["coverage"]["script_attribution"] == {
        "available": False,
        "keys": [],
        "note": property_trace.SCRIPT_ATTRIBUTION_UNAVAILABLE_NOTE,
    }


async def test_script_filter_applies_and_emits_script_url_per_event(monkeypatch, tmp_path):
    _prepare_run(monkeypatch, tmp_path, ATTRIBUTED_EVENTS)

    result = await trace.trace_property_access(
        action="stop", mode="sequence", script_url_pattern="**/app.js"
    )

    assert result["script_filter"] == {
        "applied": True,
        "pattern": "**/app.js",
        "note": None,
    }
    assert result["raw_total_events"] == 2
    assert result["filtered_total_events"] == 1
    assert [event["script_url"] for event in result["events"]] == [
        "https://cdn.test/app.js"
    ]
    assert result["coverage"]["script_attribution"]["available"] is True
    assert result["coverage"]["script_attribution"]["keys"] == ["script_url"]


async def test_script_filter_substring_pattern_when_no_star(monkeypatch, tmp_path):
    _prepare_run(monkeypatch, tmp_path, ATTRIBUTED_EVENTS)

    result = await trace.trace_property_access(
        action="stop", mode="sequence", script_url_pattern="vendor"
    )

    assert result["script_filter"]["applied"] is True
    assert result["filtered_total_events"] == 1
    assert result["events"][0]["script_url"] == "https://cdn.test/vendor.js"


async def test_script_filter_reported_even_without_events(monkeypatch, tmp_path):
    _prepare_run(monkeypatch, tmp_path, [])

    result = await trace.trace_property_access(
        action="stop", mode="summary", script_url_pattern="app.js"
    )

    assert result["mode"] == "error"
    assert result["script_filter"] == {
        "applied": False,
        "pattern": "app.js",
        "note": property_trace.SCRIPT_ATTRIBUTION_UNAVAILABLE_NOTE,
    }
    assert result["coverage"]["script_attribution"]["available"] is False


async def test_script_filter_absent_keeps_legacy_result_shape(monkeypatch, tmp_path):
    _prepare_run(monkeypatch, tmp_path, NATIVE_EVENTS)

    result = await trace.trace_property_access(action="stop", mode="summary")

    assert result["script_filter"] == {"applied": False, "pattern": None, "note": None}
    assert result["total_events"] == 2
    assert result["by_object"] == {"navigator": 1, "canvas": 1}
    # existing parameters keep working next to the new one
    filtered = await trace.trace_property_access(
        action="stop", mode="summary", filter_object="canvas"
    )
    assert filtered["total_events"] == 1
    assert filtered["filtered_total_events"] == 1


def test_matches_script_url_glob_vs_substring():
    assert property_trace.matches_script_url(
        "**/vm-bundle*.js", "https://x.test/a/vm-bundle.min.js"
    )
    assert not property_trace.matches_script_url(
        "**/vm-bundle*.js", "https://x.test/a/other.js"
    )
    # a single star does not cross a path separator; ** does
    assert not property_trace.matches_script_url(
        "https://cdn.test/*", "https://cdn.test/a/b.js"
    )
    assert property_trace.matches_script_url(
        "https://cdn.test/**", "https://cdn.test/a/b.js"
    )
    # no star = plain substring
    assert property_trace.matches_script_url("cdn.test/app", "https://cdn.test/app.js")
    assert not property_trace.matches_script_url(
        "cdn.test/app", "https://other.test/app.js"
    )
    assert property_trace.matches_script_url("", "https://any.test/app.js")
    assert not property_trace.matches_script_url("app", None)


def test_script_attribution_ignores_the_native_site_field():
    """``s`` is a native injection site, never a page script."""
    native = {"o": "canvas", "p": "getContext", "s": "canvas.getContext@x.cpp"}
    assert property_trace.script_url_of_event(native) is None
    assert property_trace.script_attribution_keys([native]) == []
    assert property_trace.script_attribution([native])["available"] is False

    assert property_trace.script_url_of_event({"script_url": "https://a.test/b.js"}) == (
        "https://a.test/b.js"
    )
    assert property_trace.script_attribution_keys([{"script_url": "https://a/b.js"}]) == [
        "script_url"
    ]
    assert property_trace.script_attribution([{"script_url": "https://a/b.js"}]) == {
        "available": True,
        "keys": ["script_url"],
        "note": None,
    }


def test_filter_events_by_script_url_only_keeps_attributed_matches():
    events = [
        {"o": "a", "p": "b", "script_url": "https://cdn.test/app.js"},
        {"o": "c", "p": "d", "script_url": "https://cdn.test/vendor.js"},
        {"o": "e", "p": "f"},
    ]

    kept = property_trace.filter_events_by_script_url(events, "app.js")

    assert [event["o"] for event in kept] == ["a"]
