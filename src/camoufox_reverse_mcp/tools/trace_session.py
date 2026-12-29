from __future__ import annotations

import os
import pathlib
import stat
import tempfile
import time

from ..property_trace import CACHE_DIR
from ..server import browser_manager, mcp
from ..utils.evidence import resolve_output_path

_TRACES: dict[str, object] = {}


@mcp.tool()
async def trace_session(
    action: str = "status",
    screenshots: bool = True,
    snapshots: bool = True,
    sources: bool = True,
    path: str | None = None,
    overwrite: bool = False,
) -> dict:
    """Record a Playwright trace of the current browser context.

    Firefox has no CDP, so there is no pause/step debugger here. A trace is the
    supported way to get a replayable record: DOM snapshots, network activity,
    console output and source locations, packaged as a `.zip` for
    `trace.playwright.dev` or `playwright show-trace`.

    Args:
        action: "start" begin recording, "stop" write the archive, "status"
            report whether a recording is active.
        screenshots: Include screenshots in the trace (default True).
        snapshots: Include DOM snapshots (default True).
        sources: Include source files (default True).
        path: Destination `.zip` inside workspace / --output-dir for
            action="stop"; defaults to a 0600 file inside the private MCP cache.
        overwrite: Replace an existing regular file when `path` is given
            (default False).

    Returns:
        dict with the recording state, and on stop the archive path and size.
    """
    if action not in ("start", "stop", "status"):
        return {"error": "action must be one of: start, stop, status"}

    ctx = browser_manager.contexts.get("default")
    if ctx is None:
        return {"error": "no browser context available; launch the browser first"}

    note = None
    if _TRACES and _TRACES.get("context") is not ctx:
        # The browser was relaunched: the recording ended with its old context.
        _TRACES.clear()
        note = "the browser context changed since start; that recording was lost"

    if action == "status":
        return {"recording": bool(_TRACES), **({"note": note} if note else {})}

    if action == "start":
        if _TRACES:
            return {"recording": True, "note": "a trace is already being recorded"}
        try:
            await ctx.tracing.start(screenshots=screenshots, snapshots=snapshots, sources=sources)
        except Exception as e:
            return {"error": str(e)}
        _TRACES["started_at"] = time.time()
        _TRACES["context"] = ctx
        return {"recording": True, "options": {"screenshots": screenshots,
                                               "snapshots": snapshots, "sources": sources},
                **({"note": note} if note else {})}

    if not _TRACES:
        return {"error": note or "no trace is being recorded; call action='start' first"}

    if path is not None:
        try:
            # Validate confinement, non-symlink, and overwrite BEFORE stopping active trace!
            resolve_output_path(path, overwrite=overwrite, create_parents=False)
            dest = resolve_output_path(path, overwrite=overwrite, create_parents=True)
        except Exception as e:
            return {"error": str(e)}
    else:
        trace_dir = CACHE_DIR / "playwright-traces"
        trace_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(trace_dir, 0o700)
        except OSError:
            pass
        dest = pathlib.Path(os.path.realpath(trace_dir)) / (
            f"mcp-trace-{int(time.time() * 1000)}-{os.getpid()}.zip"
        )

    fd, tmp_zip = tempfile.mkstemp(prefix=".mcp_trace_", suffix=".zip", dir=str(dest.parent))
    os.close(fd)
    try:
        try:
            os.chmod(tmp_zip, 0o600)
        except OSError:
            pass
        await ctx.tracing.stop(path=tmp_zip)
        _TRACES.clear()

        try:
            st = os.lstat(dest)
        except FileNotFoundError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                raise ValueError(f"{dest} is a symlink; refusing to overwrite symlink")
            if stat.S_ISDIR(st.st_mode):
                raise IsADirectoryError(f"{dest} is a directory, not a file")
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"{dest} is not a regular file")
            if not overwrite and path is not None:
                raise FileExistsError(f"{dest} already exists; pass overwrite=true to replace it")
        try:
            os.chmod(tmp_zip, 0o600)
        except OSError:
            pass
        os.replace(tmp_zip, dest)
    except Exception as e:
        _TRACES.clear()
        try:
            if os.path.exists(tmp_zip):
                os.unlink(tmp_zip)
        except OSError:
            pass
        return {"error": str(e)}

    size = dest.stat().st_size if dest.exists() else 0
    return {
        "recording": False,
        "path": str(dest),
        "bytes": size,
        "open_with": "https://trace.playwright.dev/ (drag the zip there) or "
                     f"`playwright show-trace {dest}`",
    }
