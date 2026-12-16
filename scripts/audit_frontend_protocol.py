#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P5 frontend protocol health audit (report-only by default).

Scans the production frontend sources:

* ``partner/web/frontend_src/src/**/*.{ts,tsx}`` (test files excluded from
  production calls, counted separately);
* ``partner/web/*_static.html`` (``review_static.html``, ``improve_static.html``
  and the ``system_static.html`` page when present — the P3 pages are static
  HTML, so scanning only ``review_static.html`` would miss the new surface).

It extracts URL paths from ``fetch()`` / ``request()`` / ``api()`` / ``post()``
calls, ``EventSource()`` streams, URL-builder return expressions and
``api.<method>()`` call sites, then compares them with the live Flask URL map
and the documented API whitelist (``docs/rsi/**`` + ``docs-local/evidence/**``).
It also reports direct backend file reads/downloads, polling intervals, SSE
reconnect behaviour and the separate TypeScript ``tsc`` command.

The new protocol-evolve-v2 surface = calls/links to ``/improve*`` / ``/system`` /
``/api/improve/*`` or review-family paths not in the base-``7ede4d3`` call list.
``--strict`` exits 2 while that surface is absent, 1 when it has gaps, 0 on a
clean zero-gap surface.  Old frontend gaps are reported honestly and never fail
the default run.

Usage::

    python scripts/audit_frontend_protocol.py
    python scripts/audit_frontend_protocol.py --json
    python scripts/audit_frontend_protocol.py --strict
    python scripts/audit_frontend_protocol.py --out-dir /tmp/p5 --no-write
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:  # imported as scripts.audit_frontend_protocol (tests) or run directly
    from scripts import audit_api_protocol as api_audit
except ImportError:  # pragma: no cover - direct script execution
    import audit_api_protocol as api_audit  # type: ignore

SCHEMA_VERSION = 1
AUDIT_NAME = "frontend_protocol"
EVIDENCE_DIR_REL = "docs-local/evidence/20261216-protocol-evolve-v2"
REPORT_JSON_NAME = "audit-frontend-protocol.json"
REPORT_MD_NAME = "audit-frontend-protocol.md"
BASE_HEAD = "7ede4d3"

# Review-console URL calls that already existed at base HEAD 7ede4d3 (review_static.html).
LEGACY_FRONTEND_REVIEW_PATHS: set[str] = {
    "/api/review/board",
    "/api/review/discuss",
    "/api/review/discuss/retry",
    "/api/review/labels",
    "/api/review/patches/{}/approve",
    "/api/review/patches/{}/reject",
    "/api/review/rubric/approve",
    "/api/review/rubric/reject",
    "/api/review/rules/approve",
    "/api/review/rules/reject",
}
LEGACY_REVIEW_LINKS: set[str] = {"/review", "/api/review/export"}

CALL_NAMES = ("fetch", "request", "api", "post", "EventSource")
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
FILE_ROUTE_PATTERNS = (
    re.compile(r"/download$"),
    re.compile(r"/preview$"),
    re.compile(r"/uploads/[^/]+$"),
    re.compile(r"/screenshot$"),
    re.compile(r"/export$"),
)
TS_EXTENSIONS = (".ts", ".tsx")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _iter_files(root: Path, subdir: str, suffixes: tuple[str, ...]) -> list[Path]:
    base = root / subdir
    if not base.is_dir():
        return []
    out = [
        p for p in base.rglob("*")
        if p.is_file() and p.name.endswith(suffixes)
    ]
    return sorted(out)


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return path.as_posix()


def _line_at(text: str, idx: int) -> int:
    return text.count("\n", 0, max(0, idx)) + 1


def _new_surface_path(path_template: str) -> bool:
    path = path_template or ""
    if path.startswith("/api/improve") or path in {"/improve", "/system"} or path.startswith("/improve/"):
        return True
    if (path.startswith("/api/review") or path.startswith("/review")):
        return path not in LEGACY_FRONTEND_REVIEW_PATHS and path not in LEGACY_REVIEW_LINKS
    return False


# ---------------------------------------------------------------------------
# comment masking / string-aware scanning
# ---------------------------------------------------------------------------

def _mask_js_comments(text: str) -> str:
    """Replace // and /* */ comments with spaces, preserving strings and length."""
    out = list(text)
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            if j < 0:
                j = n
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            end = n if j < 0 else j + 2
            for k in range(i, end):
                if out[k] != "\n":
                    out[k] = " "
            i = end
            continue
        i += 1
    return "".join(out)


def _find_balanced(text: str, open_idx: int, open_ch: str = "(", close_ch: str = ")") -> int:
    """Index of the matching close bracket, skipping strings/templates."""
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_top(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    depth = 0
    i = 0
    start = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _split_top_plus(expr: str) -> list[str]:
    return _split_top(expr, "+")


def _unescape_static(raw: str, quote: str) -> str:
    body = raw
    body = body.replace("\\" + quote, quote)
    body = body.replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\")
    return body


def _template_pieces(body: str) -> list[tuple[str, str]]:
    """Split a template literal body into ('static'|'dynamic', value) pieces."""
    pieces: list[tuple[str, str]] = []
    buf: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        if body[i] == "\\" and i + 1 < n:
            buf.append(body[i:i + 2])
            i += 2
            continue
        if body[i] == "$" and i + 1 < n and body[i + 1] == "{":
            if buf:
                pieces.append(("static", _unescape_static("".join(buf), "`")))
                buf = []
            depth = 1
            j = i + 2
            while j < n and depth:
                if body[j] == "{":
                    depth += 1
                elif body[j] == "}":
                    depth -= 1
                elif body[j] in ("'", '"', "`"):
                    quote = body[j]
                    j += 1
                    while j < n:
                        if body[j] == "\\":
                            j += 2
                            continue
                        if body[j] == quote:
                            break
                        j += 1
                j += 1
            pieces.append(("dynamic", body[i + 2: j - 1].strip()))
            i = j
            continue
        buf.append(body[i])
        i += 1
    if buf:
        pieces.append(("static", _unescape_static("".join(buf), "`")))
    return pieces


def _eval_path_expr(expr: str) -> dict[str, Any] | None:
    """Evaluate a JS/TS path expression into a path template or return None."""
    expr = (expr or "").strip()
    if not expr:
        return None
    if not re.search(r"[\"'`]\s*/", expr):
        return None
    raw_pieces: list[tuple[str, str]] = []
    for term in _split_top_plus(expr):
        term = term.strip()
        if not term:
            continue
        if len(term) >= 2 and term[0] in ("'", '"') and term[-1] == term[0]:
            raw_pieces.append(("static", _unescape_static(term[1:-1], term[0])))
        elif len(term) >= 2 and term[0] == "`" and term[-1] == "`":
            raw_pieces.extend(_template_pieces(term[1:-1]))
        else:
            raw_pieces.append(("dynamic", term))
    # merge adjacent statics
    pieces: list[tuple[str, str]] = []
    for kind, value in raw_pieces:
        if kind == "static" and pieces and pieces[-1][0] == "static":
            pieces[-1] = ("static", pieces[-1][1] + value)
        else:
            pieces.append((kind, value))
    if not pieces:
        return None
    first_static = ""
    for kind, value in pieces:
        if kind == "static":
            first_static = value.lstrip()
            break
    if not first_static.startswith("/"):
        return None
    path = ""
    had_query = False
    saw_static = False
    for i, (kind, value) in enumerate(pieces):
        if kind == "static":
            s = value if saw_static else value.lstrip()
            if saw_static and path == "":
                s = s.lstrip()
            saw_static = True
            if "?" in s:
                path += s.split("?", 1)[0]
                had_query = True
                break
            path += s
            continue
        # dynamic piece
        if not path:
            return None
        next_static = ""
        if i + 1 < len(pieces) and pieces[i + 1][0] == "static":
            next_static = pieces[i + 1][1].lstrip()
        if path.endswith("/"):
            path += "{}"
        elif next_static.startswith("/") or next_static.startswith("?"):
            path += "{}"
        elif i == len(pieces) - 1:
            # trailing dynamic suffix (e.g. + suffix / conditional query)
            continue
        else:
            path += "{}"
    path = re.sub(r"/+$", "", path) or "/"
    if "{}" not in path and path == "":
        return None
    return {"path_template": path, "had_query": had_query, "raw": expr[:200]}


# ---------------------------------------------------------------------------
# call extraction
# ---------------------------------------------------------------------------

def _infer_method(call_name: str, second_arg: str) -> tuple[str, str]:
    match = re.search(r"method\s*:\s*[\"'](\w+)[\"']", second_arg or "")
    if match:
        return match.group(1).upper(), "explicit"
    if call_name == "post":
        return "POST", "call_name_post"
    return "GET", "default"


def _extract_calls_from_masked(
    masked: str,
    original: str,
    file_rel: str,
    *,
    call_names: tuple[str, ...] = CALL_NAMES,
    line_offset: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract URL calls and unresolved fetch-like calls from masked JS/TS text."""
    calls: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    helper_ranges: list[dict[str, Any]] | None = None
    name_re = re.compile(r"(?<![\w.$])(" + "|".join(call_names) + r")\s*\(")
    for match in name_re.finditer(masked):
        call_name = match.group(1)
        open_idx = match.end() - 1
        close_idx = _find_balanced(masked, open_idx)
        if close_idx < 0:
            continue
        content = masked[open_idx + 1: close_idx]
        args = _split_top(content, ",")
        if not args:
            continue
        first = args[0].strip()
        # keep the original expression text (same offsets as masked)
        first_start = open_idx + 1 + content.find(first) if first else open_idx + 1
        raw_expr = original[first_start: first_start + len(first)].strip()
        second = args[1] if len(args) > 1 else ""
        parsed = _eval_path_expr(first)
        line = line_offset + _line_at(original, first_start)
        if parsed is None:
            # `fetch(src)` / `request(path)` with dynamic variables are reported,
            # not treated as URL calls.  Helper wrappers (function api/post/
            # request forwarding their `path` argument) are definitions, not
            # unresolved call sites, and are skipped.
            if re.fullmatch(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", first):
                prefix = masked[max(0, open_idx - 700): open_idx]
                last_fn = list(re.finditer(r"function\s+([A-Za-z_$][\w$]*)\s*\(", prefix))
                helper_name = last_fn[-1].group(1) if last_fn else ""
                is_helper_body = bool(
                    helper_name
                    and (
                        helper_name == call_name
                        or (call_name == "fetch" and helper_name in {"api", "post", "request"})
                    )
                )
                if not is_helper_body:
                    if helper_ranges is None:
                        helper_ranges = _function_ranges(masked)
                    for fn in helper_ranges:
                        if fn["start"] <= open_idx <= fn["end"] and (
                            fn["name"] == call_name
                            or (call_name == "fetch" and fn["name"] in {"api", "post", "request"})
                        ):
                            is_helper_body = True
                            break
                if not is_helper_body:
                    unresolved.append({
                        "kind": "dynamic_fetch",
                        "call_name": call_name,
                        "file": file_rel,
                        "line": line,
                        "argument": first[:80],
                        "note": "URL comes from a runtime value; compared only via the server-provided URL contract",
                    })
            continue
        method, method_source = _infer_method(call_name, second)
        kind = "eventsource" if call_name == "EventSource" else (
            "fetch" if call_name == "fetch" else (
                "post" if call_name == "post" else "request" if call_name == "request" else "api_helper"
            )
        )
        calls.append({
            "kind": kind,
            "call_name": call_name,
            "method": method,
            "method_source": method_source,
            "file": file_rel,
            "line": line,
            "raw_expression": raw_expr,
            "path_template": parsed["path_template"],
            "had_query": parsed["had_query"],
        })
    return calls, unresolved


def _extract_url_builders(
    masked: str,
    original: str,
    file_rel: str,
    *,
    existing: list[dict[str, Any]],
    line_offset: int = 0,
) -> list[dict[str, Any]]:
    """Capture ``return <path expression>;`` URL builders (e.g. screenshot URLs)."""
    out: list[dict[str, Any]] = []
    covered = {(c["file"], c["line"], c["path_template"]) for c in existing}
    for match in re.finditer(r"\breturn\s+", masked):
        start = match.end()
        # expression up to a top-level semicolon / newline (bounded)
        i = start
        depth = 0
        n = len(masked)
        while i < n and i - start < 600:
            ch = masked[i]
            if ch in ("'", '"', "`"):
                quote = ch
                i += 1
                while i < n:
                    if masked[i] == "\\":
                        i += 2
                        continue
                    if masked[i] == quote:
                        i += 1
                        break
                    i += 1
                continue
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == ";" and depth <= 0:
                break
            elif ch == "\n" and depth <= 0:
                break
            i += 1
        expr = masked[start: i].strip()
        if not expr or not re.search(r"[\"'`]\s*/", expr):
            continue
        parsed = _eval_path_expr(expr)
        if parsed is None:
            continue
        line = line_offset + _line_at(original, start)
        key = (file_rel, line, parsed["path_template"])
        if key in covered:
            continue
        covered.add(key)
        out.append({
            "kind": "url_builder",
            "call_name": "return",
            "method": "GET",
            "method_source": "url_builder",
            "file": file_rel,
            "line": line,
            "raw_expression": expr[:200],
            "path_template": parsed["path_template"],
            "had_query": parsed["had_query"],
        })
    return out


def _extract_api_method_calls(
    masked: str,
    original: str,
    file_rel: str,
    api_map: dict[str, dict[str, Any]],
    *,
    line_offset: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for match in re.finditer(r"(?<![\w.$])api\.([A-Za-z_$][\w$]*)\s*\(", masked):
        method_name = match.group(1)
        line = line_offset + _line_at(original, match.start())
        entry = api_map.get(method_name)
        if not entry:
            unresolved.append({
                "kind": "unknown_api_method",
                "file": file_rel,
                "line": line,
                "api_method": method_name,
                "note": "api.<method> call has no URL mapping in lib/api.ts",
            })
            continue
        calls.append({
            "kind": "api_method_call",
            "call_name": "api." + method_name,
            "api_method": method_name,
            "method": entry["method"],
            "method_source": entry.get("method_source", "api_map"),
            "file": file_rel,
            "line": line,
            "raw_expression": "api." + method_name + "(...)",
            "path_template": entry["path_template"],
            "had_query": entry.get("had_query", False),
        })
    return calls, unresolved


def _build_api_method_map(api_ts_masked: str, api_ts_original: str) -> dict[str, dict[str, Any]]:
    """Map ``api.<method>`` names to URL/method using lib/api.ts method bodies."""
    text = api_ts_original
    start = text.find("export const api")
    if start < 0:
        start = 0
    end = text.find("\n};", start)
    if end < 0:
        end = len(text)
    block = text[start:end]
    block_masked = api_ts_masked[start:end]
    block_start_line = _line_at(text, start)
    ranges: list[tuple[str, int, int]] = []
    for match in re.finditer(r"^  ([A-Za-z_$][\w$]*)\s*\(", block, re.MULTILINE):
        ranges.append((match.group(1), match.start(), match.end()))
    # method bodies span from this method's definition to the next one
    method_ranges: list[tuple[str, int, int]] = []
    for i, (name, mstart, _mend) in enumerate(ranges):
        next_start = ranges[i + 1][1] if i + 1 < len(ranges) else len(block)
        method_ranges.append((name, mstart, next_start))
    calls, _unres = _extract_calls_from_masked(
        block_masked, block, "partner/web/frontend_src/src/lib/api.ts", line_offset=block_start_line - 1,
    )
    builders = _extract_url_builders(
        block_masked, block, "partner/web/frontend_src/src/lib/api.ts",
        existing=calls, line_offset=block_start_line - 1,
    )
    entries = calls + builders
    mapping: dict[str, dict[str, Any]] = {}
    for name, mstart, mend in method_ranges:
        lo = block_start_line - 1 + block.count("\n", 0, mstart)
        hi = block_start_line - 1 + block.count("\n", 0, mend)
        chosen = next((e for e in entries if lo <= e["line"] <= hi and e["kind"] != "url_builder"), None)
        if chosen is None:
            chosen = next((e for e in entries if lo <= e["line"] <= hi), None)
        if chosen is None:
            continue
        mapping[name] = {
            "path_template": chosen["path_template"],
            "method": chosen["method"],
            "method_source": "api_ts",
            "returns_url": chosen["kind"] == "url_builder",
            "line": chosen["line"],
        }
    return mapping


# ---------------------------------------------------------------------------
# links + polling + SSE
# ---------------------------------------------------------------------------

def _extract_links(text: str, file_rel: str, *, html: bool) -> list[dict[str, Any]]:
    masked = text
    if html:
        masked = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), masked, flags=re.S)
    links: list[dict[str, Any]] = []
    if html:
        pattern = re.compile(r"<a\b[^>]*\bhref\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
    else:
        pattern = re.compile(r"\bhref\s*=\s*[\"'](/(?:[^\"']*))[\"']")
    for match in pattern.finditer(masked):
        href = match.group(1).strip()
        if not href.startswith("/") or href.startswith("//"):
            continue
        line = _line_at(text, match.start())
        links.append({
            "kind": "link",
            "call_name": "href",
            "method": "GET",
            "method_source": "html_link" if html else "jsx_link",
            "file": file_rel,
            "line": line,
            "raw_expression": href[:120],
            "path_template": href.split("?", 1)[0].rstrip("/") or "/",
            "had_query": "?" in href,
        })
    return links


def _function_ranges(masked: str) -> list[dict[str, Any]]:
    """Approximate JS function ranges (name + body slice) for polling attribution."""
    out: list[dict[str, Any]] = []
    patterns = [
        re.compile(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{"),
        re.compile(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:useCallback\s*\(\s*)?(?:async\s*)?\([^)]*\)\s*=>\s*\{"),
        re.compile(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:useCallback\s*\(\s*)?(?:async\s*)?[A-Za-z_$][\w$]*\s*=>\s*\{"),
        re.compile(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*useCallback\s*\(\s*async\s*\([^)]*\)\s*=>\s*\{"),
    ]
    candidates: list[tuple[str, int]] = []
    for pattern in patterns:
        for match in pattern.finditer(masked):
            candidates.append((match.group(1), match.end() - 1))
    seen: set[tuple[int, str]] = set()
    for name, brace_idx in sorted(candidates, key=lambda x: x[1]):
        key = (brace_idx, name)
        if key in seen:
            continue
        seen.add(key)
        close_idx = _find_balanced(masked, brace_idx, "{", "}")
        if close_idx < 0:
            continue
        out.append({
            "name": name,
            "start": brace_idx,
            "end": close_idx,
            "start_line": _line_at(masked, brace_idx),
            "end_line": _line_at(masked, close_idx),
        })
    return out


def _build_function_path_map(
    masked: str,
    original: str,
    file_rel: str,
    api_map: dict[str, dict[str, Any]],
    *,
    html: bool,
) -> dict[str, dict[str, Any]]:
    """Map function name -> direct API paths + called function names."""
    ranges = _function_ranges(masked)
    result: dict[str, dict[str, Any]] = {}
    for fn in ranges:
        body_masked = masked[fn["start"]: fn["end"] + 1]
        body_orig = original[fn["start"]: fn["end"] + 1]
        line_offset = fn["start_line"] - 1
        paths: list[str] = []
        calls, _unres = _extract_calls_from_masked(
            body_masked, body_orig, file_rel, line_offset=line_offset,
        )
        paths.extend(c["path_template"] for c in calls)
        if not html:
            method_calls, _ = _extract_api_method_calls(
                body_masked, body_orig, file_rel, api_map, line_offset=line_offset,
            )
            paths.extend(c["path_template"] for c in method_calls)
        called_names = sorted({
            m.group(1) for m in re.finditer(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", body_masked)
        })
        prev = result.get(fn["name"])
        if prev:
            prev["paths"] = sorted(set(prev["paths"]) | set(paths))
            prev["calls"] = sorted(set(prev["calls"]) | set(called_names))
            prev["line"] = min(prev["line"], fn["start_line"])
        else:
            result[fn["name"]] = {
                "line": fn["start_line"],
                "paths": sorted(set(paths)),
                "calls": called_names,
            }
    return result


def _resolve_function_paths(
    name: str, fn_map: dict[str, dict[str, Any]], *, depth: int = 0, seen: set[str] | None = None,
) -> list[str]:
    seen = set() if seen is None else seen
    if depth > 3 or name in seen or name not in fn_map:
        return []
    seen.add(name)
    row = fn_map[name]
    out = list(row.get("paths") or [])
    for callee in row.get("calls") or []:
        if callee in fn_map:
            out.extend(_resolve_function_paths(callee, fn_map, depth=depth + 1, seen=seen))
    return out


def _extract_polling(
    masked: str,
    original: str,
    file_rel: str,
    fn_map: dict[str, dict[str, Any]],
    *,
    html: bool,
    line_offset: int = 0,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for match in re.finditer(r"\bsetInterval\s*\(", masked):
        open_idx = match.end() - 1
        close_idx = _find_balanced(masked, open_idx)
        if close_idx < 0:
            continue
        args = _split_top(masked[open_idx + 1: close_idx], ",")
        if len(args) < 2:
            continue
        callback = args[0].strip()
        interval_expr = args[1].strip()
        interval_ms = int(interval_expr) if re.fullmatch(r"\d+", interval_expr) else None
        paths: list[str] = []
        calls, _ = _extract_calls_from_masked(callback, callback, file_rel)
        paths.extend(c["path_template"] for c in calls)
        if not html:
            method_calls, _ = _extract_api_method_calls(callback, callback, file_rel, api_map={})
            paths.extend(c["path_template"] for c in method_calls)
        for ident in re.findall(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", callback):
            if ident in fn_map:
                paths.extend(_resolve_function_paths(ident, fn_map))
        # direct bare function references: setInterval(tick, 3000)
        if re.fullmatch(r"[A-Za-z_$][\w$]*", callback) and callback in fn_map:
            paths.extend(_resolve_function_paths(callback, fn_map))
        line = line_offset + _line_at(original, match.start())
        out.append({
            "kind": "setInterval",
            "file": file_rel,
            "line": line,
            "interval_ms": interval_ms,
            "interval_expr": interval_expr[:80],
            "visibility_gated": ("visibilityState" in masked[open_idx:close_idx] or "document.hidden" in masked[open_idx:close_idx]),
            "context": callback[:160].replace("\n", " "),
            "related_paths": sorted(set(p for p in paths if p)),
            "attribution": "heuristic: API paths found in the callback/function it calls (depth<=3)",
        })
    # recursive setTimeout polling: callback declares/uses a poll function that
    # calls setTimeout again.
    for match in re.finditer(r"\bsetTimeout\s*\(", masked):
        open_idx = match.end() - 1
        close_idx = _find_balanced(masked, open_idx)
        if close_idx < 0:
            continue
        inner = masked[open_idx + 1: close_idx]
        if "setTimeout" not in inner:
            continue
        args = _split_top(inner, ",")
        if len(args) < 2:
            continue
        callback = args[0].strip()
        delay_expr = args[1].strip()
        if not re.fullmatch(r"\d+", delay_expr):
            continue
        repeat_ms = None
        repeat = re.search(r"setTimeout\s*\(\s*[A-Za-z_$][\w$]*\s*,\s*(\d+)", inner)
        if repeat:
            repeat_ms = int(repeat.group(1))
        paths: list[str] = []
        calls, _ = _extract_calls_from_masked(callback, callback, file_rel)
        paths.extend(c["path_template"] for c in calls)
        for ident in re.findall(r"(?<![\w.$])([A-Za-z_$][\w$]*)\s*\(", callback):
            if ident in fn_map:
                paths.extend(_resolve_function_paths(ident, fn_map))
        out.append({
            "kind": "recursive_timeout",
            "file": file_rel,
            "line": line_offset + _line_at(original, match.start()),
            "interval_ms": repeat_ms if repeat_ms is not None else int(delay_expr),
            "initial_delay_ms": int(delay_expr),
            "repeat_ms": repeat_ms,
            "visibility_gated": ("visibilityState" in inner or "document.hidden" in inner),
            "context": callback[:160].replace("\n", " "),
            "related_paths": sorted(set(p for p in paths if p)),
            "attribution": "heuristic: API paths found in the polling callback/functions it calls",
        })
    return out


def _extract_sse(
    calls: list[dict[str, Any]], original: str, file_rel: str,
) -> list[dict[str, Any]]:
    streams: list[dict[str, Any]] = []
    for call in calls:
        if call["kind"] != "eventsource":
            continue
        lines = original.splitlines()
        lo = max(0, call["line"] - 3)
        hi = min(len(lines), call["line"] + 25)
        window = "\n".join(lines[lo:hi])
        has_onerror = "onerror" in window
        closes = bool(re.search(r"\.close\s*\(", window))
        if has_onerror and closes:
            reconnect = "none"
            note = "onerror handler closes the EventSource -> no reconnect"
        elif has_onerror:
            reconnect = "browser_auto_reconnect"
            note = "onerror does not close -> browser EventSource auto-reconnect"
        else:
            reconnect = "unknown"
            note = "no onerror handler in the surrounding window"
        streams.append({
            "file": call["file"],
            "line": call["line"],
            "path_template": call["path_template"],
            "method": "GET",
            "reconnect": reconnect,
            "note": note,
        })
    return streams


# ---------------------------------------------------------------------------
# URL-map matching
# ---------------------------------------------------------------------------

def _path_segments(path: str) -> list[str]:
    stripped = path.strip("/")
    return stripped.split("/") if stripped else []


def _route_matches_call(route_path: str, call_path: str) -> bool:
    route_segs = _path_segments(route_path)
    call_segs = _path_segments(call_path)
    path_param_idx = next(
        (i for i, seg in enumerate(route_segs) if seg.startswith("<path:")), None,
    )
    if path_param_idx is not None:
        if len(call_segs) < path_param_idx + 1:
            return False
        for i in range(path_param_idx):
            r, c = route_segs[i], call_segs[i]
            if not (c == "{}" or r.startswith("<") or r == c):
                return False
        return True
    if len(route_segs) != len(call_segs):
        return False
    for r, c in zip(route_segs, call_segs):
        if c == "{}" or r.startswith("<") or r == c:
            continue
        return False
    return True


def _match_routes(
    call_path: str, method: str, routes: list[dict[str, Any]],
) -> dict[str, Any]:
    matches = [r for r in routes if _route_matches_call(r["path"], call_path)]
    matches.sort(key=lambda r: (
        sum(1 for seg in _path_segments(r["path"]) if seg.startswith("<")),
        r["path"],
    ))
    if not matches:
        return {
            "in_url_map": False,
            "route_paths": [],
            "primary_route": "",
            "route_methods": [],
            "method_allowed": False,
            "documented": False,
            "undocumented_routes": [],
            "doc_refs": [],
            "route_kind": "",
        }
    allowed_methods = sorted({m for r in matches for m in r["methods"]})
    method_allowed = method in allowed_methods
    documented_matches = [r for r in matches if r["documentation"]["has"]]
    undocumented_routes = sorted({
        r["path"] for r in matches if not r["documentation"]["has"]
    })
    doc_refs: list[dict[str, Any]] = []
    for r in documented_matches:
        for ref in r["documentation"].get("refs") or []:
            row = {"route": r["path"], **ref}
            if row not in doc_refs:
                doc_refs.append(row)
            if len(doc_refs) >= 4:
                break
        if len(doc_refs) >= 4:
            break
    primary = matches[0]
    return {
        "in_url_map": True,
        "route_paths": sorted({r["path"] for r in matches}),
        "primary_route": primary["path"],
        "route_methods": allowed_methods,
        "method_allowed": method_allowed,
        "documented": bool(matches) and not undocumented_routes,
        "undocumented_routes": undocumented_routes,
        "doc_refs": doc_refs,
        "route_kind": primary["kind"],
        "route_surface": primary["surface"],
    }


def _is_file_route(route_path: str) -> bool:
    if route_path.startswith("/static/"):
        return True
    return any(p.search(route_path) for p in FILE_ROUTE_PATTERNS)


def _test_refs_for_path(
    path_template: str, tests: list[tuple[str, str]], *, limit: int = 4,
) -> list[dict[str, Any]]:
    regex = api_audit.route_regex(path_template)
    refs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rel, text in tests:
        match = regex.search(text)
        if not match or rel in seen:
            continue
        seen.add(rel)
        refs.append({"file": rel, "line": api_audit._line_of(text, match.start())})
        if len(refs) >= limit:
            break
    return refs


# ---------------------------------------------------------------------------
# audit
# ---------------------------------------------------------------------------

def audit_frontend(root: str | Path | None = None) -> dict[str, Any]:
    """Build the frontend protocol audit report (read-only; deterministic)."""
    root_path = Path(root).resolve() if root else ROOT
    routes = api_audit.documented_route_map(root_path)
    tests = api_audit.load_test_corpus(root_path)

    ts_paths = [
        p for p in _iter_files(root_path, "partner/web/frontend_src/src", TS_EXTENSIONS)
        if "/test/" not in _rel(p, root_path)
    ]
    test_ts_paths = [
        p for p in _iter_files(root_path, "partner/web/frontend_src/src", TS_EXTENSIONS)
        if "/test/" in _rel(p, root_path)
    ]
    html_paths = sorted((root_path / "partner" / "web").glob("*_static.html"))

    # api.ts method map
    api_map: dict[str, dict[str, Any]] = {}
    api_ts_path = root_path / "partner" / "web" / "frontend_src" / "src" / "lib" / "api.ts"
    if api_ts_path.is_file():
        api_text = api_ts_path.read_text(encoding="utf-8", errors="replace")
        api_masked = _mask_js_comments(api_text)
        api_map = _build_api_method_map(api_masked, api_text)

    url_calls: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    polling: list[dict[str, Any]] = []
    func_map_cache: dict[str, dict[str, dict[str, Any]]] = {}

    for path in ts_paths:
        rel = _rel(path, root_path)
        text = path.read_text(encoding="utf-8", errors="replace")
        masked = _mask_js_comments(text)
        calls, unres = _extract_calls_from_masked(masked, text, rel)
        builders = _extract_url_builders(masked, text, rel, existing=calls)
        method_calls, unres2 = _extract_api_method_calls(masked, text, rel, api_map)
        url_calls.extend(calls + builders + method_calls)
        unresolved.extend(unres + unres2)
        links.extend(_extract_links(text, rel, html=False))
        fn_map = _build_function_path_map(masked, text, rel, api_map, html=False)
        func_map_cache[rel] = fn_map
        polling.extend(_extract_polling(masked, text, rel, fn_map, html=False, line_offset=0))

    for path in html_paths:
        rel = _rel(path, root_path)
        html = path.read_text(encoding="utf-8", errors="replace")
        links.extend(_extract_links(html, rel, html=True))
        for script_match in re.finditer(r"<script\b[^>]*>(.*?)</script>", html, re.S | re.I):
            js = script_match.group(1)
            js_start = script_match.start(1)
            line_offset = html.count("\n", 0, js_start)
            js_masked = _mask_js_comments(js)
            calls, unres = _extract_calls_from_masked(
                js_masked, js, rel, line_offset=line_offset,
            )
            builders = _extract_url_builders(
                js_masked, js, rel, existing=calls, line_offset=line_offset,
            )
            url_calls.extend(calls + builders)
            unresolved.extend(unres)
            fn_map = _build_function_path_map(js_masked, js, rel, {}, html=True)
            func_map_cache[rel] = fn_map
            polling.extend(_extract_polling(js_masked, js, rel, fn_map, html=True, line_offset=line_offset))

    # sort + dedupe URL calls (same file/line/path/kind)
    deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
    for call in url_calls:
        key = (call["file"], call["line"], call["path_template"], call["kind"], call.get("call_name", ""))
        if key not in deduped:
            deduped[key] = call
    url_calls = sorted(deduped.values(), key=lambda c: (c["file"], c["line"], c["path_template"], c["kind"]))
    links = sorted(
        {(l["file"], l["line"], l["path_template"]): l for l in links}.values(),
        key=lambda c: (c["file"], c["line"], c["path_template"]),
    )
    unresolved = sorted(
        {(u["file"], u["line"], u["kind"], u.get("argument", u.get("api_method", ""))): u for u in unresolved}.values(),
        key=lambda c: (c["file"], c["line"], c["kind"]),
    )
    polling = sorted(
        {(p["file"], p["line"], p["kind"], p["interval_ms"]): p for p in polling}.values(),
        key=lambda p: (p["file"], p["line"], p["kind"]),
    )

    def _enrich(entry: dict[str, Any], *, is_link: bool = False) -> dict[str, Any]:
        contract = _match_routes(entry["path_template"], entry["method"], routes)
        gaps: list[str] = []
        if not contract["in_url_map"]:
            gaps.append("unmapped")
        else:
            if not contract["documented"]:
                gaps.append("undocumented")
            if not contract["method_allowed"]:
                gaps.append("method_mismatch")
        is_new = _new_surface_path(entry["path_template"])
        if is_new and entry["file"].endswith("_static.html") and entry["path_template"] == "/api/session":
            is_new = False
        row = {
            **entry,
            "is_new_surface": is_new,
            "is_link": is_link,
            "in_url_map": contract["in_url_map"],
            "route_paths": contract["route_paths"],
            "primary_route": contract["primary_route"],
            "route_methods": contract["route_methods"],
            "method_allowed": contract["method_allowed"],
            "documented": contract["documented"],
            "undocumented_routes": contract["undocumented_routes"],
            "doc_refs": contract["doc_refs"],
            "route_kind": contract["route_kind"],
            "gaps": gaps,
            "gap_count": len(gaps),
        }
        if contract["route_paths"] and _is_file_route(contract["route_paths"][0]):
            row["file_read"] = True
        return row

    url_calls = [_enrich(c) for c in url_calls]
    links = [_enrich(l, is_link=True) for l in links]

    # enrich polling with URL-map info for related paths
    for row in polling:
        matches = []
        for path_template in row.get("related_paths") or []:
            contract = _match_routes(path_template, "GET", routes)
            matches.append({
                "path_template": path_template,
                "in_url_map": contract["in_url_map"],
                "documented": contract["documented"],
                "route_paths": contract["route_paths"],
            })
        row["related"] = matches

    # SSE reconnect hints need the full source text around each EventSource call.
    sse_rows: list[dict[str, Any]] = []
    for call in url_calls:
        if call["kind"] != "eventsource":
            continue
        source_path = root_path / call["file"]
        text = source_path.read_text(encoding="utf-8", errors="replace") if source_path.is_file() else ""
        streams = _extract_sse([call], text, call["file"])
        for stream in streams:
            match = _match_routes(stream["path_template"], "GET", routes)
            sse_rows.append({
                **stream,
                "in_url_map": match["in_url_map"],
                "documented": match["documented"],
                "route_paths": match["route_paths"],
                "doc_refs": match["doc_refs"],
                "gaps": ([] if match["in_url_map"] and match["documented"] else
                         (["unmapped"] if not match["in_url_map"] else ["undocumented"])),
            })
    sse_rows.sort(key=lambda r: (r["file"], r["line"]))

    # direct backend file reads / downloads / static assets
    direct_reads: list[dict[str, Any]] = []
    api_links = [l for l in links if l["path_template"].startswith("/api/")]
    for entry in list(url_calls) + api_links:
        is_static = entry["path_template"].startswith("/static/")
        matched_file = bool(entry.get("file_read")) or is_static
        if not matched_file and entry["is_link"] and any(
            p in entry["path_template"] for p in ("/export", "/download", "/preview")
        ):
            matched_file = True
        if not matched_file:
            continue
        direct_reads.append({
            "file": entry["file"],
            "line": entry["line"],
            "kind": entry["kind"],
            "path_template": entry["path_template"],
            "method": entry["method"],
            "is_static_asset": is_static,
            "in_url_map": entry["in_url_map"],
            "documented": entry["documented"],
            "route_paths": entry["route_paths"],
            "gaps": entry["gaps"],
        })
    # explicit dynamic URL references (artifact.url / fetch(src) etc.)
    dynamic_refs: list[dict[str, Any]] = []
    for path in ts_paths:
        rel = _rel(path, root_path)
        text = path.read_text(encoding="utf-8", errors="replace")
        for idx, line in enumerate(text.splitlines(), 1):
            if re.search(r"\b(?:artifact|file|image|attachment)\.(?:url|download_url)\b", line) or \
                    re.search(r"\bfetch\(\s*src\s*\)", line) or re.search(r"\bsrc=\{", line) and "http" not in line:
                dynamic_refs.append({
                    "file": rel,
                    "line": idx,
                    "excerpt": line.strip()[:140],
                    "note": "runtime URL (server-projected artifact/upload/screenshot); not statically resolvable",
                })
    dynamic_refs = sorted(
        {(d["file"], d["line"], d["excerpt"]): d for d in dynamic_refs}.values(),
        key=lambda d: (d["file"], d["line"]),
    )

    # static assets discovered as URL builders (/static/...)
    static_assets: list[dict[str, Any]] = []
    for entry in url_calls:
        if entry["path_template"].startswith("/static/"):
            static_assets.append({
                "file": entry["file"],
                "line": entry["line"],
                "path_template": entry["path_template"],
                "in_url_map": entry["in_url_map"],
                "documented": entry["documented"],
            })
    # /static/brand/favicon-${theme}.png is a static file, not an app API route.
    static_assets = [s for s in static_assets if s["path_template"].startswith("/static/brand/")]

    # new protocol surface
    new_entries = [e for e in url_calls + links if e["is_new_surface"]]
    for entry in new_entries:
        entry["test_refs"] = _test_refs_for_path(entry["path_template"], tests)
    new_gaps = [
        {
            "file": e["file"],
            "line": e["line"],
            "method": e["method"],
            "path_template": e["path_template"],
            "kind": e["kind"],
            "gaps": e["gaps"],
            "test_refs": e.get("test_refs") or [],
        }
        for e in new_entries if e["gaps"]
    ]
    new_surface_status = "present" if new_entries else "pending"

    all_entries = url_calls + links
    gap_kind_counts: dict[str, int] = {}
    gap_examples: dict[str, list[str]] = {}
    for e in all_entries:
        for gap in e["gaps"]:
            gap_kind_counts[gap] = gap_kind_counts.get(gap, 0) + 1
            gap_examples.setdefault(gap, []).append(f"{e['file']}:{e['line']} {e['method']} {e['path_template']}")
    for u in unresolved:
        gap_kind_counts["unresolved_expression"] = gap_kind_counts.get("unresolved_expression", 0) + 1
        gap_examples.setdefault("unresolved_expression", []).append(
            f"{u['file']}:{u['line']} {u['kind']} {u.get('argument') or u.get('api_method', '')}"
        )

    old_gap_rows = sorted(
        (e for e in all_entries if not e["is_new_surface"] and e["gaps"]),
        key=lambda e: (-e["gap_count"], e["path_template"], e["file"], e["line"]),
    )
    documented_routes = [
        f"{r['method']} {r['path']}" for r in routes if r["documentation"]["has"]
    ]
    summary = {
        "files_scanned": {
            "ts_tsx": len(ts_paths),
            "ts_tsx_tests_excluded": len(test_ts_paths),
            "static_html": [_rel(p, root_path) for p in html_paths],
        },
        "counts": {
            "url_calls": len(url_calls),
            "links": len(links),
            "unresolved": len(unresolved),
            "polling": len(polling),
            "sse_streams": len(sse_rows),
            "direct_file_reads": len(direct_reads),
            "dynamic_refs": len(dynamic_refs),
            "new_surface_entries": len(new_entries),
        },
        "coverage": {
            "calls_in_url_map": sum(1 for e in url_calls if e["in_url_map"]),
            "calls_documented": sum(1 for e in url_calls if e["documented"]),
            "calls_method_allowed": sum(1 for e in url_calls if e["method_allowed"]),
            "links_in_url_map": sum(1 for e in links if e["in_url_map"]),
            "links_documented": sum(1 for e in links if e["documented"]),
            "new_surface_in_url_map": sum(1 for e in new_entries if e["in_url_map"]),
            "new_surface_documented": sum(1 for e in new_entries if e["documented"]),
            "new_surface_tested": sum(1 for e in new_entries if e.get("test_refs")),
        },
        "gap_kind_counts": dict(sorted(gap_kind_counts.items())),
        "old_entries_with_gaps": len(old_gap_rows),
        "legacy_gaps": {
            "blocking": False,
            "entries_with_gaps": len(old_gap_rows),
            "by_kind": dict(sorted({
                gap: sum(1 for e in old_gap_rows if gap in e["gaps"])
                for gap in {g for e in old_gap_rows for g in e["gaps"]}
            }.items())),
            "note": (
                "old frontend calls/links gaps are reported honestly and are non-blocking "
                "for --strict, which only enforces new review/improve calls"
            ),
        },
        "new_surface": {
            "status": new_surface_status,
            "pending_stage": "P3" if not new_entries else "",
            "zero_gap": (not new_gaps) if new_entries else None,
            "entries": [
                {"file": e["file"], "line": e["line"], "kind": e["kind"],
                 "method": e["method"], "path_template": e["path_template"],
                 "in_url_map": e["in_url_map"], "documented": e["documented"],
                 "gaps": e["gaps"], "test_refs": e.get("test_refs") or []}
                for e in new_entries
            ],
            "gaps": new_gaps,
        },
        "polling_intervals": [
            {"file": p["file"], "line": p["line"], "kind": p["kind"],
             "interval_ms": p["interval_ms"], "interval_expr": p.get("interval_expr", ""),
             "related_paths": p["related_paths"]}
            for p in polling
        ],
        "sse": [
            {"file": s["file"], "line": s["line"], "path_template": s["path_template"],
             "reconnect": s["reconnect"], "in_url_map": s["in_url_map"],
             "documented": s["documented"], "gaps": s["gaps"]}
            for s in sse_rows
        ],
        "direct_file_reads": direct_reads,
        "app_url_map": {"method_routes": len(routes), "api_routes": sum(1 for r in routes if r["kind"] == "api")},
        "documented_whitelist": {
            "count": len(documented_routes),
            "routes": documented_routes,
            "static_whitelist": ["/static/*"],
        },
        "tsc": {
            "command": "cd partner/web/frontend_src && npx tsc --noEmit",
            "npm_script": "npm run typecheck",
            "ran": False,
            "note": "TypeScript typecheck is separate from this static protocol audit; run the command in CI/dev.",
        },
        "docs_tests": {
            "api_route_map": "live Flask URL map from audit_api_protocol.documented_route_map()",
            "documentation": "docs/rsi/**/*.md + docs-local/evidence/**/*.md (audit reports/P5.md excluded)",
            "tests": "tests/**/*.py + partner/web/frontend_src/src/test/**/*.{ts,tsx}",
        },
    }

    strict = {
        "enabled": False,
        "status": "report_only",
        "exit_code": 0,
        "new_surface_status": new_surface_status,
        "zero_gap": (not new_gaps) if new_entries else False,
        "gaps": new_gaps,
        "reason": "report-only run (no --strict)",
    }
    report = {
        "schema_version": SCHEMA_VERSION,
        "audit": AUDIT_NAME,
        "generated_by": "scripts/audit_frontend_protocol.py",
        "scope": {
            "sources": (
                "partner/web/frontend_src/src/**/*.{ts,tsx} (src/test excluded from production calls) + "
                "partner/web/*_static.html"
            ),
            "api_map": "live Flask URL map + documented whitelist (docs/rsi/** + docs-local/evidence/**)",
            "new_surface": (
                "URL calls/links to /api/improve*, /improve*, /system, or review-family paths not in the "
                f"base-{BASE_HEAD} review call list"
            ),
        },
        "methodology": {
            "extraction": (
                "Comment-masked JS/TS/HTML-script scanning of fetch()/request()/api()/post()/EventSource() "
                "call expressions and return-statement URL builders; string concatenation and template "
                "literals are converted to path templates where dynamic values become {} and query strings "
                "are stripped. api.<method>() call sites are resolved through lib/api.ts method bodies. "
                "URL builders and api method calls are reported separately from raw fetch requests."
            ),
            "comparison": (
                "Each path template is matched by segment against the live Flask URL map ({} or a route "
                "parameter matches a segment; <path:...> matches the remainder). A call is documented only "
                "when every matched route is documented; method_allowed checks the call method against the "
                "matched routes' methods."
            ),
            "polling": (
                "setInterval callbacks and self-recursive setTimeout poll functions are reported with the "
                "literal interval; related_paths are a heuristic attribution via API calls in the callback "
                "and functions it calls (depth <= 3). Visibility gating and non-polling setTimeout toasts "
                "are distinguished."
            ),
            "sse": (
                "EventSource URLs are reported with a reconnect hint: onerror + close() -> no reconnect; "
                "onerror without close -> browser auto-reconnect; no onerror -> unknown."
            ),
            "direct_file_reads": (
                "Calls/links matching /download, /preview, /uploads/<name>, /screenshot, /export or "
                "/static/* are listed as direct backend file reads; runtime server-projected URLs "
                "(artifact.url, fetch(src), <img src>) are listed separately as dynamic_refs."
            ),
        },
        "summary": summary,
        "strict": strict,
        "top_old_gaps": {
            "by_kind": dict(sorted(gap_kind_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
            "examples_by_kind": {k: sorted(v)[:20] for k, v in sorted(gap_examples.items())},
            "top_entries": [
                {"file": e["file"], "line": e["line"], "kind": e["kind"],
                 "method": e["method"], "path_template": e["path_template"], "gaps": e["gaps"]}
                for e in old_gap_rows[:25]
            ],
        },
        "url_calls": url_calls,
        "links": links,
        "unresolved": unresolved,
        "polling": polling,
        "sse": sse_rows,
        "direct_file_reads": direct_reads,
        "static_assets": static_assets,
        "dynamic_refs": dynamic_refs,
    }
    return report


def apply_strict(report: dict[str, Any]) -> dict[str, Any]:
    entries = [e for e in (report.get("url_calls") or []) + (report.get("links") or []) if e.get("is_new_surface")]
    gaps = [
        {"file": e["file"], "line": e["line"], "method": e["method"],
         "path_template": e["path_template"], "kind": e["kind"], "gaps": e["gaps"]}
        for e in entries if e["gaps"]
    ]
    if not entries:
        strict = {
            "enabled": True,
            "status": "pending",
            "exit_code": 2,
            "new_surface_status": "pending",
            "zero_gap": False,
            "gaps": [],
            "reason": "no new review/improve frontend calls found yet (pending P3); rerun after P3 lands",
        }
    elif gaps:
        strict = {
            "enabled": True,
            "status": "fail",
            "exit_code": 1,
            "new_surface_status": "present",
            "zero_gap": False,
            "gaps": gaps,
            "reason": (
                f"{len(gaps)} new review/improve frontend call(s) have protocol gaps: "
                + ", ".join(sorted({g for row in gaps for g in row["gaps"]}))
            ),
        }
    else:
        strict = {
            "enabled": True,
            "status": "pass",
            "exit_code": 0,
            "new_surface_status": "present",
            "zero_gap": True,
            "gaps": [],
            "reason": "all new review/improve frontend calls match the URL map and documented whitelist",
        }
    legacy = report.get("summary", {}).get("legacy_gaps") or {}
    strict["legacy_gaps_non_blocking"] = {
        "entries_with_gaps": legacy.get("entries_with_gaps", 0),
        "by_kind": legacy.get("by_kind", {}),
    }
    report["strict"] = strict
    return report


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------

def _pct(n: int, total: int) -> str:
    return f"{n}/{total} ({n * 100.0 / total:.1f}%)" if total else "0/0 (0.0%)"


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    c = s["counts"]
    cov = s["coverage"]
    lines: list[str] = []
    lines.append("# 前端协议体检报告（P5 / audit-frontend-protocol）")
    lines.append("")
    lines.append("本报告由 `scripts/audit_frontend_protocol.py` 自动生成，确定性输出（无时间戳）。")
    lines.append("")
    lines.append("## 范围与方法")
    lines.append("")
    lines.append("- 生产前端源码：`partner/web/frontend_src/src/**/*.{ts,tsx}`（`src/test` 不计入生产调用，单独计数）；静态页：%s。" % (
        ", ".join(f"`{p}`" for p in s["files_scanned"]["static_html"]) or "无"))
    lines.append("- 扫描 `fetch()` / `request()` / `api()` / `post()` / `EventSource()` 调用、`return` URL 构造器与 `api.<method>()` 调用点；把字符串拼接/模板字面量归一化为路径模板（动态段 `{}`，查询串剥离）。")
    lines.append("- 对比 live Flask URL map 与已文档化 API 白名单（`docs/rsi/**` + `docs-local/evidence/**`，排除本报告与 `P5.md`）。")
    lines.append("- 另报告：直接后端文件读取/下载、轮询间隔、SSE 重连行为、动态 URL 引用；TypeScript `tsc` 单独给出命令（不在本脚本运行）。")
    lines.append("")
    lines.append("## 新协议面（review / improve）前端调用状态")
    lines.append("")
    ns = s["new_surface"]
    strict = report.get("strict") or {}
    if ns["status"] == "present":
        lines.append("- 状态：**present**（%d 条新调用/链接）" % len(ns["entries"]))
        lines.append("- 零缺口：**%s**" % ("是" if ns["zero_gap"] else "否"))
        lines.append("")
        lines.append("| 文件:行 | 方法 | 路径模板 | 类型 | 在 URL map | 已文档化 | 缺口 | 测试引用 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for e in ns["entries"]:
            lines.append("| %s:%s | %s | `%s` | %s | %s | %s | %s | %s |" % (
                e["file"], e["line"], e["method"], e["path_template"], e["kind"],
                "是" if e["in_url_map"] else "否", "是" if e["documented"] else "否",
                ", ".join(e["gaps"]) or "—",
                ", ".join(f"{r['file']}:{r['line']}" for r in (e.get("test_refs") or [])[:2]) or "—"))
        if ns["gaps"]:
            lines.append("")
            lines.append("新协议面缺口：%d 条（见上表）。" % len(ns["gaps"]))
    else:
        lines.append("- 状态：**pending P3**（尚未发现 improve/system 新前端调用）。")
        lines.append("- `--strict` 返回 **exit 2（pending）**。")
    lines.append("")
    if strict.get("enabled"):
        lines.append("- 本次 `--strict`：**%s**（exit %s）— %s" % (
            strict.get("status"), strict.get("exit_code"), strict.get("reason", "")))
        lines.append("")
    lines.append("## 扫描计数与覆盖")
    lines.append("")
    lines.append("| 项目 | 数量 |")
    lines.append("| --- | --- |")
    for label, key in (
        ("TS/TSX 生产文件", "ts_tsx"), ("TS/TSX 测试文件（排除）", "ts_tsx_tests_excluded"),
    ):
        lines.append("| %s | %d |" % (label, s["files_scanned"][key]))
    for label, key in (
        ("URL 调用/构造/调用点", "url_calls"), ("页面/下载链接", "links"),
        ("未解析动态调用", "unresolved"), ("轮询项", "polling"), ("SSE 流", "sse_streams"),
        ("直接文件读取/下载", "direct_file_reads"), ("动态 URL 引用", "dynamic_refs"),
        ("新协议面调用/链接", "new_surface_entries"),
    ):
        lines.append("| %s | %d |" % (label, c[key]))
    lines.append("")
    lines.append("| 覆盖项 | 覆盖 | 说明 |")
    lines.append("| --- | --- | --- |")
    lines.append("| URL 调用在 URL map | %s | 共 %d 条 URL 调用 |" % (_pct(cov["calls_in_url_map"], c["url_calls"]), c["url_calls"]))
    lines.append("| URL 调用已文档化 | %s | 所有匹配路由均有文档 |" % _pct(cov["calls_documented"], c["url_calls"]))
    lines.append("| URL 调用的 method 合法 | %s | 调用方法与路由方法一致 |" % _pct(cov["calls_method_allowed"], c["url_calls"]))
    lines.append("| 链接在 URL map / 已文档化 | %s / %s | 共 %d 条链接 |" % (
        _pct(cov["links_in_url_map"], c["links"]), _pct(cov["links_documented"], c["links"]), c["links"]))
    lines.append("| 新协议面在 URL map / 已文档化 / 有测试引用 | %s / %s / %s | 共 %d 条 |" % (
        _pct(cov["new_surface_in_url_map"], c["new_surface_entries"]),
        _pct(cov["new_surface_documented"], c["new_surface_entries"]),
        _pct(cov["new_surface_tested"], c["new_surface_entries"]),
        c["new_surface_entries"]))
    lines.append("")
    lines.append("## 直接后端文件读取 / 下载")
    lines.append("")
    reads = s["direct_file_reads"]
    if reads:
        lines.append("| 文件:行 | 方法 | 路径模板 | 类型 | 在 URL map | 已文档化 | 缺口 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for r in reads:
            lines.append("| %s:%s | %s | `%s` | %s | %s | %s | %s |" % (
                r["file"], r["line"], r["method"], r["path_template"], r["kind"],
                "是" if r["in_url_map"] else "否", "是" if r["documented"] else "否",
                ", ".join(r["gaps"]) or "—"))
    else:
        lines.append("未发现直接后端文件读取/下载。")
    lines.append("")
    lines.append("动态 URL 引用（服务端投影的 artifact/upload/screenshot 等，静态不可解析）：%d 处（见 JSON `dynamic_refs`）。" % c["dynamic_refs"])
    lines.append("")
    lines.append("## 轮询间隔")
    lines.append("")
    if s["polling_intervals"]:
        lines.append("| 文件:行 | 类型 | 间隔(ms) | 关联 API 路径（启发式） |")
        lines.append("| --- | --- | --- | --- |")
        for p in s["polling_intervals"]:
            interval = (str(p["interval_ms"]) if p["interval_ms"] is not None
                        else "表达式 `%s`" % p.get("interval_expr", "?"))
            lines.append("| %s:%s | %s | %s | %s |" % (
                p["file"], p["line"], p["kind"], interval,
                ", ".join(f"`{x}`" for x in p["related_paths"]) or "—"))
    else:
        lines.append("未发现轮询。")
    lines.append("")
    lines.append("## SSE / 重连")
    lines.append("")
    if s["sse"]:
        lines.append("| 文件:行 | 路径 | 重连行为 | 在 URL map | 已文档化 | 缺口 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for st in s["sse"]:
            lines.append("| %s:%s | `%s` | %s | %s | %s | %s |" % (
                st["file"], st["line"], st["path_template"], st["reconnect"],
                "是" if st["in_url_map"] else "否", "是" if st["documented"] else "否",
                ", ".join(st["gaps"]) or "—"))
    else:
        lines.append("未发现 SSE（EventSource）使用。")
    lines.append("")
    lines.append("## 旧调用 Top 缺口（如实报告，默认不失败）")
    lines.append("")
    top = report["top_old_gaps"]
    if top["top_entries"]:
        lines.append("| 文件:行 | 方法 | 路径模板 | 类型 | 缺口 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in top["top_entries"][:20]:
            lines.append("| %s:%s | %s | `%s` | %s | %s |" % (
                row["file"], row["line"], row["method"], row["path_template"], row["kind"],
                ", ".join(row["gaps"])))
    else:
        lines.append("旧调用无缺口。")
    lines.append("")
    if s["gap_kind_counts"]:
        lines.append("缺口分布：" + "，".join(f"`{k}`={v}" for k, v in sorted(s["gap_kind_counts"].items())) + "。")
        lines.append("")
    lines.append("## TypeScript 类型检查（独立命令）")
    lines.append("")
    lines.append("- 命令：`%s`（或 `cd partner/web/frontend_src && npm run typecheck`）。" % s["tsc"]["command"])
    lines.append("- 本审计**未运行** tsc：协议体检只做静态 URL/契约扫描；tsc 属独立检查步骤。")
    lines.append("")
    lines.append("## 方法学与局限")
    lines.append("")
    for key in ("extraction", "comparison", "polling", "sse", "direct_file_reads"):
        lines.append("- **%s**: %s" % (key, report["methodology"][key]))
    lines.append("")
    lines.append("## 严格模式（--strict）")
    lines.append("")
    lines.append("- 默认（不带 `--strict`）：只输出报告，退出码 0；旧调用缺口（`legacy_gap`，非阻塞）不会让 CI 失败。")
    lines.append("- `--strict`：只对 base HEAD 之后新增的 review/improve 前端调用/链接做零缺口门禁。")
    lines.append("  - 尚未发现新调用（pending P3）→ exit 2；")
    lines.append("  - 存在 unmapped / undocumented / method_mismatch → exit 1；")
    lines.append("  - 零缺口 → exit 0。")
    lines.append("")
    lines.append("```bash")
    lines.append("PYTHONPATH=. python scripts/audit_frontend_protocol.py            # report-only")
    lines.append("PYTHONPATH=. python scripts/audit_frontend_protocol.py --json     # JSON to stdout")
    lines.append("PYTHONPATH=. python scripts/audit_frontend_protocol.py --strict   # new review/improve zero-gap gate")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# report IO / CLI
# ---------------------------------------------------------------------------

def evidence_dir(root: str | Path | None = None) -> Path:
    return (Path(root) if root else ROOT) / EVIDENCE_DIR_REL


def write_reports(report: dict[str, Any], out_dir: str | Path | None = None) -> dict[str, str]:
    target = Path(out_dir) if out_dir else evidence_dir()
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / REPORT_JSON_NAME
    md_path = target / REPORT_MD_NAME
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def run_audit(
    root: str | Path | None = None,
    *,
    strict: bool = False,
    write: bool = True,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    report = audit_frontend(root)
    if strict:
        report["strict"]["enabled"] = True
        apply_strict(report)
    if write:
        report["_written"] = write_reports(report, out_dir)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P5 frontend protocol health audit")
    parser.add_argument("--json", action="store_true", help="print JSON report to stdout")
    parser.add_argument("--strict", action="store_true",
                        help="zero-gap gate for new review/improve frontend calls (exit 2 while pending P3)")
    parser.add_argument("--out-dir", default="", help="output directory for JSON/MD reports")
    parser.add_argument("--no-write", action="store_true", help="do not write report files")
    args = parser.parse_args(argv)

    try:
        report = run_audit(
            strict=args.strict,
            write=not args.no_write,
            out_dir=args.out_dir or None,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"audit_frontend_protocol failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        s = report["summary"]
        o = s["counts"]
        print("== frontend protocol audit ==")
        print(f"sources: ts/tsx={s['files_scanned']['ts_tsx']} html={len(s['files_scanned']['static_html'])}")
        print(f"calls={o['url_calls']} links={o['links']} unresolved={o['unresolved']} "
              f"in_url_map={s['coverage']['calls_in_url_map']} documented={s['coverage']['calls_documented']} "
              f"polling={o['polling']} sse={o['sse_streams']}")
        print(f"gap kinds: " + (", ".join(f"{k}={v}" for k, v in sorted(s["gap_kind_counts"].items())) or "none"))
        ns = s["new_surface"]
        print(f"new review/improve surface: {ns['status']} ({len(ns['entries'])} entries) zero_gap={ns['zero_gap']}")
        for row in ns["gaps"]:
            print(f"  - {row['file']}:{row['line']} {row['method']} {row['path_template']}: {', '.join(row['gaps'])}")
        legacy = s.get("legacy_gaps") or {}
        if legacy:
            print(f"legacy gaps (non-blocking): {legacy.get('entries_with_gaps', 0)} old calls/links; by kind: {legacy.get('by_kind', {})}")
        print(f"direct_file_reads: {o['direct_file_reads']}  dynamic_refs: {o['dynamic_refs']}  "
              f"tsc: {s['tsc']['command']} (not run)")
        if args.strict:
            st = report["strict"]
            print(f"strict: {st['status']} (exit {st['exit_code']}): {st['reason']}")
        written = report.get("_written")
        if written:
            print("reports:", written["json"], written["markdown"])

    if args.strict:
        return int(report["strict"]["exit_code"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
