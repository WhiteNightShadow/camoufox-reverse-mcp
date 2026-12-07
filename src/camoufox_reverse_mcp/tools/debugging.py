from __future__ import annotations

import asyncio
import base64 as _b64

from ..server import mcp, browser_manager
from ..utils.evidence import (
    preview,
    resolve_output_path,
    sanitize_surrogates,
    write_bytes_evidence,
)
from ..utils.frames import resolve_frame
from ..utils.worlds import evaluate_in_world


#: Isolated worlds expose a small fixed set of window own-properties (about 76
#: in current Firefox builds); the page main world additionally carries the
#: site's own globals (typically 1000+). The cut-off is a heuristic, not proof.
REALM_GLOBAL_COUNT_THRESHOLD = 300

#: Minimal realm probe. Object.getOwnPropertyNames returns names only and never
#: invokes getters, so it reads no page value and cannot run page logic.
REALM_PROBE_JS = (
    "(() => {"
    " try {"
    "  const w = (typeof window !== 'undefined' && window) ? window : globalThis;"
    "  if (!w || typeof Object.getOwnPropertyNames !== 'function')"
    "   return {count: null, error: 'no global object in this context'};"
    "  return {count: Object.getOwnPropertyNames(w).length};"
    " } catch (e) {"
    "  return {count: null, error: e && e.message ? e.message : String(e)};"
    " }"
    "})()"
)


def _realm_prelude(measure_realm: bool = True) -> str:
    """Measure the realm before the caller expression, in the same world.

    The count is attached to whatever payload the wrapper returns, so realm
    diagnostics travel inside the one evaluation the caller already pays for.
    When ``measure_realm`` is False (for stealth-sensitive pages that hook
    ``Object.getOwnPropertyNames`` in the main world), no window enumeration
    runs and ``__mcp_payload`` is a no-op pass-through.
    """
    if not measure_realm:
        return """
        const __mcp_payload = (payload) => payload;
    """
    return f"""
        const __mcp_realm = {REALM_PROBE_JS};
        const __mcp_payload = (payload) => {{
            payload.realm_global_count = __mcp_realm.count;
            if (__mcp_realm.error) payload.realm_probe_error = __mcp_realm.error;
            return payload;
        }};
    """


def _build_evaluate_script(
    expression: str,
    await_promise: bool,
    world: str,
    result_format: str = "auto",
    measure_realm: bool = True,
) -> str:
    """Build one self-contained evaluator for the selected Firefox world."""
    if world not in {"isolated", "main"}:
        raise ValueError("world must be 'isolated' or 'main'")

    invocation = (
        f"await (async () => {{ return {expression}; }})()"
        if await_promise
        else f"(() => {{ return {expression}; }})()"
    )
    prelude = _realm_prelude(measure_realm=measure_realm)
    if result_format == "json_ascii":
        body = prelude + f"""
            try {{
                const r = {invocation};
                const encoded = JSON.stringify(r);
                if (encoded === undefined) return __mcp_payload({{error:'Result has no JSON representation; return a tagged value explicitly',type:'error'}});
                let ascii = '';
                for (let i = 0; i < encoded.length; i++) {{
                    const unit = encoded.charCodeAt(i);
                    ascii += unit >= 32 && unit <= 126 ? encoded[i]
                        : String.fromCharCode(92) + 'u' + ('0000' + unit.toString(16)).slice(-4);
                }}
                return __mcp_payload({{result:ascii,type:typeof r,json_ascii:true}});
            }} catch(e) {{return __mcp_payload({{error:e && e.message ? e.message : String(e),type:'error'}});}}
        """
        return ("async " if await_promise else "") + "() => {" + body + "}"
    body = prelude + f"""
        try {{
            const r = {invocation};
            const t = typeof r;
            if (r === undefined || r === null) {{
                return __mcp_payload({{ result: null, type: t, is_undefined: r === undefined }});
            }}
            if (t === 'symbol') {{
                return __mcp_payload({{ result: null, type: 'symbol', symbol_desc: r.toString() }});
            }}
            if (t === 'bigint') {{
                return __mcp_payload({{ result: r.toString(), type: 'bigint' }});
            }}
            if (t === 'number' && (!Number.isFinite(r) || Object.is(r, -0))) {{
                const special = Number.isNaN(r) ? 'NaN'
                    : r === Infinity ? 'Infinity'
                    : r === -Infinity ? '-Infinity' : '-0';
                return __mcp_payload({{ result: special, type: 'number', number_special: special }});
            }}
            if (t === 'object' || t === 'function') {{
                try {{
                    return __mcp_payload({{ result: JSON.parse(JSON.stringify(r)), type: t }});
                }} catch(e) {{
                    return __mcp_payload({{ result: String(r), type: t, serialization_warning: e.message }});
                }}
            }}
            return __mcp_payload({{ result: r, type: t }});
        }} catch(e) {{
            return __mcp_payload({{ error: e && e.message ? e.message : String(e), type: 'error' }});
        }}
    """

    prefix = "async " if await_promise else ""
    return f"{prefix}() => {{{body}}}"


