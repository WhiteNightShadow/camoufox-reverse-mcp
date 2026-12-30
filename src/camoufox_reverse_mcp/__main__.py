import argparse
import os

# CRITICAL: import camoufox BEFORE entering asyncio event loop.
# camoufox/__init__.py imports playwright.sync_api at top level.
# If that import happens inside a running asyncio loop (e.g. when
# launch_browser lazily triggers `from camoufox.async_api import ...`),
# Playwright's sync bootstrap deadlocks for 60s+.
# Pre-importing here ensures the module is cached in sys.modules
# before FastMCP starts its event loop.
import camoufox  # noqa: F401

from . import __version__
from .server import mcp
from ._playwright_patch import patch_playwright_pageerror
from ._stdio_guard import reserve_stdout_for_protocol
from .utils.evidence import (
    _env_allow_any,
    _env_extra_root_strings,
    configure_allowed_roots,
    get_allowed_roots,
)


def main():
    parser = argparse.ArgumentParser(description="Camoufox Reverse Engineering MCP Server")
    parser.add_argument("--version", action="version",
                        version=f"camoufox-reverse-mcp {__version__}")
    parser.add_argument("--proxy", type=str, help="Proxy server URL (e.g. http://127.0.0.1:7890)")
    parser.add_argument("--headless", action="store_true", help="Run in headless mode")
    parser.add_argument("--os", type=str, default="auto",
                        choices=["auto", "windows", "macos", "linux"],
                        help="OS fingerprint to emulate (default: auto-detect host OS)")
    parser.add_argument("--locale", type=str, default="auto",
                        help="Browser locale, e.g. zh-CN, en-US (default: auto-detect)")
    parser.add_argument("--geoip", action="store_true", help="Enable GeoIP inference from proxy")
    parser.add_argument("--humanize", action="store_true", help="Enable humanized mouse movement")
    parser.add_argument("--block-images", action="store_true", help="Block image loading")
    parser.add_argument("--block-webrtc", action="store_true", help="Block WebRTC")
    parser.add_argument(
        "--output-dir",
        action="append",
        default=None,
        metavar="DIR",
        help=(
            "Additional allowed root directory for tool file I/O (repeatable; "
            "default confines paths to the server working directory; also reads CAMOUFOX_MCP_OUTPUT_DIR)"
        ),
    )
    parser.add_argument(
        "--allow-any-path",
        action="store_true",
        default=False,
        help="Disable working-directory path confinement for tool file I/O (not recommended)",
    )
    args = parser.parse_args()

    allow_any = bool(args.allow_any_path or _env_allow_any())
    try:
        if allow_any:
            configure_allowed_roots(None, allow_any=True)
        elif args.output_dir is not None:
            configure_allowed_roots(
                [os.getcwd(), *args.output_dir, *_env_extra_root_strings()],
                allow_any=False,
            )
        else:
            configure_allowed_roots(None, allow_any=False)
            get_allowed_roots()
    except ValueError as exc:
        parser.error(str(exc))

    # Fix the Playwright Firefox-driver pageError crash (issue #5) before the
    # browser is ever launched. No-op on Playwright versions without the bug.
    patch_playwright_pageerror()

    from .browser import BrowserManager
    BrowserManager.default_config = {
        "proxy": {"server": args.proxy} if args.proxy else None,
        "headless": args.headless,
        "os": args.os,
        "locale": args.locale,
        "geoip": args.geoip,
        "humanize": args.humanize,
        "block_images": args.block_images,
        "block_webrtc": args.block_webrtc,
    }

    reserve_stdout_for_protocol()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
