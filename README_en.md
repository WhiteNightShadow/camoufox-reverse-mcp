# camoufox-reverse-mcp

[![Release](https://img.shields.io/github/v/release/WhiteNightShadow/camoufox-reverse-mcp)](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/releases/latest)
[![CI](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[中文](README.md) | [English](README_en.md)

An MCP server built on the [Camoufox](https://github.com/daijro/camoufox) anti-detection browser, designed for JavaScript reverse engineering. AI coding assistants (Claude Code, Cursor, Cline, etc.) use it to analyze API parameters and JS files, hook functions, intercept network traffic, investigate JSVMP, and verify signing code offline.

[Tool reference](docs/TOOLS_en.md) | [JSVMP playbook](docs/JSVMP_PLAYBOOK.md) | [General capture](docs/GENERAL_COLLECTION.md) | [Changelog](CHANGELOG_en.md)

## Features

- **Anti-detection browser**: Camoufox changes fingerprints in C++ rather than through page-level JS patches, and BrowserForge generates them from real-world traffic distributions.
- **Runtime analysis**: network capture, script search, function hooks and JS execution. Hooks and JS execution can target the main world and specific frames.
- **JSVMP investigation**: runtime probes and source instrumentation. With the [custom browser build](https://github.com/WhiteNightShadow/camoufox-reverse), property access can also be traced in native Gecko code without rewriting page JS.
- **Verifiable results**: check a signer offline against samples and find the first differing character. Captured requests can be compared and exported.

## Before You Use It

- Use it only on targets you own or are authorized to test.
- MCP clients can read and change browser data, including cookies and local storage. Do not sign in to accounts you do not want the client to reach.
- Anti-detection does not mean undetectable. Pages can still observe hooks, environment differences and timing, so verify each site with real samples.
- Engine tracing (`enable_trace=True`) temporarily disables the Firefox content sandbox. Normal launches are unaffected.

## Requirements

- Python 3.10 or later on macOS, Linux or Windows
- An MCP client with stdio support. Tool schemas work with strict providers such as Moonshot/Kimi.
- The Camoufox browser, about 1.3 GB to download and about 2.5 GB unpacked on macOS

## Quick Start

### Option 1: Install via AI Chat (Recommended)

Paste the following into your AI coding tool's chat (Cursor / Claude Code / Codex, etc.):

```
Please install this MCP tool: camoufox-reverse-mcp
Project URL: https://github.com/WhiteNightShadow/camoufox-reverse-mcp
```

The AI will automatically clone, install dependencies, and configure the MCP server.

### Option 2: Manual Installation

Use this if you already have a Python environment or want to change the code.

```bash
git clone https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git
cd camoufox-reverse-mcp
pip install -e .
python -m camoufox fetch
```

The last command downloads the browser. If you skip it, the first `launch_browser` downloads it and returns only when that finishes, about 4 minutes in our test, so your client may time out first.

Add this to your client's MCP configuration, such as `.cursor/mcp.json` for Cursor or a project `.mcp.json` for Claude Code:

```json
{
  "mcpServers": {
    "camoufox-reverse": {
      "command": "python",
      "args": ["-m", "camoufox_reverse_mcp"]
    }
  }
}
```

`python` must be the interpreter you installed into.

### Option 3: uvx (no clone, pin a version)

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and git first, then run these once in a terminal:

```bash
uvx --from "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3" camoufox-reverse-mcp --version
uvx --from "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3" camoufox fetch
```

The first command downloads the dependencies and confirms the version, which keeps your client from timing out on the first start. The second downloads the browser into your user cache, so clearing uvx environments does not remove it.

Add this to your client's MCP configuration:

```json
{
  "mcpServers": {
    "camoufox-reverse": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3",
        "camoufox-reverse-mcp"
      ]
    }
  }
}
```

Claude Code can add it with one command:

```bash
claude mcp add --scope user camoufox-reverse -- uvx --from "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3" camoufox-reverse-mcp
```

<details>
<summary>Updating and persistent installs</summary>

**Updating**: find the latest tag on [Releases](https://github.com/WhiteNightShadow/camoufox-reverse-mcp/releases), change `@v1.14.3` in the configuration to it, and restart your client. A tag never moves on its own. Without `@v1.14.3`, every start follows the latest commit on main, which is not recommended for daily use. If `check_environment` reports a missing browser, run `camoufox fetch` again with the new tag.

**Persistent install**: set `command` to `camoufox-reverse-mcp` and leave out `args`. Fetch the browser with the `uvx ... camoufox fetch` command above, because both setups share the same browser.

```bash
uv tool install "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@v1.14.3"
uv tool install --force "git+https://github.com/WhiteNightShadow/camoufox-reverse-mcp.git@<new-tag>"
```

The second command updates it. `uv tool upgrade` does not move a pinned tag, so reinstall with `--force`.

</details>

### Check the Install

Restart your client, then enter:

```
Use camoufox-reverse to open https://example.com, capture the network requests, and tell me the page title and how many requests were made
```

The client should launch the browser and return the title `Example Domain`. If something fails, ask the AI to call `check_environment`, which reports the state of the dependencies and the browser.

## Tools

44 tools in 10 groups. See the [tool reference](docs/TOOLS_en.md) for details and usage scenarios.

| Group | Count | What it covers |
|---|---:|---|
| [Browser Control](docs/TOOLS_en.md#browser-control) | 10 | Launch, navigate, screenshot, snapshot, click, type |
| [JS Execution & Debugging](docs/TOOLS_en.md#js-execution--debugging) | 2 | Run JS in the isolated context or the page main world, record replayable sessions |
| [Script Analysis](docs/TOOLS_en.md#script-analysis) | 2 | List, read and save scripts, search code |
| [Hooking & Tracing](docs/TOOLS_en.md#hooking--tracing) | 5 | Function hooks and traces, preset hooks, console logs |
| [Network Analysis](docs/TOOLS_en.md#network-analysis) | 10 | Capture, intercept, initiator stacks, compare, replay, export |
| [JSVMP Reverse Analysis](docs/TOOLS_en.md#jsvmp-reverse-analysis) | 4 | Runtime probes, source instrumentation, state-level capture, environment fingerprints and bundles |
| [Firefox RDP Debugging](docs/TOOLS_en.md#firefox-rdp-debugging) | 1 | Real breakpoints, stepping, call stacks, scopes, paused-frame evaluation, request breakpoints (native Firefox RDP, no CDP needed) |
| [Cookies & Storage](docs/TOOLS_en.md#cookies--storage) | 4 | Cookies, storage, browser state import and export |
| [Verification & Environment](docs/TOOLS_en.md#verification--environment) | 3 | Offline signer checks, self-check, residual cleanup |
| [Native PropertyTracer](docs/TOOLS_en.md#native-propertytracer) | 3 | Native Gecko property tracing, needs the custom browser build |

## Server Options

Put them after the start command. With uvx, put them after `camoufox-reverse-mcp`:

```json
"args": ["-m", "camoufox_reverse_mcp", "--headless", "--proxy", "http://127.0.0.1:7890"]
```

| Option | Description |
|---|---|
| `--headless` | Run headless |
| `--proxy <url>` | Proxy URL, for example `http://127.0.0.1:7890` |
| `--geoip` | Infer geolocation from the proxy |
| `--humanize` | Humanize mouse movement |
| `--os <system>` | OS fingerprint to emulate: `auto`, `windows`, `macos` or `linux`. Default `auto` |
| `--locale <locale>` | Browser locale, for example `en-US`. Default `auto` |
| `--block-images` | Do not load images |
| `--block-webrtc` | Block WebRTC |
| `--output-dir <dir>` | Additional allowed root directory for tool file I/O (repeatable; defaults to the server working directory; also reads `CAMOUFOX_MCP_OUTPUT_DIR`) |
| `--allow-any-path` | Disable working-directory confinement for tool file I/O (symlinks are still rejected; not recommended) |
| `--version` | Print the version and exit |

> **Note**: Arguments passed to `launch_browser` take priority. Anything left out uses these options.

## Documentation

| Document | Contents |
|---|---|
| [Tool reference](docs/TOOLS_en.md) | All tools, usage scenarios, architecture |
| [JSVMP playbook](docs/JSVMP_PLAYBOOK.md) (Chinese) | Anti-bot type identification and workflow |
| [General capture](docs/GENERAL_COLLECTION.md) (Chinese) | Capture behavior, limits and examples |
| [Real source validation](docs/REAL_SOURCE_VALIDATION.md) (Chinese) | Hands-on records with real upstream source |
| [Research and validation](docs/RESEARCH_AND_VALIDATION.md) (Chinese) | Public approaches compared and agent validation method |

## Changelog

- **v1.14.3** (2026-12-30): defense-in-depth file I/O hardening (#36 & #37, CWE-22 / CWE-59 / CWE-73) — enforces full lexical-ancestor symlink/NTFS-junction rejection (blocking ancestor-bounce and root-pointing symlinks), denies reads/writes inside `.git` VCS metadata (case-insensitive and Windows trailing-dot normalized), and removes out-of-root `realpath`/existence disclosure oracles; switches `import_state` to `O_NOFOLLOW` in-memory pre-read before `_ensure_browser()`, hardens `query_trace_file` inside `CACHE_DIR` with `O_NOFOLLOW`, removes `expandvars` in `debugger_rdp_tools`, preserves `trace_session(path="")` compatibility, and honors process `umask`/restrictive modes thread-safely on atomic overwrite. [Notes](docs/releases/v1.14.3.md)
- **v1.14.2** (2026-12-30): security hardening for #36 (CWE-22 / CWE-59) — confines tool-controlled file reads and writes through `utils/evidence.py` to the server working directory by default (extensible via `--output-dir <dir>`, while `query_trace_file` remains confined to the private `CACHE_DIR` trace cache), rejects `../` traversal, outside absolute paths, symlink targets, and symlinked parent directories **before** creating any directories, defaults existing-file overwrite to `overwrite=False`, and enforces `0600` permissions on `export_state`, sensitive `export_network_capture`, and `trace_session` archives. [Notes](docs/releases/v1.14.2.md)
- **v1.14.1** (2026-12-17): fixes the dead end and call-order sensitivity in `launch_browser` when the browser is still connected but every tab has crashed or closed — it now consistently heals in-place in the active context (`_heal_missing_page()`, re-attaching listeners and routes and returning `already_running` + `healed_page=True` while preserving cookies, capture buffers, and `session_epoch`), handles page `"crash"` events before `is_closed()` flips, keeps `_session_is_usable()` strictly read-only and idempotent, and relaunches (`recovered_stale_session=True`) only when disconnected or healing fails. [Notes](docs/releases/v1.14.1.md)
- **v1.14.0** (2026-12-07): adds `replay_request` (44 tools in total) to replay captured or explicit requests with edited query params / headers / cookie / body and optional named TLS/HTTP2 fingerprints (`impersonate` via `curl_cffi`); `cookies` gains zero-secret `action="summary"`; `list_network_requests` exposes bounded `query_params`, `query_param_multi`, and `full_url`; `launch_browser` / `navigate` report live capture buffer status and `session_epoch`; `evaluate_js` reports `realm` diagnostics with opt-out `measure_realm=False`; `trace_property_access` adds `script_url_pattern`. [Notes](docs/releases/v1.14.0.md)
- **v1.13.1** (2026-11-25): `list_network_requests` (and `wait_for` request summaries) no longer truncates `url` silently — long URLs end with `…` and expose `url_truncated` / `url_length`, so a cut query tail can no longer be read as a missing parameter; the docstring now requires `get_network_request` for the complete URL before reading parameters, signatures or tokens. [Notes](docs/releases/v1.13.1.md)
- **v1.13.0** (2026-11-24): adds `extract_script` to extract `fetch`+`eval` SDK payloads from captured JSON responses to disk (43 tools in total); `evaluate_js` gains `output_file` (UTF-8 / Base64 atomic evidence persistence); `cookies(action="header")` exports RFC 6265-scoped `Cookie` headers with `0600` file output; `wait_for` adds `mode="request"` for settled captured requests; fixes dead-session `already_running` wedges and `rdp_debugger` initial-tab races. [Notes](docs/releases/v1.13.0.md)
- **v1.12.0** (2026-11-20): `instrumentation` gains `inject` for source-level regex insertion (modern JS validation, literal/template guards and `case` label shifting); `intercept_request` accepts `mock_response.body_file` re-read per request; `rdp_debugger` supports `url_pattern` + `find` pattern breakpoints across reloads. [Notes](docs/releases/v1.12.0.md)
- **v1.11.1** (2026-11-15): skips the two POSIX Unix-socket path tests on Windows CI and aligns release note validation with the automated release workflow. [Notes](docs/releases/v1.11.1.md)
- **v1.11.0** (2026-11-15): adds `rdp_debugger` over Firefox's native RDP for real breakpoints, stepping, call stacks, scopes, paused-frame evaluation and pre-request breakpoints; shares `launch_browser` fingerprint/proxy/active-build settings and supports 0700 Unix sockets on macOS/Linux (42 tools in total). [Notes](docs/releases/v1.11.0.md)

See [CHANGELOG_en.md](CHANGELOG_en.md) for every version.

## Community Contributors

- [@tuntun1337](https://github.com/tuntun1337) — strict JSON Schema compatibility
- [@Code-xy](https://github.com/Code-xy) — Windows engine-trace diagnosis and validation
- [@Moojing-jianchuan](https://github.com/Moojing-jianchuan) — JSVMP execution-site requirements and analysis materials, `tap_stage_calls` stage taps and `inject` regex insertion for `instrumentation`, `stage_break` and `trace_session`, `body_file` mocks for `intercept_request`, `extract_script` payload extraction and generic evidence I/O (`evaluate_js` / `cookies` / `wait_for`), `replay_request` dual-transport replay, cookie summaries, structured query params, `session_epoch` and `evaluate_js` realm diagnostics, `list_network_requests` URL truncation observability, stale-session recovery and `rdp_debugger` Firefox RDP debugging, and the #19–#25 reports addressed in v1.10.0
- [@dsaw1111](https://github.com/dsaw1111) — Camoufox 152 version-gap and PropertyTracer upgrade request
- [@chung1912](https://github.com/chung1912) — `uvx` install suggestion and `uv tool install` setup
- [@tunguyen1993](https://github.com/tunguyen1993) — `script_url` escaping report and fix for `hook_jsvmp_interpreter`
- [@yeanhoo](https://github.com/yeanhoo) (`petuniayan`) — `save_path` path traversal and parent-directory creation security report (#36)
- [@TianYu-0829](https://github.com/TianYu-0829) — `compare_env` file-write confinement security report (#37)

## Feedback / Contact

Hit a bug, want a new hook preset, or just want to chat about JS reverse engineering? Add me on WeChat:

- **WeChat ID**: `han8888v8888`

> Please note "camoufox-reverse" in your friend request.

## License

[MIT](LICENSE)