def _build_error_response(error_msg: str) -> dict:
    """Build error response with friendly hint for common failure modes (Bug 6)."""
    hint = None

    # Playwright expression mode rejects top-level statements
    if ("expected expression" in error_msg) and ("keyword" in error_msg):
        hint = (
            "Playwright page.evaluate() expects a single expression, not statements. "
            "Wrap in IIFE if you need var/let/const/function declarations: "
            "(() => { var x = 1; return x; })()"
        )
    # JSON.parse errors (pre-v1.0.1 undefined trigger, or non-serializable values)
    elif "JSON.parse" in error_msg and "unexpected character" in error_msg:
        hint = (
            "The expression likely returned a non-JSON-serializable value "
            "(undefined, Symbol, DOM node, circular reference, etc). "
            "Wrap the result in a plain object with only primitive/string/array fields: "
            "(() => ({ field: <serializable_value> }))()"
        )
    # Timeout
    elif "timeout" in error_msg.lower() or "exceeded" in error_msg.lower():
        hint = (
            "evaluate_js timed out. If your expression returns a Promise, "
            "set await_promise=True. Otherwise simplify the expression or check "
            "if page is responsive."
        )
    # Page closed
    elif "target closed" in error_msg.lower() or "page closed" in error_msg.lower():
        hint = (
            "The page is closed. Call launch_browser() + navigate() to establish a "
            "new session before running evaluate_js."
        )

    return {
        "type": "error",
        "error": error_msg,
        "hint": hint,
    }


