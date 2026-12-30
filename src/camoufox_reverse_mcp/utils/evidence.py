"""Generic helpers for moving page-side values onto disk safely.

These exist so a tool can hand back a *file* instead of a large value in the
conversation: page blobs (bytecode, device state, cookie headers, extracted
scripts) are routinely multi-kilobyte and get truncated or balloon the context
when returned inline.

Nothing here is target-specific; any project can reuse it.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import Any, NamedTuple

MAX_EVIDENCE_BYTES = 50 * 1024 * 1024  # 50 MiB safety ceiling
URL_PREVIEW_CHARS = 200


class _AllowedRoot(NamedTuple):
    lexical: Path
    canonical: Path


_ALLOWED_ROOTS: list[_AllowedRoot] | None = None
_ALLOW_ANY_PATH: bool = False


def _is_link_or_junction(p: Path) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if is_junc is not None:
        try:
            return bool(is_junc(str(p)))
        except OSError:
            return False
    return False


def _is_macos_system_symlink(p: Path) -> bool:
    return sys.platform == "darwin" and p in (Path("/var"), Path("/tmp"), Path("/etc"))


def _is_vcs_component(part: str) -> bool:
    cleaned = part.rstrip(". ") if os.name == "nt" else part
    return cleaned.lower() == ".git"


def _normalize_root_entry(raw: str | Path) -> _AllowedRoot:
    text = str(raw).strip()
    if not text or "\x00" in text:
        raise ValueError("allowed root directory must be a non-empty path without NUL bytes")
    try:
        expanded = Path(os.path.abspath(os.path.expanduser(text)))
        if os.path.lexists(expanded) and not os.path.exists(expanded):
            raise ValueError(f"allowed root directory is a dangling symlink: {expanded}")
        canonical = Path(os.path.realpath(expanded))
        if os.path.exists(canonical):
            st = os.lstat(canonical)
            if not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"allowed root path is not a directory: {expanded}")
    except OSError as exc:
        raise ValueError(f"allowed root directory {text!r} is invalid: {exc.strerror or exc}") from exc
    return _AllowedRoot(lexical=expanded, canonical=canonical)


def _normalize_root(raw: str | Path) -> Path:
    return _normalize_root_entry(raw).canonical


def _env_extra_root_strings() -> list[str]:
    raw = os.environ.get("CAMOUFOX_MCP_OUTPUT_DIR", "").strip()
    if not raw:
        return []
    return [item.strip() for item in raw.split(os.pathsep) if item.strip()]


def _env_extra_roots() -> list[Path]:
    return [_normalize_root(item) for item in _env_extra_root_strings()]


def _env_allow_any() -> bool:
    return os.environ.get("CAMOUFOX_MCP_ALLOW_ANY_PATH", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def configure_allowed_roots(
    roots: list[str | Path] | None = None,
    *,
    allow_any: bool = False,
) -> None:
    """Configure allowed filesystem root directories for tool file reads/writes.

    When ``roots`` is ``None`` and ``allow_any`` is ``False`` (the default),
    all tool-controlled file paths are confined to the current working directory
    (plus any directories listed in ``CAMOUFOX_MCP_OUTPUT_DIR``).
    """
    global _ALLOWED_ROOTS, _ALLOW_ANY_PATH
    _ALLOW_ANY_PATH = bool(allow_any)
    if roots is None:
        _ALLOWED_ROOTS = None
    else:
        normalized: list[_AllowedRoot] = []
        seen: set[Path] = set()
        for item in roots:
            entry = _normalize_root_entry(item)
            if entry.canonical not in seen:
                seen.add(entry.canonical)
                normalized.append(entry)
        _ALLOWED_ROOTS = normalized


def _get_allowed_root_entries() -> tuple[list[_AllowedRoot], bool]:
    if _ALLOW_ANY_PATH or (_ALLOWED_ROOTS is None and _env_allow_any()):
        return [], True
    if _ALLOWED_ROOTS is not None:
        return list(_ALLOWED_ROOTS), False
    entries: list[_AllowedRoot] = [_normalize_root_entry(os.getcwd())]
    seen: set[Path] = {entries[0].canonical}
    for extra in _env_extra_root_strings():
        entry = _normalize_root_entry(extra)
        if entry.canonical not in seen:
            seen.add(entry.canonical)
            entries.append(entry)
    return entries, False


def get_allowed_roots() -> tuple[list[Path], bool]:
    """Return ``(allowed_roots, allow_any)`` currently active for path validation."""
    entries, allow_any = _get_allowed_root_entries()
    return [entry.canonical for entry in entries], allow_any


def _is_within_root(target: Path, root: Path) -> bool:
    return target == root or root in target.parents


def _validate_raw_path_syntax(path: str, *, label: str) -> str:
    if not isinstance(path, str) or not path.strip():
        raise ValueError(f"{label} is empty")
    if "\x00" in path:
        raise ValueError(f"{label} contains NUL byte")
    stripped = path.strip()
    if stripped.endswith("/") or (os.name == "nt" and stripped.endswith("\\")):
        raise ValueError(f"{label} must not end with a directory separator")
    seps = "/\\" if os.name == "nt" else "/"
    tail_seg = stripped.replace("\\", "/").rsplit("/", 1)[-1] if os.name == "nt" else stripped.rsplit("/", 1)[-1]
    if tail_seg in (".", ".."):
        raise ValueError(f"{label} must name a file, not {tail_seg!r}")
    if os.name == "nt":
        if len(stripped) >= 2 and stripped[1] == ":" and (len(stripped) == 2 or stripped[2] not in seps):
            raise ValueError(f"{label} must not use Windows drive-relative syntax or NTFS streams")
    return stripped


def _outside_roots_error(label: str, raw_path: str, entries: list[_AllowedRoot]) -> ValueError:
    allowed_desc = ", ".join(str(e.canonical) for e in entries) or "<none>"
    return ValueError(
        f"{label} {raw_path!r} resolves outside allowed directory roots ({allowed_desc}); "
        f"use a path inside the workspace or pass --output-dir <dir> when starting camoufox-reverse-mcp"
    )


def _canonicalize_and_confine(
    path: str,
    *,
    label: str = "output path",
) -> tuple[Path, os.stat_result | None]:
    """Canonicalize ``path`` without creating directories, enforce allow-roots and reject symlinks."""
    stripped = _validate_raw_path_syntax(path, label=label)

    # Never call os.path.expandvars on tool arguments (avoids environment variable probing).
    expanded_str = os.path.abspath(os.path.expanduser(stripped))
    if os.name == "nt" and ":" in os.path.splitdrive(expanded_str)[1]:
        raise ValueError(f"{label} must not contain NTFS alternate data stream syntax")
    lexical = Path(expanded_str)

    entries, allow_any = _get_allowed_root_entries()

    cur = lexical
    missing_parts: list[str] = []
    while True:
        try:
            os.lstat(cur)
            break
        except (FileNotFoundError, NotADirectoryError):
            if cur.parent == cur:
                break
            missing_parts.append(cur.name)
            cur = cur.parent
        except OSError as exc:
            if not allow_any:
                approx = Path(os.path.realpath(lexical))
                if not any(_is_within_root(approx, e.canonical) for e in entries):
                    raise _outside_roots_error(label, path, entries) from exc
            raise ValueError(f"{label} cannot be resolved: {exc.strerror or exc}") from exc

    try:
        real_cur = Path(os.path.realpath(cur))
    except OSError as exc:
        raise ValueError(f"{label} cannot be resolved: {exc.strerror or exc}") from exc
    canonical = real_cur.joinpath(*reversed(missing_parts))

    best_entry: _AllowedRoot | None = None
    if not allow_any:
        matched = [e for e in entries if _is_within_root(canonical, e.canonical)]
        if not matched:
            raise _outside_roots_error(label, path, entries)
        # Prefer an entry that lexically contains cur (e.g. macOS --output-dir /tmp), then deepest canonical root.
        lex_matched = [
            e for e in matched if _is_within_root(cur, e.canonical) or _is_within_root(cur, e.lexical)
        ]
        pool = lex_matched or matched
        best_entry = max(pool, key=lambda e: len(e.canonical.parts))
        rel_parts = canonical.relative_to(best_entry.canonical).parts
        if any(_is_vcs_component(p) for p in rel_parts) or any(_is_vcs_component(p) for p in missing_parts):
            raise ValueError(f"{label} refuses to access VCS metadata directory '.git'")
    else:
        if any(_is_vcs_component(p) for p in canonical.parts) or any(_is_vcs_component(p) for p in lexical.parts):
            raise ValueError(f"{label} refuses to access VCS metadata directory '.git'")

    # Now that containment is confirmed (or allow_any=True), check for symlinks/junctions
    # from cur all the way up to the lexical stop boundary (never breaking on realpath equality).
    stop_at: Path | None = None
    if not allow_any and best_entry is not None:
        if _is_within_root(cur, best_entry.canonical):
            stop_at = best_entry.canonical
        elif _is_within_root(cur, best_entry.lexical):
            stop_at = best_entry.lexical

    probe = cur
    while True:
        if stop_at is not None and probe == stop_at:
            break
        if _is_link_or_junction(probe) and not _is_macos_system_symlink(probe):
            if probe == lexical:
                raise ValueError(f"{probe} is a symlink; refusing to follow symlinks for {label}")
            raise ValueError(
                f"{probe} is a symlink directory; refusing to traverse symlinks for {label}"
            )
        if probe.parent == probe:
            break
        probe = probe.parent

    if os.path.lexists(cur) and not os.path.exists(cur):
        raise ValueError(f"{cur} is a dangling symlink; refusing {label}")

    try:
        canonical_st = os.lstat(canonical)
    except (FileNotFoundError, NotADirectoryError):
        canonical_st = None
    except OSError as exc:
        raise ValueError(f"{label} cannot be accessed: {exc.strerror or exc}") from exc

    if canonical_st is not None and (stat.S_ISLNK(canonical_st.st_mode) or _is_link_or_junction(canonical)):
        raise ValueError(f"{canonical} is a symlink; refusing to follow symlinks for {label}")

    return canonical, canonical_st


def sanitize_surrogates(text: str) -> tuple[str, int]:
    """Merge valid UTF-16 surrogate pairs and replace lone surrogates with U+FFFD."""
    if not isinstance(text, str):
        return text, 0
    try:
        text.encode("utf-8")
        return text, 0
    except UnicodeEncodeError:
        pass
    out: list[str] = []
    replaced = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        code = ord(ch)
        if 0xD800 <= code <= 0xDBFF:
            if i + 1 < n:
                low = ord(text[i + 1])
                if 0xDC00 <= low <= 0xDFFF:
                    combined = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                    out.append(chr(combined))
                    i += 2
                    continue
            out.append("\ufffd")
            replaced += 1
        elif 0xDC00 <= code <= 0xDFFF:
            out.append("\ufffd")
            replaced += 1
        else:
            out.append(ch)
        i += 1
    return "".join(out), replaced


def resolve_output_path(path: str, *, overwrite: bool = False, create_parents: bool = True) -> Path:
    """Expand, confine, normalize, and validate a destination regular-file path.

    Refuses empty paths, paths outside configured allowed roots, directories,
    symlinks (including dangling symlinks and symlinked parent directories),
    FIFOs/devices, and existing files unless ``overwrite`` is true. Parent
    directories are created only AFTER confinement and leaf validation succeed.
    """
    target, st = _canonicalize_and_confine(path, label="output path")

    if st is not None:
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"{target} is a symlink; refusing to follow symlinks for output_file")
        if stat.S_ISDIR(st.st_mode):
            raise IsADirectoryError(f"{target} is a directory, not a file")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{target} is not a regular file")
        if not overwrite:
            raise FileExistsError(f"{target} already exists; pass overwrite=true to replace it")

    if create_parents and target.parent and not target.parent.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
    return target


def resolve_input_path(
    path: str,
    *,
    must_exist: bool = True,
    label: str = "input path",
) -> Path:
    """Confine and validate a tool-controlled local input file path."""
    target, st = _canonicalize_and_confine(path, label=label)

    if st is None:
        if must_exist:
            raise FileNotFoundError(f"{label} not found: {target}")
        return target

    if stat.S_ISLNK(st.st_mode) or _is_link_or_junction(target):
        raise ValueError(f"{target} is a symlink; refusing to follow symlinks for {label}")
    if stat.S_ISDIR(st.st_mode):
        raise IsADirectoryError(f"{target} is a directory, not a file")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{target} is not a regular file")
    return target


def read_bytes_evidence(
    path: str,
    *,
    label: str = "input path",
    max_bytes: int | None = None,
) -> tuple[Path, bytes]:
    """Confine and read a regular file without following symlinks (O_NOFOLLOW + fstat)."""
    target = resolve_input_path(path, must_exist=True, label=label)
    if _is_link_or_junction(target):
        raise ValueError(f"{target} is a symlink; refusing to follow symlinks for {label}")
    limit = MAX_EVIDENCE_BYTES if max_bytes is None else max_bytes
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd = os.open(str(target), flags)
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            raise IsADirectoryError(f"{target} is a directory, not a file")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{target} is not a regular file")
        if st.st_size > limit:
            raise ValueError(f"{label} is {st.st_size} bytes, exceeding limit of {limit} bytes")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, limit - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError(f"{label} exceeds limit of {limit} bytes")
            chunks.append(chunk)
        return target, b"".join(chunks)
    finally:
        os.close(fd)


def write_bytes_evidence(
    path: str,
    data: bytes,
    *,
    overwrite: bool = False,
    mode: int = 0o644,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    """Atomically write raw bytes to a regular file and return path/size/digest metadata."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"expected bytes, got {type(data).__name__}")
    raw = bytes(data)
    limit = MAX_EVIDENCE_BYTES if max_bytes is None else max_bytes
    if len(raw) > limit:
        raise ValueError(f"output data is {len(raw)} bytes, exceeding limit of {limit} bytes")

    target = resolve_output_path(path, overwrite=overwrite, create_parents=True)

    open_flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )

    if not overwrite:
        fd = os.open(str(target), open_flags, mode)
        try:
            view = memoryview(raw)
            written = 0
            while written < len(raw):
                written += os.write(fd, view[written:])
        except Exception:
            try:
                os.close(fd)
            finally:
                try:
                    os.unlink(target)
                except OSError:
                    pass
            raise
        else:
            os.close(fd)
    else:
        # Re-check leaf via lstat right before atomic temp-file replacement so
        # we never follow a symlink or clobber a directory/FIFO, and preserve
        # restrictive file modes / process umask thread-safely via os.open.
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode) or _is_link_or_junction(target):
                raise ValueError(f"{target} is a symlink; refusing to overwrite symlink")
            if stat.S_ISDIR(st.st_mode):
                raise IsADirectoryError(f"{target} is a directory, not a file")
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"{target} is not a regular file")
            effective_mode = mode & (stat.S_IMODE(st.st_mode) | 0o600)
        else:
            effective_mode = mode

        tmp_path = str(target.parent / f".mcp_ev_{secrets.token_hex(8)}")
        fd = os.open(tmp_path, open_flags, effective_mode)
        try:
            view = memoryview(raw)
            written = 0
            while written < len(raw):
                written += os.write(fd, view[written:])
            os.close(fd)
            fd = -1
            os.replace(tmp_path, target)
        except Exception:
            if fd != -1:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    return {
        "path": str(target),
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "encoding": "binary",
    }


