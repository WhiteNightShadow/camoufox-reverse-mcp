"""Security regression tests for Issue #36 (CWE-22 path traversal / auto-mkdir & CWE-59 symlinks)."""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from camoufox_reverse_mcp import __main__ as entry
from camoufox_reverse_mcp.property_trace import CACHE_DIR
from camoufox_reverse_mcp.tools import (
    debugger_rdp,
    debugging,
    instrumentation,
    jsvmp,
    network,
    script_analysis,
    storage,
    trace,
    trace_session,
)
from camoufox_reverse_mcp.utils.evidence import (
    configure_allowed_roots,
    get_allowed_roots,
    resolve_input_path,
    resolve_output_path,
    write_text_evidence,
)


def _use_zero_config_cwd(monkeypatch, work: Path) -> None:
    """Switch CWD to ``work`` and activate zero-config production confinement."""
    monkeypatch.delenv("CAMOUFOX_MCP_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("CAMOUFOX_MCP_ALLOW_ANY_PATH", raising=False)
    monkeypatch.chdir(work)
    configure_allowed_roots(None, allow_any=False)


async def test_export_state_blocks_issue36_traversal_without_mkdir_or_browser_touch(
    monkeypatch, tmp_path
):
    work = tmp_path / "workspace"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    _use_zero_config_cwd(monkeypatch, work)

    roots, allow_any = get_allowed_roots()
    assert allow_any is False
    assert roots == [work.resolve()]

    get_page = AsyncMock()
    monkeypatch.setattr(storage.browser_manager, "get_active_page", get_page)

    escape_rel = "../outside/auto_created_dir/poc.json"
    escape_abs = str(outside / "abs_created_dir" / "poc.json")
    for payload in (
        "../../../../../../etc/passwd",
        "../../tmp/poc.txt",
        escape_rel,
        escape_abs,
    ):
        res = await storage.export_state(payload)
        assert "error" in res, payload
        assert "outside allowed directory roots" in res["error"], res["error"]

    # Zero browser side effects and zero auto-mkdir outside the workspace!
    assert get_page.await_count == 0
    assert not (outside / "auto_created_dir").exists()
    assert not (outside / "abs_created_dir").exists()


async def test_export_state_writes_0600_inside_workspace_and_guards_overwrite(
    monkeypatch, tmp_path
):
    work = tmp_path / "workspace"
    work.mkdir()
    _use_zero_config_cwd(monkeypatch, work)

    state_obj = {
        "cookies": [{"name": "sid", "value": "secret", "domain": ".example.com", "path": "/"}],
        "origins": [{"origin": "https://example.com", "localStorage": [{"name": "k", "value": "v"}]}],
    }
    ctx = SimpleNamespace(storage_state=AsyncMock(return_value=state_obj))
    page = SimpleNamespace(context=ctx)
    monkeypatch.setattr(storage.browser_manager, "get_active_page", AsyncMock(return_value=page))

    res = await storage.export_state("exports/state.json")
    assert res["status"] == "exported"
    saved = work / "exports" / "state.json"
    assert saved.is_file()
    assert json.loads(saved.read_text(encoding="utf-8")) == state_obj
    if os.name != "nt":
        assert stat.S_IMODE(saved.stat().st_mode) == 0o600

    # Second call without overwrite=True must refuse before touching storage_state again.
    dup = await storage.export_state("exports/state.json")
    assert "error" in dup and "already exists" in dup["error"]
    assert ctx.storage_state.await_count == 1

    state_obj["cookies"][0]["value"] = "rotated"
    replaced = await storage.export_state("exports/state.json", overwrite=True)
    assert replaced["status"] == "exported"
    assert json.loads(saved.read_text(encoding="utf-8"))["cookies"][0]["value"] == "rotated"


async def test_symlink_leaf_and_symlink_parent_escape_are_rejected(monkeypatch, tmp_path):
    if not hasattr(os, "symlink"):
        pytest.skip("symlinks unavailable")
    work = tmp_path / "workspace"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    secret = outside / "victim.txt"
    secret.write_text("UNTOUCHED", encoding="utf-8")

    try:
        os.symlink(secret, work / "leaf_link.json")
        os.symlink(outside / "dangling_target.json", work / "dangling_link.json")
        os.symlink(outside, work / "dir_link")
    except OSError:
        pytest.skip("symlinks require elevated privileges on this runner")

    _use_zero_config_cwd(monkeypatch, work)

    ctx = SimpleNamespace(storage_state=AsyncMock(return_value={"cookies": [], "origins": []}))
    monkeypatch.setattr(
        storage.browser_manager,
        "get_active_page",
        AsyncMock(return_value=SimpleNamespace(context=ctx)),
    )

    for bad in ("leaf_link.json", "dangling_link.json", "dir_link/new_sub/pwn.json"):
        res = await storage.export_state(bad, overwrite=True)
        assert "error" in res, bad

    assert secret.read_text(encoding="utf-8") == "UNTOUCHED"
    assert not (outside / "dangling_target.json").exists()
    assert not (outside / "new_sub").exists()


def test_env_vars_in_caller_paths_are_never_expanded(monkeypatch, tmp_path):
    work = tmp_path / "workspace"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    _use_zero_config_cwd(monkeypatch, work)
    monkeypatch.setenv("CAMOUFOX_SECRET_TARGET", str(outside))

    resolved = resolve_output_path("$CAMOUFOX_SECRET_TARGET/note.txt", create_parents=False)
    assert resolved == (work / "$CAMOUFOX_SECRET_TARGET" / "note.txt").resolve()
    assert not (outside / "note.txt").exists()


async def test_all_file_io_tools_enforce_workspace_confinement(monkeypatch, tmp_path):
    work = tmp_path / "workspace"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    outside_file = outside / "secret.js"
    outside_file.write_text("const SECRET = 1;", encoding="utf-8")
    _use_zero_config_cwd(monkeypatch, work)

    # 1. import_state
    ensure = AsyncMock()
    monkeypatch.setattr(storage.browser_manager, "_ensure_browser", ensure)
    bad_import = await storage.import_state("../outside/secret.js")
    assert "error" in bad_import and ensure.await_count == 0

    # 2. scripts(action='save') — traversal blocked + inline:<idx> & parameterized fetch work
    get_page = AsyncMock()
    monkeypatch.setattr(script_analysis.browser_manager, "get_active_page", get_page)
    bad_script = await script_analysis.scripts(
        action="save", url="https://ex.test/app.js", save_path="../outside/sub/app.js"
    )
    assert "error" in bad_script and get_page.await_count == 0
    assert not (outside / "sub").exists()

    fake_page = SimpleNamespace(evaluate=AsyncMock(return_value="console.log('inline0');"))
    monkeypatch.setattr(
        script_analysis.browser_manager, "get_active_page", AsyncMock(return_value=fake_page)
    )
    ok_inline = await script_analysis.scripts(
        action="save", url="inline:0", save_path="saved/inline0.js"
    )
    assert ok_inline["status"] == "saved"
    assert (work / "saved" / "inline0.js").read_text(encoding="utf-8") == "console.log('inline0');"
    dup_inline = await script_analysis.scripts(
        action="save", url="inline:0", save_path="saved/inline0.js"
    )
    assert "error" in dup_inline and "already exists" in dup_inline["error"]

    # 3. compare_env(output_path=...)
    monkeypatch.setattr(jsvmp.browser_manager, "get_active_page", get_page)
    bad_env = await jsvmp.compare_env(output_path="../outside/env_dir/env.json")
    assert "error" in bad_env and get_page.await_count == 0
    assert not (outside / "env_dir").exists()

    # 4. instrumentation(action='rewrite_source') — source_path, output_path, and overwrite
    bad_src = await instrumentation.instrumentation(
        "rewrite_source", source_path=str(outside_file), output_path="out.js"
    )
    assert "error" in bad_src and "outside allowed directory roots" in bad_src["error"]
    bad_out = await instrumentation.instrumentation(
        "rewrite_source",
        source="var u = navigator.userAgent;",
        output_path="../outside/inst_dir/out.js",
    )
    assert "error" in bad_out and not (outside / "inst_dir").exists()

    ok_rw = await instrumentation.instrumentation(
        "rewrite_source",
        source="var u = navigator.userAgent;",
        output_path="inst/out.js",
    )
    assert ok_rw["status"] == "rewritten"
    dup_rw = await instrumentation.instrumentation(
        "rewrite_source",
        source="var u = navigator.platform;",
        output_path="inst/out.js",
    )
    assert "error" in dup_rw and "already exists" in dup_rw["error"]
    rep_rw = await instrumentation.instrumentation(
        "rewrite_source",
        source="var u = navigator.platform;",
        output_path="inst/out.js",
        overwrite=True,
    )
    assert rep_rw["status"] == "rewritten"

    # 5. intercept_request mock_response.body_file
    routes: dict = {}

    async def add_route(pat, handler):
        routes[pat] = handler

    route_page = SimpleNamespace(route=add_route)
    monkeypatch.setattr(
        network.browser_manager, "get_active_page", AsyncMock(return_value=route_page)
    )
    bad_mock = await network.intercept_request(
        "**/sdk.js", action="mock", mock_response={"body_file": str(outside_file)}
    )
    assert "error" in bad_mock and routes == {}

    # 6. export_network_capture & save_response_body
    from collections import deque

    old_reqs = network.browser_manager._network_requests
    try:
        network.browser_manager._network_requests = deque(
            [
                {
                    "id": 77,
                    "url": "https://example.com/a.js?token=abc",
                    "method": "GET",
                    "status": 200,
                    "response_body": "var ok = 1;",
                    "response_body_encoding": "utf-8",
                    "response_body_total_bytes": 11,
                    "response_headers": {"content-type": "application/javascript"},
                }
            ],
            maxlen=2000,
        )
        bad_cap = await network.export_network_capture("../outside/cap_dir/cap.json")
        assert "error" in bad_cap and not (outside / "cap_dir").exists()
        ok_cap = await network.export_network_capture("caps/sens.json", include_sensitive=True)
        assert ok_cap["status"] == "exported"
        if os.name != "nt":
            assert stat.S_IMODE((work / "caps" / "sens.json").stat().st_mode) == 0o600

        bad_body = await network.save_response_body(77, "../outside/body_dir/a.js")
        assert "error" in bad_body and not (outside / "body_dir").exists()
    finally:
        network.browser_manager._network_requests = old_reqs

    # 7. evaluate_js(output_file=...), cookies(action='header', output_file=...), extract_script
    bad_eval = await debugging.evaluate_js("'hi'", output_file="../outside/eval_dir/x.txt")
    assert bad_eval["type"] == "error" and not (outside / "eval_dir").exists()

    bad_cookie = await storage.cookies(
        action="header", url="https://example.com/", output_file="../outside/ck_dir/c.txt"
    )
    assert "error" in bad_cookie and not (outside / "ck_dir").exists()

    bad_extract = await network.extract_script(
        body='{"code":"var a=1;"}', json_path="code", output_file="../outside/ex_dir/a.js"
    )
    assert "error" in bad_extract and not (outside / "ex_dir").exists()

    # 8. rdp_debugger(action='source', save_path=...)
    prev_dbg = debugger_rdp._STATE.get("dbg")
    fake_dbg = SimpleNamespace(
        thread="thread1",
        resolve_sources=AsyncMock(),  # should never be called when save_path fails validation
    )
    try:
        debugger_rdp._STATE["dbg"] = fake_dbg
        with pytest.raises(debugger_rdp.RdpError, match="outside allowed directory roots"):
            await debugger_rdp.rdp_debugger(
                action="source", source="s1", save_path="../outside/rdp_dir/s.js"
            )
        assert not (outside / "rdp_dir").exists()
    finally:
        debugger_rdp._STATE["dbg"] = prev_dbg

    # 9. query_trace_file rejects symlinks even inside CACHE_DIR
    if hasattr(os, "symlink"):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        link_jsonl = CACHE_DIR / f"issue36_symlink_{os.getpid()}.jsonl"
        try:
            try:
                os.symlink(outside_file, link_jsonl)
            except OSError:
                link_jsonl = None
            if link_jsonl is not None:
                q_res = await trace.query_trace_file(str(link_jsonl))
                assert q_res["mode"] == "error" and "symlink" in q_res["reason"]
        finally:
            if link_jsonl is not None and link_jsonl.is_symlink():
                link_jsonl.unlink()


async def test_trace_session_prevalidates_path_and_uses_private_cache_default(
    monkeypatch, tmp_path
):
    work = tmp_path / "workspace"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    _use_zero_config_cwd(monkeypatch, work)

    async def write_zip(*, path: str):
        Path(path).write_bytes(b"PK\x03\x04trace")

    tracing = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(side_effect=write_zip))
    ctx = SimpleNamespace(tracing=tracing)
    mgr = SimpleNamespace(contexts={"default": ctx})
    monkeypatch.setattr(trace_session, "browser_manager", mgr)
    monkeypatch.setattr(trace_session, "_TRACES", {})

    assert (await trace_session.trace_session(action="start"))["recording"] is True

    # Out-of-root stop path must be rejected BEFORE stopping or losing the active trace!
    bad_stop = await trace_session.trace_session(
        action="stop", path="../outside/trace_dir/escape.zip"
    )
    assert "error" in bad_stop
    assert tracing.stop.await_count == 0
    assert not (outside / "trace_dir").exists()
    assert (await trace_session.trace_session(action="status"))["recording"] is True

    # Valid workspace path succeeds and writes 0600 archive.
    ok_stop = await trace_session.trace_session(action="stop", path="traces/ok.zip")
    assert ok_stop["recording"] is False
    saved_zip = work / "traces" / "ok.zip"
    assert saved_zip.read_bytes() == b"PK\x03\x04trace"
    if os.name != "nt":
        assert stat.S_IMODE(saved_zip.stat().st_mode) == 0o600

    # Default path=None writes into private CACHE_DIR/playwright-traces, not shared /tmp.
    assert (await trace_session.trace_session(action="start"))["recording"] is True
    default_stop = await trace_session.trace_session(action="stop")
    default_file = Path(default_stop["path"])
    try:
        assert CACHE_DIR.resolve() in default_file.resolve().parents
        if os.name != "nt":
            assert stat.S_IMODE(default_file.stat().st_mode) == 0o600
    finally:
        if default_file.exists():
            default_file.unlink()