@mcp.tool()
async def evaluate_js(
    expression: str,
    await_promise: bool = True,
    world: str = "isolated",
    frame_url: str | None = None,
    frame_name: str | None = None,
    frame_index: int | None = None,
    result_format: str = "auto",
    output_file: str | None = None,
    output_encoding: str = "utf8",
    overwrite: bool = False,
    measure_realm: bool = True,
) -> dict:
    """Execute an arbitrary JavaScript expression in the page context and return the result.

    v1.0.1 fix: correctly handles undefined/null/void/Symbol return values
    without triggering JSON.parse crashes.

    Default auto mode preserves legacy cleaning and smart JSON parsing; it may
    strip BOM/whitespace and replace lone surrogates. value_raw is not a
    code-unit-preserving transport.
    json_ascii returns explicit JSON text before transport/cleaning, preserving
    JSON string code units. Evaluation is never replayed after a failure.

    Realm diagnostics: the isolated world cannot see globals defined by page
    scripts; only world="main" (Camoufox native ``mw:`` channel, or the
    wrappedJSObject fallback) does. When ``measure_realm=True`` (default),
    every response carries ``realm`` with ``global_count`` measured in the
    execution context at entry via ``Object.getOwnPropertyNames(window).length``
    before the caller expression runs. Note that Firefox's DOM ``Window`` in
    ``world="main"`` exposes ~900+ standard WebIDL interface constructors even
    on ``about:blank``, whereas Playwright's isolated Juggler Sandbox exposes
    ~76 ECMAScript built-ins — so ``has_page_globals`` (``global_count >= 300``)
    is a realm heuristic distinguishing the DOM Window main realm from an
    isolated sandbox, not proof that site scripts attached custom globals. On
    stealth-sensitive pages that hook ``Object.getOwnPropertyNames`` in the main
    world, pass ``measure_realm=False`` to skip ``window`` enumeration entirely.

    Args:
        expression: JavaScript expression. Must be a single expression, not
            top-level var/let/const/function declarations (Playwright limitation).
            Wrap in IIFE if needed: (() => { var x = 1; return x; })()
        await_promise: If True, awaits Promise results (default True).
        world: "isolated" preserves the existing Playwright execution context.
            "main" prefers Camoufox's native ``mw:`` channel so page globals
            created by site scripts are visible, with an explicit Firefox
            window.wrappedJSObject.eval fallback for older/attached servers.
        frame_url: Optional exact frame URL or shell-style wildcard.
        frame_name: Optional exact frame name or shell-style wildcard.
        frame_index: Optional zero-based index from get_page_info().frames.
        output_file: Write the string result to this path instead of returning
            it. Use it for page blobs (bytecode, device state, rendered
            documents): multi-kilobyte values otherwise truncate or flood the
            conversation. The response carries path/bytes/sha256 and a short
            preview.
        output_encoding: "utf8" writes the string as UTF-8; "base64" decodes
            the string first, for binary payloads.
        overwrite: Allow replacing an existing output_file.
        result_format: "auto" (legacy cleanup) or "json_ascii" (ASCII JSON text
            in value, not parsed/trimmed). json_ascii follows JSON.stringify:
            tag non-finite numbers/-0/undefined explicitly if their distinction
            matters; it is not a lossless arbitrary-object graph serializer.

    Returns:
        dict with keys:
          value       - cleaned value (parsed JSON if applicable; None when output_file is used)
          value_raw   - raw string before cleaning (only when cleaning applied)
          type        - "primitive" | "json" | "json_ascii" | "file" | "handle_fallback" | "error"
          output      - (file only) {path, bytes, sha256, encoding}
          preview     - (file only) bounded single-line preview of the string result
          world       - selected execution world
          frame       - selected frame's current snapshot metadata
          execution_backend - isolated, Camoufox native, or wrappedJSObject
          realm       - {world, global_count, has_page_globals} measured in the
                        execution context at entry; None when unavailable
                        (isolated worlds expose no page-defined globals, so a
                        site global is visible only through realm.global_count
                        in world="main"). global_count is an int; has_page_globals
                        is the global_count >= 300 heuristic
          realm_error - (only when realm is None) why no measurement was available
          warnings    - list of applied cleanups, if any
          hint        - (error only) friendly fix suggestion or None
    """
    import json as _json
    import re as _re

    execution_backend: str | None = None
    execution_warning: str | None = None
    frame_info: dict | None = None
    js_value_type: str | None = None
    number_special_value: str | None = None
    realm_info: dict | None = None
    realm_error: str | None = (
        "realm diagnostics disabled by measure_realm=False"
        if not measure_realm
        else "realm diagnostics were not collected: evaluation never reached the page"
    )

    def _extract_realm(raw: object) -> None:
        """Read the realm measurement carried by the evaluator payload.

        Never derives a count it was not given: an absent or non-integer value
        is reported as unavailable instead of being guessed.
        """
        nonlocal realm_info, realm_error
        if not measure_realm:
            realm_info = None
            realm_error = "realm diagnostics disabled by measure_realm=False"
            return
        if not isinstance(raw, dict):
            realm_error = (
                "realm diagnostics unavailable: the evaluation transport returned "
                "a non-object payload"
            )
            return
        count = raw.get("realm_global_count")
        probe_error = raw.get("realm_probe_error")
        if isinstance(count, bool) or not isinstance(count, int):
            detail = f" ({probe_error})" if isinstance(probe_error, str) and probe_error else ""
            realm_error = (
                "realm diagnostics unavailable: the evaluator returned no "
                f"global_count{detail}"
            )
            return
        realm_info = {
            "world": world,
            "global_count": count,
            "has_page_globals": count >= REALM_GLOBAL_COUNT_THRESHOLD,
        }
        realm_error = None

    def _decorate(response: dict) -> dict:
        response["world"] = world
        response["realm"] = realm_info
        if realm_info is None and realm_error:
            response["realm_error"] = realm_error
        if frame_info is not None:
            response["frame"] = frame_info
        if execution_backend is not None:
            response["execution_backend"] = execution_backend
        if js_value_type is not None:
            response["js_type"] = js_value_type
        if number_special_value is not None:
            response["number_special"] = number_special_value
        if execution_warning:
            warnings = response.get("warnings")
            if warnings is None:
                response["warnings"] = [execution_warning]
            elif execution_warning not in warnings:
                warnings.append(execution_warning)
        return response

    def _clean_str(s: str) -> tuple[str, list[str]]:
        warns: list[str] = []
        if not isinstance(s, str):
            return s, warns
        if s.startswith("\ufeff"):
            s = s.lstrip("\ufeff")
            warns.append("stripped BOM")
        try:
            s.encode("utf-8")
        except UnicodeEncodeError:
            s = s.encode("utf-8", "replace").decode("utf-8")
            warns.append("replaced invalid unicode")
        stripped = s.strip()
        if stripped != s and stripped:
            s = stripped
            warns.append("trimmed whitespace")
        return s, warns

    def _parse_smart(s: str, warns: list[str]) -> tuple:
        if not isinstance(s, str) or not s.strip():
            return s, None
        first_char = s.lstrip()[:1]
        if first_char not in '[{"':
            return s, None
        e1_msg = ""
        try:
            return _json.loads(s), None
        except Exception as e1:
            e1_msg = str(e1)[:100]
        cleaned = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', s)
        if cleaned != s:
            try:
                val = _json.loads(cleaned)
                warns.append("stripped control chars")
                return val, None
            except Exception:
                pass
        if s.startswith('"') and s.endswith('"'):
            try:
                unwrapped = _json.loads(s)
                if isinstance(unwrapped, str) and unwrapped.lstrip()[:1] in '[{"':
                    try:
                        val = _json.loads(unwrapped)
                        warns.append("unwrapped double-encoded JSON")
                        return val, None
                    except Exception:
                        pass
            except Exception:
                pass
        return s, f"all JSON parse strategies failed: {e1_msg}"

    try:
        if result_format not in ("auto", "json_ascii"):
            return _decorate(_build_error_response("result_format must be auto or json_ascii"))
        if output_file is not None:
            if output_encoding not in ("utf8", "base64"):
                return _decorate(_build_error_response("output_encoding must be utf8 or base64"))
            if result_format == "json_ascii" and output_encoding != "utf8":
                return _decorate(_build_error_response(
                    "result_format='json_ascii' only supports output_encoding='utf8'"
                ))
            try:
                resolve_output_path(output_file, overwrite=overwrite, create_parents=False)
            except Exception as exc:
                return _decorate(_build_error_response(f"invalid output_file: {exc}"))
        page = await browser_manager.get_active_page()
        target, frame_info = resolve_frame(
            page,
            frame_url=frame_url,
            frame_name=frame_name,
            frame_index=frame_index,
        )
        try:
            # v1.0.1 fix (Bug 5): Handle undefined/null/Symbol without JSON.parse crash.
            # Previous code did JSON.parse(JSON.stringify(r)) inside JS, which throws
            # when r is undefined/Symbol (JSON.stringify returns undefined, not a string).
            # New approach: check typeof first, only JSON-roundtrip for object/array.
            raw, execution_backend, execution_warning = await evaluate_in_world(
                target,
                _build_evaluate_script(
                    expression,
                    await_promise,
                    world,
                    result_format,
                    measure_realm=measure_realm,
                ),
                world,
            )
        except Exception as e:
            return _decorate(_build_error_response(
                str(e) + " (expression was not replayed; inspect state before retrying)"
            ))

        _extract_realm(raw)

        if isinstance(raw, dict) and "error" in raw:
            return _decorate(_build_error_response(raw["error"]))

        # ★ Bug 5 core fix: handle None (undefined/null) from JS side ★
        # The JS wrapper now explicitly returns {result: null, type: "undefined"/"object"}
        # for undefined/null values instead of crashing on JSON.parse(JSON.stringify(undefined))
        result_val = raw.get("result") if isinstance(raw, dict) else raw
        js_type = raw.get("type") if isinstance(raw, dict) else None
        js_value_type = js_type
        warnings_list: list[str] = []

        # Generic evidence out: large string results (page blobs, device state,
        # rendered documents) go straight to disk instead of the conversation.
        if output_file is not None:
            if result_format == "json_ascii":
                if not isinstance(result_val, str) or not (isinstance(raw, dict) and raw.get("json_ascii")):
                    return _decorate(_build_error_response(
                        "ASCII JSON transport did not return its result marker; expression was not replayed"
                    ))
            else:
                has_ser_fallback = isinstance(raw, dict) and bool(raw.get("serialization_warning"))
                if js_type != "string" or not isinstance(result_val, str) or has_ser_fallback:
                    actual_type = js_type or type(result_val).__name__
                    return _decorate(_build_error_response(
                        "output_file requires the expression to return a string; "
                        f"got {actual_type}. Wrap it, e.g. "
                        "JSON.stringify(value) or btoa(Array.from(bytes, b => String.fromCharCode(b)).join(''))."
                    ))
            try:
                if output_encoding == "utf8":
                    clean_str, replaced = sanitize_surrogates(result_val)
                    if replaced:
                        warnings_list.append(f"replaced {replaced} lone UTF-16 surrogate(s) with U+FFFD")
                    payload = clean_str.encode("utf-8")
                else:
                    compact = _re.sub(r"[ \t\r\n]+", "", result_val)
                    if compact.lower().startswith("data:"):
                        return _decorate(_build_error_response(
                            "output_encoding='base64' expects raw base64, not a data: URL; "
                            "strip the 'data:...;base64,' prefix first"
                        ))
                    if not compact.isascii():
                        return _decorate(_build_error_response(
                            "output_encoding='base64' received non-ASCII characters"
                        ))
                    payload = _b64.b64decode(compact, validate=True)
                meta = await asyncio.to_thread(
                    write_bytes_evidence, output_file, payload, overwrite=overwrite
                )
                if output_encoding == "utf8":
                    meta["encoding"] = "utf-8"
                    meta["chars"] = len(clean_str)
            except Exception as exc:
                return _decorate(_build_error_response(
                    f"failed to write output_file: {exc}"
                ))
            return _decorate({
                "type": "file",
                "value": None,
                "output": meta,
                "preview": preview(result_val),
                "warnings": warnings_list if warnings_list else None,
            })

        if result_format == "json_ascii":
            if not isinstance(result_val, str) or not raw.get("json_ascii"):
                return _decorate(_build_error_response("ASCII JSON transport did not return its result marker; expression was not replayed"))
            return _decorate({"type":"json_ascii", "value":result_val,
                              "encoding":"ASCII JSON text",
                              "json_semantics":"JSON.stringify; explicitly tag special numbers/undefined when needed",
                              "warnings":None})

        number_special = raw.get("number_special") if isinstance(raw, dict) else None
        number_special_value = number_special
        if js_type == "bigint":
            warnings_list.append(
                "BigInt is returned as a decimal string to preserve JSON/client precision."
            )
        if number_special:
            warnings_list.append(
                f"JavaScript {number_special} is returned as a string for strict JSON compatibility."
            )

        # Check serialization warning from JS side
        ser_warn = raw.get("serialization_warning") if isinstance(raw, dict) else None
        if ser_warn:
            warnings_list.append(f"JS serialization fallback: {ser_warn}")

        # Handle None result (undefined/null/Symbol from JS)
        if result_val is None:
            is_undef = raw.get("is_undefined") if isinstance(raw, dict) else False
            symbol_desc = raw.get("symbol_desc") if isinstance(raw, dict) else None
            if symbol_desc:
                return _decorate({
                    "type": "primitive",
                    "value": None,
                    "value_raw": symbol_desc,
                    "warnings": [
                        f"Expression returned a Symbol ({symbol_desc}). "
                        "Symbols are not JSON-serializable; value is None."
                    ],
                })
            if is_undef or js_type == "undefined":
                return _decorate({
                    "type": "primitive",
                    "value": None,
                    "value_raw": "undefined",
                    "warnings": [
                        "Expression returned undefined. If unintended, "
                        "wrap logic in IIFE with explicit return: "
                        "(() => { /* logic */; return <your_value>; })()"
                    ],
                })
            # null
            return _decorate({
                "type": "primitive",
                "value": None,
                "value_raw": None,
                "warnings": None,
            })

        if isinstance(result_val, str):
            cleaned, w = _clean_str(result_val)
            warnings_list.extend(w)
            parsed, parse_err = _parse_smart(cleaned, warnings_list)
            if parse_err is None and parsed is not cleaned:
                return _decorate({
                    "type": "json", "value": parsed,
                    "value_raw": result_val if warnings_list else None,
                    "warnings": warnings_list if warnings_list else None,
                })
            if parse_err is not None:
                warnings_list.append(parse_err)
            return _decorate({
                "type": "primitive", "value": cleaned,
                "value_raw": result_val if warnings_list else None,
                "warnings": warnings_list if warnings_list else None,
            })

        return _decorate({
            "type": "primitive" if not isinstance(result_val, (dict, list)) else "json",
            "value": result_val,
            "warnings": warnings_list if warnings_list else None,
        })
    except Exception as e:
        return _decorate(_build_error_response(str(e)))