def write_text_evidence(
    path: str,
    text: str,
    *,
    overwrite: bool = False,
    encoding: str = "utf-8",
    mode: int = 0o644,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    """Write UTF-8/text safely (sanitizing lone UTF-16 surrogates) and return metadata."""
    if not isinstance(text, str):
        raise TypeError(f"expected str, got {type(text).__name__}")
    clean_text, surrogates_replaced = sanitize_surrogates(text)
    data = clean_text.encode(encoding, "replace")
    meta = write_bytes_evidence(
        path,
        data,
        overwrite=overwrite,
        mode=mode,
        max_bytes=max_bytes,
    )
    meta["encoding"] = encoding
    meta["chars"] = len(clean_text)
    if surrogates_replaced:
        meta["lone_surrogates_replaced"] = surrogates_replaced
    return meta


def preview(text: str, limit: int = 120) -> str | None:
    """Small, JSON-safe single-line preview for tool responses (never the whole payload)."""
    if not isinstance(text, str):
        return None
    limit = max(0, int(limit))
    clean_text, _ = sanitize_surrogates(text)
    flat = clean_text.replace("\r", " ").replace("\n", " ").strip()
    if not flat:
        return ""
    if limit == 0:
        return "..."
    return flat[:limit] + ("..." if len(flat) > limit else "")


def normalize_url_text(raw_url: Any) -> str:
    """Coerce an entry URL to a UTF-8/surrogate-safe string."""
    if raw_url is None:
        return ""
    clean_url, _ = sanitize_surrogates(raw_url if isinstance(raw_url, str) else str(raw_url))
    return clean_url


def url_preview_fields(raw_url: Any, limit: int = URL_PREVIEW_CHARS, full_url: bool = False) -> dict[str, Any]:
    """Bounded URL preview plus truncation metadata for request summaries.

    ``full_url=True`` reports the complete clean URL and ``url_truncated=False``;
    ``url_length`` always describes the complete URL, so a preview and the opt-in
    full value stay comparable.
    """
    clean_url = normalize_url_text(raw_url)
    limit = max(0, int(limit))
    truncated = not full_url and len(clean_url) > limit
    return {
        "url": clean_url[:limit] + "…" if truncated else clean_url,
        "url_truncated": truncated,
        "url_length": len(clean_url),
    }