def test_cli_output_dir_extends_allowed_roots_without_opening_arbitrary_paths(
    monkeypatch, tmp_path
):
    work = tmp_path / "workspace"
    extra = tmp_path / "approved_exports"
    forbidden = tmp_path / "forbidden"
    work.mkdir()
    extra.mkdir()
    forbidden.mkdir()

    monkeypatch.delenv("CAMOUFOX_MCP_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("CAMOUFOX_MCP_ALLOW_ANY_PATH", raising=False)
    monkeypatch.chdir(work)
    monkeypatch.setattr(
        sys,
        "argv",
        ["camoufox-reverse-mcp", "--headless", "--output-dir", str(extra)],
    )
    monkeypatch.setattr(entry, "patch_playwright_pageerror", lambda: None)
    monkeypatch.setattr(entry, "reserve_stdout_for_protocol", lambda: None)
    monkeypatch.setattr(entry.mcp, "run", lambda **kwargs: None)

    entry.main()

    assert write_text_evidence(str(work / "in_work.txt"), "ok")["bytes"] == 2
    assert write_text_evidence(str(extra / "in_extra.txt"), "ok")["bytes"] == 2
    with pytest.raises(ValueError, match="outside allowed directory roots"):
        resolve_output_path(str(forbidden / "nope.txt"))
    with pytest.raises(FileNotFoundError):
        resolve_input_path(str(work / "missing.txt"), must_exist=True)


async def test_v1143_deep_symlink_bounce_vcs_git_and_zero_oracle_hardening(
    monkeypatch, tmp_path
):
    work = tmp_path / "workspace"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    (outside / "real_sub").mkdir()
    outside_secret = outside / "secret_target.txt"
    outside_secret.write_text("SECRET", encoding="utf-8")
    _use_zero_config_cwd(monkeypatch, work)

    # 1. .git / .GIT / trailing-dot VCS metadata protection (Issue #37 CWE-73 defense-in-depth)
    (work / ".git" / "hooks").mkdir(parents=True)
    fake_page = SimpleNamespace(
        evaluate=AsyncMock(return_value={"navigator": {}, "window": {"location": "about:blank"}})
    )
    monkeypatch.setattr(jsvmp.browser_manager, "get_active_page", AsyncMock(return_value=fake_page))
    for git_target in (".git/config", ".GIT/hooks/pre-commit", "sub/.Git/info/exclude"):
        res = await jsvmp.compare_env(output_path=git_target, overwrite=True)
        assert "error" in res and ".git" in res["error"], (git_target, res)
    # Even under --allow-any-path, .git metadata remains off-limits:
    configure_allowed_roots(None, allow_any=True)
    with pytest.raises(ValueError, match=r"\.git"):
        resolve_output_path(str(work / ".GIT" / "config"), overwrite=True, create_parents=False)
    _use_zero_config_cwd(monkeypatch, work)

    # 2. Trailing slashes and '.' / '..' pseudo-file segments rejected
    for bad_syntax in ("new_dir/", "sub/.", "sub/..", "."):
        with pytest.raises(ValueError):
            resolve_output_path(bad_syntax, create_parents=False)

    # 3. Ancestor-bounce symlink, self-root symlink, --allow-any-path deep parent symlink, & zero realpath leak
    if hasattr(os, "symlink"):
        try:
            os.symlink(work, work / "self_link")
            os.symlink(tmp_path, work / "parent_bounce")
            os.symlink(outside, outside / "ext_sym_to_outside")
            os.symlink(outside, work / "to_outside")
        except OSError:
            pytest.skip("symlinks unavailable on this runner")

        # Self-root symlink ("self_link/out.json" resolves to work/out.json, must still be rejected!)
        with pytest.raises(ValueError, match="symlink"):
            resolve_output_path("self_link/out.json", create_parents=False)
        # Ancestor-bounce ("parent_bounce/workspace/out.json" bounces out then back into work!)
        with pytest.raises(ValueError, match="symlink"):
            resolve_output_path("parent_bounce/workspace/out.json", create_parents=False)

        # Out-of-root error MUST NOT disclose resolved symlink target path!
        outside_link_probe = str(outside / "ext_sym_to_outside" / "probe.json")
        with pytest.raises(ValueError) as exc_info:
            resolve_output_path(outside_link_probe, create_parents=False)
        assert "outside allowed directory roots" in str(exc_info.value)
        assert "resolves to" not in str(exc_info.value)

        # --allow-any-path must still reject symlinked ancestor ABOVE an existing real subdirectory!
        configure_allowed_roots(None, allow_any=True)
        with pytest.raises(ValueError, match="symlink"):
            resolve_output_path(
                str(work / "to_outside" / "real_sub" / "deep_escape.txt"),
                create_parents=False,
            )
        _use_zero_config_cwd(monkeypatch, work)

    # 4. macOS / OS-level --output-dir /tmp compatibility
    tmp_sub = Path("/tmp")
    if tmp_sub.exists():
        configure_allowed_roots([str(work), "/tmp"], allow_any=False)
        resolved_tmp = resolve_output_path(
            f"/tmp/mcp_confinement_probe_{os.getpid()}.json", create_parents=False
        )
        assert resolved_tmp.name == f"mcp_confinement_probe_{os.getpid()}.json"
        _use_zero_config_cwd(monkeypatch, work)

    # 5. import_state pre-reads before _ensure_browser() and rejects non-object JSON
    ensure = AsyncMock()
    monkeypatch.setattr(storage.browser_manager, "_ensure_browser", ensure)
    missing_imp = await storage.import_state("does_not_exist.json")
    assert "error" in missing_imp and ensure.await_count == 0
    (work / "null_state.json").write_text("null", encoding="utf-8")
    null_imp = await storage.import_state("null_state.json")
    assert "error" in null_imp and "JSON object" in null_imp["error"] and ensure.await_count == 0

    # 6. debugger_rdp_tools._expand does NOT expand environment variables
    from camoufox_reverse_mcp.debugger_rdp_tools import _expand

    monkeypatch.setenv("MCP_RDP_SECRET_ENV", "/secret_ leaked_path")
    assert "secret_" not in str(_expand("$MCP_RDP_SECRET_ENV/firefox"))

    # 7. query_trace_file zero host-existence oracle outside CACHE_DIR
    q_exist = await trace.query_trace_file(str(outside_secret))
    q_missing = await trace.query_trace_file(str(outside / "no_such_file.jsonl"))
    assert q_exist == q_missing == {
        "mode": "error",
        "reason": "file_path must be a PropertyTracer JSONL under the trace cache",
    }

    # 8. trace_session(action="stop", path="") uses default private cache archive
    async def write_zip(*, path: str):
        Path(path).write_bytes(b"PK\x03\x04empty_path_ok")

    tracing = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(side_effect=write_zip))
    monkeypatch.setattr(
        trace_session, "browser_manager", SimpleNamespace(contexts={"default": SimpleNamespace(tracing=tracing)})
    )
    monkeypatch.setattr(trace_session, "_TRACES", {})
    await trace_session.trace_session(action="start")
    empty_str_stop = await trace_session.trace_session(action="stop", path="")
    assert empty_str_stop.get("recording") is False
    saved_default = Path(empty_str_stop["path"])
    try:
        assert CACHE_DIR.resolve() in saved_default.resolve().parents
    finally:
        if saved_default.exists():
            saved_default.unlink()

    # 9. write_text_evidence(overwrite=True) preserves existing restrictive 0600 mode
    strict_file = work / "strict.txt"
    write_text_evidence(str(strict_file), "v1", mode=0o600)
    write_text_evidence(str(strict_file), "v2", overwrite=True)  # default mode=0o644
    if os.name != "nt":
        assert stat.S_IMODE(strict_file.stat().st_mode) == 0o600

    # 10. instrumentation sidecar write failure rolls back newly created output_path cleanly
    rollback_out = work / "rb.js"
    sites_blocker = work / "rb.js.sites.json"
    monkeypatch.setattr(
        instrumentation,
        "_rewrite_text",
        lambda *a, **kw: {
            "rewritten": "var a = 1;",
            "stats": {"source_sites": [{"id": "s0"}]},
            "mode_used": "ast",
            "edit_count": 1,
            "error": None,
            "capped": False,
            "inject": None,
        },
    )
    orig_write = write_text_evidence

    def fail_on_sidecar(p, text, **kw):
        if str(p).endswith(".sites.json"):
            raise OSError("simulated sidecar write failure")
        return orig_write(p, text, **kw)

    import camoufox_reverse_mcp.utils.evidence as ev_mod

    monkeypatch.setattr(ev_mod, "write_text_evidence", fail_on_sidecar)
    rb_res = await instrumentation.instrumentation(
        "rewrite_source",
        source="var u = navigator.userAgent;",
        output_path=str(rollback_out),
        include_source_site=True,
    )
    assert "error" in rb_res and "simulated sidecar write failure" in rb_res["error"]
    assert not rollback_out.exists() and not sites_blocker.exists()

