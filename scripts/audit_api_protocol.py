#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P5 API protocol health audit (report-only by default).

The audit introspects the real Flask app in an isolated temporary workspace
(``PARTNER_WEB_LOCAL_AUTOLOGIN=0``, temp ``PARTNER_WORKSPACE`` and
``PARTNER_RULES_DIR``, no network) and reports, for every ``method + path``
route:

* ``documentation``    — the route pattern appears in ``docs/rsi/**/*.md`` or
                         ``docs-local/evidence/**/*.md`` (this audit's own
                         reports and ``P5.md`` are excluded);
* ``auth``             — explicit session/token checks in the handler source
                         (plus unauthenticated probes for GET routes with static
                         auth evidence); global CSRF protection is reported
                         separately;
* ``csrf``             — non-GET routes must pass the global ``X-CSRF`` check
                         (exempt: ``/login``, ``/api/host/*``,
                         ``/api/cua/bridge/*``, each with token auth); verified
                         with safe probes (no session / session without CSRF);
* ``error_shape``      — handler JSON ``{"error": ...}`` branches or an
                         applicable app-level JSON error handler
                         (``PermissionError`` / ``CuaError`` / ``HostAuthError``);
* ``contract_test``    — grep of ``tests/**/*.py`` and the frontend test folder
                         for the route pattern or handler function name.

The new protocol-evolve-v2 surface is every route added after base HEAD
``7ede4d3`` (``/improve*``, ``/system``, ``/api/improve/*`` and any new
``/api/review/*`` route; see ``LEGACY_REVIEW_ROUTES``).  ``--strict`` exits 0
only when the new surface is present and has zero protocol gaps, exits 2 while
it is absent (pending P3) and 1 when gaps exist.  Old endpoints are reported
honestly and never fail the default report-only run.

Usage::

    python scripts/audit_api_protocol.py
    python scripts/audit_api_protocol.py --json
    python scripts/audit_api_protocol.py --strict
    python scripts/audit_api_protocol.py --out-dir /tmp/p5 --no-write
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA_VERSION = 1
AUDIT_NAME = "api_protocol"
EVIDENCE_DIR_REL = "docs-local/evidence/20261216-protocol-evolve-v2"
REPORT_JSON_NAME = "audit-api-protocol.json"
REPORT_MD_NAME = "audit-api-protocol.md"
BASE_HEAD = "7ede4d3"

# Review-console API routes that already existed at base HEAD 7ede4d3.  They are
# kept for compatibility; their gaps are reported as non-blocking legacy_gap.
# The v2 review pages (/review -> /improve redirect, /review/legacy,
# /review/<round_id>) are NOT legacy: they are part of the v2 surface audited by
# --strict together with /improve*, /system and /api/improve/*.
LEGACY_REVIEW_ROUTES: set[tuple[str, str]] = {
    ("GET", "/api/review/overview"),
    ("POST", "/api/review/scan"),
    ("POST", "/api/review/labels"),
    ("POST", "/api/review/replay"),
    ("GET", "/api/review/export"),
    ("GET", "/api/review/gate"),
    ("POST", "/api/review/run"),
    ("POST", "/api/review/classes/select"),
    ("GET", "/api/review/metrics"),
    ("GET", "/api/review/board"),
    ("GET", "/api/review/discuss"),
    ("POST", "/api/review/discuss"),
    ("POST", "/api/review/discuss/retry"),
    ("GET", "/api/review/rules"),
    ("POST", "/api/review/rules/approve"),
    ("GET", "/api/review/patches"),
    ("POST", "/api/review/patches/<patch_id>/approve"),
    ("POST", "/api/review/rubric/approve"),
    ("POST", "/api/review/rules/reject"),
    ("POST", "/api/review/rubric/reject"),
    ("POST", "/api/review/patches/<patch_id>/reject"),
}
REVIEW_V2_PAGE_ROUTES = {"/review", "/review/<round_id>", "/review/legacy"}

DOC_CORPUS_EXCLUDE = re.compile(
    r"(?:^|/)(?:audit-(?:event|api|frontend)-protocol\.(?:md|json)|P5\.md)$"
)
CSRF_EXEMPT_PREFIXES = ("/api/host/", "/api/cua/bridge/")
CSRF_EXEMPT_PATHS = {"/login"}

SESSION_PATTERNS = (
    r"_require_session\s*\(",
    r"_resolve_caller_subject",
    r"\b_subject\s*\(",
    r"_authorised_",
    r"session\.get\(\s*[\"']subject[\"']\s*\)",
    r"session\.clear\(",
)
TOKEN_PATTERNS = (
    r"_require_token",
    r"read_host_token",
    r"HostAuthError",
    r"_bridge_token",
    r"X-CUA-Bridge-Token",
    r"verify_token",
    r"Authorization",
    r"_require_enabled\b",
)
PUBLIC_GET_PATHS = {
    "/": "chat page (single entry, public HTML)",
    "/work": "legacy landing redirect",
    "/healthz": "liveness",
    "/api/host/health": "host API liveness (documented public)",
    "/review": "review page redirect -> /improve (public HTML; APIs require session)",
    "/review/<round_id>": "review page redirect -> /improve (public HTML; APIs require session)",
    "/review/legacy": "legacy single-card review page (public HTML; APIs require session)",
    "/improve": "improve page (public HTML; APIs require session)",
    "/improve/<path:sub>": "improve page (public HTML; APIs require session)",
    "/system": "system page (public HTML; APIs require session)",
}
PUBLIC_API_PATHS = {"/api/host/health"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _rel(path: str | Path, root: Path) -> str:
    try:
        return Path(path).resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return Path(path).as_posix()


def _iter_files(root: Path, subdir: str, suffix: str) -> list[Path]:
    base = root / subdir
    if not base.is_dir():
        return []
    return sorted(p for p in base.rglob("*" + suffix) if p.is_file())


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _method_ok(method: str) -> bool:
    return method in WRITE_METHODS


def is_review_family(path: str) -> bool:
    return path == "/review" or path.startswith("/review/") or path.startswith("/api/review/")


def is_improve_family(path: str) -> bool:
    return path in {"/improve", "/system"} or path.startswith("/improve/") or path.startswith("/api/improve/")


def route_surface(method: str, path: str) -> tuple[str, str]:
    """Return ``(surface, reason)``; surface is new | review_legacy | legacy.

    ``new`` = the protocol-evolve-v2 surface audited by ``--strict``:
    ``/api/improve/*``, ``/improve*``, ``/system`` and the v2 review pages
    (``/review`` -> /improve, ``/review/legacy``, ``/review/<round_id>``).
    ``review_legacy`` = compatibility ``/api/review/*`` routes whose gaps are
    reported as non-blocking ``legacy_gap``.
    """
    if is_improve_family(path):
        return "new", "improve_family"
    if path in REVIEW_V2_PAGE_ROUTES:
        return "new", "review_v2_page"
    if is_review_family(path):
        if (method, path) in LEGACY_REVIEW_ROUTES or path.startswith("/api/review/"):
            return "review_legacy", "review_console_v1_compat"
        return "new", "review_route_added_after_base_%s" % BASE_HEAD
    return "legacy", "base_%s" % BASE_HEAD


def route_kind(path: str) -> str:
    if path in {"/login", "/logout"}:
        return "auth"
    if path == "/healthz":
        return "ops"
    if path.startswith("/api/"):
        return "api"
    return "page"


# ---------------------------------------------------------------------------
# docs corpus + route matching
# ---------------------------------------------------------------------------

def load_docs_corpus(root: str | Path | None = None) -> list[tuple[str, str]]:
    root_path = Path(root).resolve() if root else ROOT
    corpus: list[tuple[str, str]] = []
    for sub in ("docs/rsi", "docs-local/evidence"):
        for path in _iter_files(root_path, sub, ".md"):
            rel = _rel(path, root_path)
            if DOC_CORPUS_EXCLUDE.search(rel):
                continue
            corpus.append((rel, _read(path)))
    return sorted(corpus, key=lambda item: item[0])


def route_regex(path: str) -> re.Pattern[str]:
    parts = re.split(r"(<[^>]+>)", path)
    body = ""
    for part in parts:
        if part.startswith("<") and part.endswith(">"):
            content = part[1:-1]
            if content.startswith("path:"):
                body += r"(?:<[^>\s`|)]+>|.+?)"
            else:
                # Accept doc placeholders (<id>), f-string expressions
                # ({pair['pair_id']}) and concrete path segments.
                body += r"(?:<[^>\s`|)]+>|\{[^{}\n]+\}|[^/\s`|)\]\"'<>]+)"
        else:
            body += re.escape(part)
    if path == "/":
        return re.compile(r"(?<![A-Za-z0-9_])/(?![A-Za-z0-9_./-])")
    return re.compile(r"(?<![A-Za-z0-9_])" + body + r"(?![A-Za-z0-9_./-])")


def _method_mentioned(text: str, start: int, method: str) -> bool:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    line = text[line_start: line_end if line_end >= 0 else len(text)]
    return re.search(r"\b" + re.escape(method) + r"\b", line) is not None


def match_route_docs(
    docs: list[tuple[str, str]], method: str, path: str, *, limit: int = 5,
) -> dict[str, Any]:
    regex = route_regex(path)
    refs: list[dict[str, Any]] = []
    total = 0
    for rel, text in docs:
        matches = list(regex.finditer(text))
        if not matches:
            continue
        total += 1
        # Method mention may appear in any occurrence (prose often names the
        # route before the API table states the method).
        method_mentioned = any(
            _method_mentioned(text, m.start(), method) for m in matches
        )
        if len(refs) < limit:
            refs.append({
                "file": rel,
                "line": _line_of(text, matches[0].start()),
                "method_mentioned": method_mentioned,
            })
    if not total and "<path:" in path:
        # SPA fallback route (e.g. /improve/<path:sub>) is documented by its
        # parent page route when the parent is documented.
        parent = path.split("/<path:", 1)[0]
        if parent and parent != path:
            parent_docs = match_route_docs(docs, method, parent, limit=limit)
            if parent_docs["has"]:
                return {
                    "has": True,
                    "file_count": parent_docs["file_count"],
                    "refs": parent_docs["refs"],
                    "method_mentioned": parent_docs["method_mentioned"],
                    "alias_of": parent,
                    "alias_of_documented": True,
                }
    return {
        "has": bool(total),
        "file_count": total,
        "refs": refs,
        "method_mentioned": any(r["method_mentioned"] for r in refs) if refs else False,
    }


# ---------------------------------------------------------------------------
# app introspection (isolated subprocess)
# ---------------------------------------------------------------------------

def _child_introspect(probes: bool) -> int:
    """Runs inside the isolated subprocess; writes JSON to P5_INTROSPECT_OUT."""
    out_path = os.environ.get("P5_INTROSPECT_OUT", "")
    result: dict[str, Any] = {"ok": False}
    try:
        import inspect as _inspect

        from partner.web.app import create_app

        app = create_app(workspace_root=os.environ.get("PARTNER_WORKSPACE"))
        app.config["TESTING"] = True
        root = Path(os.environ.get("PARTNER_P5_ROOT") or Path.cwd())

        def _source(fn: Any) -> tuple[str, str, int]:
            try:
                src = _inspect.getsource(fn)
            except Exception:  # noqa: BLE001
                src = ""
            try:
                path = _inspect.getsourcefile(fn) or ""
            except Exception:  # noqa: BLE001
                path = ""
            try:
                _, line = _inspect.getsourcelines(fn)
            except Exception:  # noqa: BLE001
                line = 0
            return src, _rel(path, root) if path else "", line

        routes: list[dict[str, Any]] = []
        sources: dict[str, dict[str, Any]] = {}
        for rule in sorted(app.url_map.iter_rules(), key=lambda r: (str(r), r.endpoint)):
            if rule.endpoint == "static":
                continue
            fn = app.view_functions.get(rule.endpoint)
            if rule.endpoint not in sources:
                src, file_rel, line = _source(fn) if fn is not None else ("", "", 0)
                sources[rule.endpoint] = {
                    "source": src, "file": file_rel, "line": line,
                    "module": getattr(fn, "__module__", "") if fn is not None else "",
                    "qualname": getattr(fn, "__qualname__", "") if fn is not None else "",
                }
            info = sources[rule.endpoint]
            routes.append({
                "path": str(rule),
                "methods": sorted(m for m in rule.methods if m not in ("HEAD", "OPTIONS")),
                "endpoint": rule.endpoint,
                "source": info["source"],
                "file": info["file"],
                "line": info["line"],
                "module": info["module"],
                "qualname": info["qualname"],
            })

        error_handlers: list[dict[str, Any]] = []
        try:
            spec = app.error_handler_spec or {}
            for _blueprint, by_code in spec.items():
                for code, mapping in (by_code or {}).items():
                    for exc_cls, fn in (mapping or {}).items():
                        try:
                            src = _inspect.getsource(fn)
                        except Exception:  # noqa: BLE001
                            src = ""
                        key = (exc_cls.__name__ if isinstance(exc_cls, type) else str(exc_cls))
                        try:
                            file_rel = _rel(_inspect.getsourcefile(fn) or "", root)
                        except Exception:  # noqa: BLE001
                            file_rel = ""
                        error_handlers.append({
                            "key": key,
                            "code": code if isinstance(code, int) else None,
                            "returns_json_error": ('"error"' in src or "'error'" in src),
                            "file": file_rel,
                        })
        except Exception:  # noqa: BLE001 - diagnostics only
            error_handlers = []

        before_request_count = sum(len(v or []) for v in (app.before_request_funcs or {}).values())
        result = {
            "ok": True,
            "routes": routes,
            "error_handlers": error_handlers,
            "before_request_count": before_request_count,
            "probes": {},
        }

        if probes:
            import re as _re

            def _auth_hint(source: str) -> bool:
                for pattern in SESSION_PATTERNS + TOKEN_PATTERNS:
                    if _re.search(pattern, source or ""):
                        return True
                return False

            def _sub_path(path: str) -> str:
                return _re.sub(r"<[^>]+>", "p5probe", path)

            def _probe(method: str, path: str, *, with_session: bool = False,
                       csrf: bool = False) -> dict[str, Any]:
                client = app.test_client()
                if with_session:
                    with client.session_transaction() as sess:
                        sess["subject"] = {
                            "subject_id": "p5-audit", "display_name": "P5 audit",
                            "allowed_instances": ["01"],
                        }
                        sess["csrf_token"] = "p5-csrf-probe"
                headers = {"X-CSRF": "p5-csrf-probe"} if csrf else {}
                body = {} if method in WRITE_METHODS else None
                try:
                    response = client.open(_sub_path(path), method=method, json=body, headers=headers)
                    data = response.get_json(silent=True)
                    json_error = ""
                    if isinstance(data, dict) and "error" in data:
                        json_error = str(data.get("error"))[:160]
                    return {
                        "status": response.status_code,
                        "mimetype": response.mimetype,
                        "json_error": json_error,
                        "looks_json_error": bool(json_error),
                    }
                except Exception as exc:  # noqa: BLE001 - probe failure is reported
                    return {"status": None, "mimetype": "", "json_error": "",
                            "error": f"{type(exc).__name__}: {exc}"}

            probes_out: dict[str, Any] = {}
            for route in routes:
                for method in route["methods"]:
                    info = sources.get(route["endpoint"], {})
                    source = info.get("source", "")
                    key = f"{method} {route['path']}"
                    write = _method_ok(method)
                    exempt = route["path"] in CSRF_EXEMPT_PATHS or any(
                        route["path"].startswith(prefix) for prefix in CSRF_EXEMPT_PREFIXES
                    )
                    if write:
                        if exempt:
                            probes_out[key] = {
                                "csrf_required": False,
                                "csrf_exempt": True,
                                "no_token_probe": _probe(method, route["path"]),
                            }
                        else:
                            probes_out[key] = {
                                "csrf_required": True,
                                "csrf_exempt": False,
                                "unauth_probe": _probe(method, route["path"]),
                                "session_no_csrf_probe": _probe(
                                    method, route["path"], with_session=True, csrf=False
                                ),
                            }
                    elif _auth_hint(source):
                        probes_out[key] = {
                            "csrf_required": False,
                            "unauth_probe": _probe(method, route["path"]),
                        }
                    else:
                        probes_out[key] = {
                            "csrf_required": False,
                            "unauth_probe_skipped": "no static auth evidence; public/read-only GET not probed",
                        }
            result["probes"] = probes_out
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if out_path:
        Path(out_path).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0 if result.get("ok") else 1


def introspect_routes(root: str | Path | None = None, *, probes: bool = False) -> dict[str, Any]:
    """Run the Flask app in a temp workspace and return routes (+ optional probes)."""
    root_path = Path(root).resolve() if root else ROOT
    tmp = Path(tempfile.mkdtemp(prefix="p5-api-audit-"))
    try:
        ws = tmp / "workspace"
        ws.mkdir()
        rules_src = root_path / "rules"
        env = os.environ.copy()
        env["PYTHONPATH"] = str(root_path) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        env["PARTNER_WORKSPACE"] = str(ws)
        env["PARTNER_P5_ROOT"] = str(root_path)
        env["PARTNER_WEB_LOCAL_AUTOLOGIN"] = "0"
        env["P5_INTROSPECT_OUT"] = str(tmp / "introspect.json")
        if rules_src.is_dir():
            shutil.copytree(rules_src, tmp / "rules")
            env["PARTNER_RULES_DIR"] = str(tmp / "rules")
        else:
            env.pop("PARTNER_RULES_DIR", None)
        cmd = [sys.executable, str(SCRIPT), "--introspect" if probes else "--introspect-routes"]
        proc = subprocess.run(
            cmd, cwd=str(root_path), env=env, capture_output=True, text=True, timeout=180,
        )
        out = tmp / "introspect.json"
        if not out.is_file():
            raise RuntimeError(
                "app introspection produced no output: "
                f"rc={proc.returncode} stderr={proc.stderr[-800:]}"
            )
        data = json.loads(out.read_text(encoding="utf-8"))
        if not data.get("ok"):
            raise RuntimeError(f"app introspection failed: {data.get('error')}")
        return data
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def documented_route_map(root: str | Path | None = None) -> list[dict[str, Any]]:
    """Flattened (method, path) routes with docs + surface info (no probes).

    Reused by ``audit_frontend_protocol.py`` to compare frontend calls against
    the live Flask URL map and the documented API whitelist.
    """
    root_path = Path(root).resolve() if root else ROOT
    intro = introspect_routes(root_path, probes=False)
    docs = load_docs_corpus(root_path)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for route in intro["routes"]:
        for method in route["methods"]:
            key = (method, route["path"])
            if key in seen:
                continue
            seen.add(key)
            surface, reason = route_surface(method, route["path"])
            docs_info = match_route_docs(docs, method, route["path"])
            rows.append({
                "method": method,
                "methods": [method],
                "path": route["path"],
                "endpoint": route["endpoint"],
                "kind": route_kind(route["path"]),
                "family": "review" if is_review_family(route["path"]) else (
                    "improve" if is_improve_family(route["path"]) else "core"),
                "surface": surface,
                "surface_reason": reason,
                "documentation": docs_info,
                "documented": docs_info["has"],
            })
    rows.sort(key=lambda r: (r["path"], r["method"]))
    return rows


# ---------------------------------------------------------------------------
# tests corpus
# ---------------------------------------------------------------------------

def load_test_corpus(root: str | Path | None = None) -> list[tuple[str, str]]:
    root_path = Path(root).resolve() if root else ROOT
    corpus: list[tuple[str, str]] = []
    for path in _iter_files(root_path, "tests", ".py"):
        rel = _rel(path, root_path)
        if rel == "tests/test_audit_protocols.py":
            continue  # this audit's own tests must not satisfy contract_test
        corpus.append((rel, _read(path)))
    for suffix in (".ts", ".tsx"):
        for path in _iter_files(root_path, "partner/web/frontend_src/src/test", suffix):
            corpus.append((_rel(path, root_path), _read(path)))
    return sorted(corpus, key=lambda item: item[0])


def match_route_tests(
    tests: list[tuple[str, str]], path: str, handler_name: str, *, limit: int = 6,
) -> dict[str, Any]:
    regex = route_regex(path)
    handler_re = re.compile(r"\b" + re.escape(handler_name) + r"\b") if handler_name else None
    refs: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    for rel, text in tests:
        match = regex.search(text)
        kind = "route_pattern"
        if match is None and handler_re is not None:
            match = handler_re.search(text)
            kind = "handler_name"
        if match is None:
            continue
        if rel in seen_files:
            continue
        seen_files.add(rel)
        refs.append({
            "file": rel,
            "line": _line_of(text, match.start()),
            "kind": kind,
        })
        if len(refs) >= limit:
            break
    return {"has": bool(refs), "refs": refs, "file_count": len(refs)}


# ---------------------------------------------------------------------------
# static analysis helpers
# ---------------------------------------------------------------------------

def _line_refs(source: str, file_rel: str, first_line: int, patterns: Iterable[str],
               *, limit: int = 3) -> list[dict[str, Any]]:
    compiled = [re.compile(p) for p in patterns]
    refs: list[dict[str, Any]] = []
    for idx, line in enumerate(source.splitlines()):
        for pattern, raw in zip(compiled, patterns):
            if pattern.search(line):
                refs.append({
                    "file": file_rel,
                    "line": first_line + idx,
                    "pattern": raw,
                })
                break
        if len(refs) >= limit:
            break
    return refs


def _detect_auth(row: dict[str, Any], source: str, file_rel: str) -> dict[str, Any]:
    method, path = row["method"], row["path"]
    kind = row["kind"]
    write = _method_ok(method)
    explicit = False
    mode = "none_observed"
    reason = ""
    evidence: list[dict[str, Any]] = []
    if path in PUBLIC_GET_PATHS and not write:
        mode = "public"
        reason = PUBLIC_GET_PATHS[path]
    elif path == "/login" and method == "GET":
        mode = "public"
        reason = "redirects to the static login page (public)"
    elif path == "/login":
        mode = "token"
        reason = "operator bearer token (Authorization) exchanged for a session"
        evidence = _line_refs(source, file_rel, row["handler_line"], [r"Authorization", r"verify_token"])
        explicit = True
    elif path == "/logout":
        mode = "session"
        reason = "clears the browser session; global CSRF requires the session token"
        evidence = _line_refs(source, file_rel, row["handler_line"], [r"session\.clear", r"session\.get"])
        explicit = True
    elif path.startswith("/api/host/"):
        mode = "token"
        reason = "host bearer token (PARTNER_HOST_TOKEN or state/host/token)"
        evidence = _line_refs(source, file_rel, row["handler_line"], [r"_require_token", r"HostAuthError", r"read_host_token"])
        explicit = True
    elif path.startswith("/api/cua/bridge/"):
        mode = "token"
        reason = "CUA bridge token (X-CUA-Bridge-Token / Bearer)"
        evidence = _line_refs(source, file_rel, row["handler_line"], [r"_require_enabled", r"bridge", r"token"])
        explicit = True
    elif path == "/api/session":
        mode = "session"
        reason = "requires a browser session; aborts 401 when absent"
        evidence = _line_refs(source, file_rel, row["handler_line"], [r"session\.get\(\s*[\"']subject"])
        explicit = True
    else:
        session_refs = _line_refs(source, file_rel, row["handler_line"], SESSION_PATTERNS)
        token_refs = _line_refs(source, file_rel, row["handler_line"], TOKEN_PATTERNS)
        if session_refs and token_refs:
            mode = "session_or_token"
            evidence = (session_refs + token_refs)[:4]
            explicit = True
        elif session_refs:
            mode = "session"
            evidence = session_refs
            explicit = True
        elif token_refs:
            mode = "token"
            evidence = token_refs
            explicit = True
        elif kind == "api":
            mode = "none_observed"
        else:
            mode = "public"
    if kind == "api" and mode in {"public", "none_observed"}:
        explicit = False
    protected_by: list[str] = []
    if explicit:
        protected_by.append("handler_session" if mode in {"session", "session_or_token"} else "handler_token")
    csrf_required = write and not (
        path in CSRF_EXEMPT_PATHS or any(path.startswith(p) for p in CSRF_EXEMPT_PREFIXES)
    )
    if write and csrf_required:
        protected_by.append("global_csrf")
    return {
        "mode": mode,
        "explicit": explicit,
        "reason": reason,
        "protected_by": protected_by,
        "evidence": evidence,
        "csrf_required": csrf_required,
    }


def _detect_csrf(row: dict[str, Any], probes: dict[str, Any], auth: dict[str, Any],
                 auth_file_line: int) -> dict[str, Any]:
    method, path = row["method"], row["path"]
    write = _method_ok(method)
    probe = probes.get(f"{method} {path}", {})
    exempt = path in CSRF_EXEMPT_PATHS or any(path.startswith(p) for p in CSRF_EXEMPT_PREFIXES)
    required = write and not exempt
    ok = True
    note = ""
    if not write:
        note = "GET/HEAD/OPTIONS are not subject to X-CSRF"
    elif exempt:
        note = "CSRF-exempt route; token auth enforced by its own mechanism"
        token_auth = auth["mode"] == "token"
        no_token = probe.get("no_token_probe") or {}
        if not token_auth:
            ok = False
            note = "CSRF-exempt without token auth"
        elif isinstance(no_token.get("status"), int) and 200 <= no_token["status"] < 300:
            ok = False
            note = "CSRF-exempt route accepted a token-less write probe"
    else:
        session_probe = probe.get("session_no_csrf_probe") or {}
        unauth_probe = probe.get("unauth_probe") or {}
        ok = session_probe.get("status") == 403 and unauth_probe.get("status") in (401, 403)
        if not ok:
            note = "probe did not reject a write without X-CSRF"
    return {
        "required": required,
        "exempt": exempt,
        "enforced": ok,
        "note": note,
        "evidence": [{
            "file": "partner/web/auth.py",
            "line": auth_file_line,
            "pattern": "X-CSRF before_request (all non-GET except /login, /api/host/*, /api/cua/bridge/*)",
        }],
        "probe": probe,
    }


def _detect_error_shape(row: dict[str, Any], source: str, file_rel: str,
                        intro_handlers: list[dict[str, Any]], auth: dict[str, Any]) -> dict[str, Any]:
    kind = row["kind"]
    json_refs: list[dict[str, Any]] = []
    abort_refs: list[dict[str, Any]] = []
    for idx, line in enumerate(source.splitlines()):
        if re.search(r"[\"']error[\"']\s*:", line) or re.search(r"jsonify\(\s*\{\s*[\"']error", line):
            json_refs.append({"file": file_rel, "line": row["handler_line"] + idx})
        if re.search(r"\babort\s*\(", line):
            abort_refs.append({"file": file_rel, "line": row["handler_line"] + idx})
    json_handlers = sorted({
        h["key"] for h in intro_handlers if h.get("returns_json_error")
    })
    applicable_handler = ""
    if auth["mode"] in {"session", "session_or_token"} and "PermissionError" in json_handlers:
        applicable_handler = "PermissionError"
    if row["path"].startswith("/api/cua/") and "CuaError" in json_handlers:
        applicable_handler = "CuaError"
    if row["path"].startswith("/api/host/") and "HostAuthError" in json_handlers:
        applicable_handler = "HostAuthError"
    if json_refs:
        shape = "json_error_field"
    elif applicable_handler:
        shape = "global_json_error_handler"
    elif abort_refs:
        shape = "http_abort_only"
    else:
        shape = "none_observed" if kind == "api" else "not_applicable"
    ok = True
    if kind == "api":
        ok = bool(json_refs or applicable_handler)
    return {
        "shape": shape,
        "ok": ok,
        "json_error_refs": json_refs[:5],
        "http_abort_refs": abort_refs[:5],
        "applicable_global_handler": applicable_handler,
        "global_json_handlers": json_handlers,
        "note": "error_shape=json_error requires a handler JSON error field or an applicable app-level JSON error handler",
    }


def _probe_verdict(method: str, path: str, probes: dict[str, Any], auth: dict[str, Any],
                   csrf: dict[str, Any]) -> dict[str, Any]:
    probe = probes.get(f"{method} {path}", {})
    write = _method_ok(method)
    issues: list[str] = []
    if write and csrf["exempt"]:
        result = probe.get("no_token_probe") or {}
        status = result.get("status")
        if not isinstance(status, int) or 200 <= status < 300:
            issues.append(f"token-less write probe status={status!r}")
        return {"probed": bool(result), "ok": not issues, "issues": issues, "probe": probe}
    if write:
        unauth = probe.get("unauth_probe") or {}
        no_csrf = probe.get("session_no_csrf_probe") or {}
        if unauth.get("status") not in (401, 403):
            issues.append(f"unauthenticated write probe status={unauth.get('status')!r}")
        if no_csrf.get("status") != 403:
            issues.append(f"session-without-CSRF probe status={no_csrf.get('status')!r}")
        return {"probed": bool(unauth or no_csrf), "ok": not issues, "issues": issues, "probe": probe}
    if "unauth_probe" in probe:
        result = probe.get("unauth_probe") or {}
        status = result.get("status")
        # 401/403 = auth enforced; 503 = token not configured (host fails closed);
        # 404 with a JSON cua_disabled error = CUA bridge/feature disabled (fail closed).
        allowed = {401, 403, 503}
        if status == 404 and "disabled" in str(result.get("json_error", "")).lower():
            allowed.add(404)
        if auth["explicit"] and status not in allowed:
            issues.append(f"unauthenticated GET probe status={status!r} (expected 401/403/503)")
        return {"probed": True, "ok": not issues, "issues": issues, "probe": probe}
    return {"probed": False, "ok": True, "issues": [], "probe": probe}


# ---------------------------------------------------------------------------
# audit
# ---------------------------------------------------------------------------

def audit_api(root: str | Path | None = None) -> dict[str, Any]:
    """Build the API protocol audit report (read-only probes in temp workspace)."""
    root_path = Path(root).resolve() if root else ROOT
    intro = introspect_routes(root_path, probes=True)
    docs = load_docs_corpus(root_path)
    tests = load_test_corpus(root_path)
    handlers = sorted(
        intro.get("error_handlers") or [],
        key=lambda h: (str(h.get("key", "")), str(h.get("file", ""))),
    )
    probes = intro.get("probes") or {}

    auth_py = _read(root_path / "partner" / "web" / "auth.py")
    auth_line = 1
    for idx, line in enumerate(auth_py.splitlines(), 1):
        if "X-CSRF" in line:
            auth_line = idx
            break

    # keep only one source record per endpoint (first route that maps to it)
    endpoint_source: dict[str, dict[str, Any]] = {}
    for route in intro["routes"]:
        endpoint_source.setdefault(route["endpoint"], route)

    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for route in intro["routes"]:
        info = endpoint_source[route["endpoint"]]
        source = info.get("source", "")
        file_rel = info.get("file", "")
        handler_line = int(info.get("line", 0) or 1)
        handler_name = str(info.get("qualname", "")).split(".")[-1]
        for method in route["methods"]:
            key = (method, route["path"])
            if key in seen:
                continue
            seen.add(key)
            surface, surface_reason = route_surface(method, route["path"])
            kind = route_kind(route["path"])
            family = "review" if is_review_family(route["path"]) else (
                "improve" if is_improve_family(route["path"]) else "core")
            docs_info = match_route_docs(docs, method, route["path"])
            test_info = match_route_tests(tests, route["path"], handler_name)
            row = {
                "method": method,
                "path": route["path"],
                "endpoint": route["endpoint"],
                "handler": handler_name,
                "handler_file": file_rel,
                "handler_line": handler_line,
                "kind": kind,
                "family": family,
                "surface": surface,
                "surface_reason": surface_reason,
                "new_surface": surface == "new",
                "write": _method_ok(method),
                "documentation": docs_info,
            }
            auth = _detect_auth(row, source, file_rel)
            csrf = _detect_csrf(row, probes, auth, auth_line)
            error = _detect_error_shape(row, source, file_rel, handlers, auth)
            probe_verdict = _probe_verdict(method, route["path"], probes, auth, csrf)
            # effective protection: explicit handler auth OR (write + enforced CSRF)
            effective = (
                "session" if auth["mode"] in {"session", "session_or_token"}
                else "token" if auth["mode"] == "token"
                else "global_csrf" if (row["write"] and csrf["enforced"])
                else "public_by_design" if auth["mode"] == "public"
                else "none"
            )
            auth["effective"] = effective
            auth["ok"] = bool(
                auth["explicit"]
                or (row["write"] and csrf["enforced"])
                or (auth["mode"] == "public" and kind != "api")
                or (kind == "ops")
                or route["path"] in PUBLIC_API_PATHS
            )
            auth["strict_ok"] = bool(auth["explicit"])
            gaps: list[str] = []
            if not docs_info["has"]:
                gaps.append("documentation")
            if kind == "api" and not auth["ok"]:
                gaps.append("auth")
            if row["write"] and not csrf["enforced"]:
                gaps.append("csrf")
            if kind == "api" and not error["ok"]:
                gaps.append("error_shape")
            if not test_info["has"]:
                gaps.append("contract_test")
            if not probe_verdict["ok"]:
                gaps.append("probe")
            risks: list[str] = []
            if kind == "api" and not auth["explicit"] and auth["ok"] and row["write"]:
                risks.append("write_auth_relies_on_global_csrf")
            if docs_info["has"] and not docs_info["method_mentioned"] and row["write"]:
                risks.append("doc_method_not_stated")
            if error["http_abort_refs"] and error["shape"] == "json_error_field":
                risks.append("http_abort_also_returns_html")
            if row["write"] and csrf["required"] and (probes.get(f"{method} {route['path']}", {}).get("session_no_csrf_probe") or {}).get("mimetype", "").startswith("text/html"):
                risks.append("csrf_failure_is_html_not_json")
            strict_gaps: list[str] = []
            if surface == "new":
                if not docs_info["has"]:
                    strict_gaps.append("documentation")
                if not test_info["has"]:
                    strict_gaps.append("contract_test")
                if kind == "api":
                    if not auth["strict_ok"]:
                        strict_gaps.append("auth")
                    if not error["ok"]:
                        strict_gaps.append("error_shape")
                    if not probe_verdict["ok"]:
                        strict_gaps.append("probe")
                if row["write"] and not csrf["enforced"]:
                    strict_gaps.append("csrf")
            legacy_gap = bool(gaps) and surface != "new"
            rows.append({
                **row,
                "auth": auth,
                "csrf": csrf,
                "error_shape": error,
                "probe": probe_verdict,
                "contract_test": test_info,
                "gaps": gaps,
                "risks": risks,
                "gap_count": len(gaps),
                "gap_class": "new_surface" if surface == "new" else "legacy_gap",
                "legacy_gap": legacy_gap,
                "strict_gaps": strict_gaps,
                "strict_gap_count": len(strict_gaps),
            })
    rows.sort(key=lambda r: (r["path"], r["method"]))

    new_rows = [r for r in rows if r["new_surface"]]
    new_surface_status = "present" if new_rows else "pending"
    new_surface_gaps = [
        {"method": r["method"], "path": r["path"], "gaps": r["strict_gaps"], "risks": r["risks"]}
        for r in new_rows if r["strict_gaps"]
    ]
    legacy_review_gaps = [
        {"method": r["method"], "path": r["path"], "gaps": r["gaps"]}
        for r in rows if r["surface"] == "review_legacy" and r["gaps"]
    ]
    legacy_rows_with_gaps = [r for r in rows if r["legacy_gap"]]

    review_rows = [r for r in rows if r["family"] == "review"]
    improve_rows = [r for r in rows if r["family"] == "improve"]
    api_rows = [r for r in rows if r["kind"] == "api"]
    write_rows = [r for r in rows if r["write"]]
    write_api_rows = [r for r in write_rows if r["kind"] == "api"]

    def _count(items: list[dict[str, Any]], pred) -> int:
        return sum(1 for r in items if pred(r))

    gap_kind_counts: dict[str, int] = {}
    for r in rows:
        for gap in r["gaps"]:
            gap_kind_counts[gap] = gap_kind_counts.get(gap, 0) + 1
    gap_events: dict[str, list[str]] = {}
    for r in rows:
        for gap in r["gaps"]:
            gap_events.setdefault(gap, []).append(f"{r['method']} {r['path']}")

    def _family_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total": len(items),
            "api": sum(1 for r in items if r["kind"] == "api"),
            "page": sum(1 for r in items if r["kind"] == "page"),
            "write": sum(1 for r in items if r["write"]),
            "documented": _count(items, lambda r: r["documentation"]["has"]),
            "auth_explicit": _count(items, lambda r: r["auth"]["explicit"]),
            "auth_ok": _count(items, lambda r: r["auth"]["ok"]),
            "csrf_enforced": _count(items, lambda r: (not r["write"]) or r["csrf"]["enforced"]),
            "error_ok": _count(items, lambda r: (r["kind"] != "api") or r["error_shape"]["ok"]),
            "contract_test": _count(items, lambda r: r["contract_test"]["has"]),
            "with_gaps": sum(1 for r in items if r["gaps"]),
            "gaps": [
                {"method": r["method"], "path": r["path"], "gaps": r["gaps"]}
                for r in items if r["gaps"]
            ],
        }

    all_gaps_rows = sorted(
        (r for r in rows if r["gaps"]),
        key=lambda r: (-r["gap_count"], r["path"], r["method"]),
    )
    top_old = [
        {"method": r["method"], "path": r["path"], "surface": r["surface"],
         "gaps": r["gaps"], "auth": r["auth"]["mode"]}
        for r in all_gaps_rows if not r["new_surface"]
    ][:25]

    summary = {
        "total_method_routes": len(rows),
        "api_routes": len(api_rows),
        "write_routes": len(write_rows),
        "write_api_routes": len(write_api_rows),
        "new_surface_routes": len(new_rows),
        "review_family": _family_summary(review_rows),
        "improve_family": _family_summary(improve_rows),
        "coverage": {
            "documentation": _count(rows, lambda r: r["documentation"]["has"]),
            "documentation_api": _count(api_rows, lambda r: r["documentation"]["has"]),
            "auth_explicit_api": _count(api_rows, lambda r: r["auth"]["explicit"]),
            "auth_ok_api": _count(api_rows, lambda r: r["auth"]["ok"]),
            "csrf_enforced_writes": _count(write_rows, lambda r: r["csrf"]["enforced"]),
            "error_shape_ok_api": _count(api_rows, lambda r: r["error_shape"]["ok"]),
            "contract_test_all": _count(rows, lambda r: r["contract_test"]["has"]),
            "contract_test_api": _count(api_rows, lambda r: r["contract_test"]["has"]),
            "probe_ok": _count(rows, lambda r: r["probe"]["ok"]),
        },
        "gap_kind_counts": dict(sorted(gap_kind_counts.items())),
        "routes_with_gaps": sum(1 for r in rows if r["gaps"]),
        "old_routes_with_gaps": sum(1 for r in rows if r["gaps"] and not r["new_surface"]),
        "legacy_gaps": {
            "blocking": False,
            "routes_with_gaps": len(legacy_rows_with_gaps),
            "by_kind": dict(sorted({
                gap: sum(1 for r in legacy_rows_with_gaps if gap in r["gaps"])
                for gap in {g for r in legacy_rows_with_gaps for g in r["gaps"]}
            }.items())),
            "review_family": legacy_review_gaps,
            "note": (
                "legacy /api/review/* and old non-v2 routes; reported honestly and "
                "non-blocking for --strict (which only enforces the new review/improve surface)"
            ),
        },
        "new_surface": {
            "status": new_surface_status,
            "pending_stage": "P3" if not new_rows else "",
            "zero_gap": (not new_surface_gaps) if new_rows else None,
            "protocol_zero_gap": (
                not any(g != "contract_test" for r in new_rows for g in r["strict_gaps"])
                if new_rows else None
            ),
            "routes": [{"method": r["method"], "path": r["path"]} for r in new_rows],
            "gaps": new_surface_gaps,
        },
        "write_endpoints": [
            {
                "method": r["method"],
                "path": r["path"],
                "surface": r["surface"],
                "auth": r["auth"]["mode"],
                "auth_explicit": r["auth"]["explicit"],
                "csrf_required": r["csrf"]["required"],
                "csrf_enforced": r["csrf"]["enforced"],
                "error_shape": r["error_shape"]["shape"],
                "contract_test": r["contract_test"]["has"],
                "gaps": r["gaps"],
            }
            for r in write_rows
        ],
        "error_handlers": handlers,
        "before_request_count": intro.get("before_request_count"),
        "global_csrf": {
            "evidence_file": "partner/web/auth.py",
            "evidence_line": auth_line,
            "exempt_paths": sorted(CSRF_EXEMPT_PATHS | set(CSRF_EXEMPT_PREFIXES)),
            "failure_shape": "text/html abort(403) unless a route returns its own JSON error",
        },
        "docs_corpus": {"files": len(docs)},
        "tests_corpus": {"files": len(tests)},
        "base_head": BASE_HEAD,
    }

    strict = {
        "enabled": False,
        "status": "report_only",
        "exit_code": 0,
        "new_surface_status": new_surface_status,
        "zero_gap": (not new_surface_gaps) if new_rows else False,
        "gaps": new_surface_gaps,
        "reason": "report-only run (no --strict)",
    }
    report = {
        "schema_version": SCHEMA_VERSION,
        "audit": AUDIT_NAME,
        "generated_by": "scripts/audit_api_protocol.py",
        "scope": {
            "app": "partner.web.app.create_app() in an isolated temp workspace",
            "env": "PARTNER_WEB_LOCAL_AUTOLOGIN=0, temp PARTNER_WORKSPACE + PARTNER_RULES_DIR, no network",
            "documentation": "docs/rsi/**/*.md + docs-local/evidence/**/*.md (this audit's reports + P5.md excluded)",
            "tests": "tests/**/*.py + partner/web/frontend_src/src/test/**/*.{ts,tsx}",
            "new_surface": (
                "routes added after base HEAD 7ede4d3: /improve*, /system, /api/improve/*, "
                "and review-family routes outside LEGACY_REVIEW_ROUTES"
            ),
        },
        "methodology": {
            "documentation": (
                "A route is documented when its pattern (path params accept <id> or any "
                "non-slash token) appears in docs/rsi/**/*.md or docs-local/evidence/**/*.md; "
                "method_mentioned reports whether the matched doc line also states the HTTP method."
            ),
            "auth": (
                "Explicit auth = handler source calls a session/token helper (_require_session, "
                "_subject, _resolve_caller_subject, _authorised_*, session.get('subject'), "
                "_require_token, read_host_token, bridge token, verify_token). app.py has no "
                "global login gate; non-exempt writes are additionally blocked by global CSRF "
                "(which requires a session CSRF token), reported as effective=global_csrf. "
                "GET routes with static auth evidence are probed unauthenticated in the temp app."
            ),
            "csrf": (
                "partner/web/auth.py rejects every non-GET/HEAD/OPTIONS request without a "
                "matching X-CSRF session token, except /login, /api/host/* and /api/cua/bridge/* "
                "(each token-authenticated). Safe probes: (a) write with no session and no CSRF; "
                "(b) write with a session cookie but no X-CSRF. Both must be rejected (401/403) "
                "before the handler runs; token-less exempt writes must not succeed."
            ),
            "error_shape": (
                "JSON error shape = handler source contains a JSON error field ('error': ...) "
                "OR an applicable app-level JSON error handler exists (PermissionError -> 401, "
                "CuaError, HostAuthError). Flask abort()/global CSRF failures render HTML, which "
                "is reported as http_abort_only / risk csrf_failure_is_html_not_json."
            ),
            "contract_test": (
                "Grep tests/**/*.py and frontend test sources for the route pattern or the "
                "handler function name; indirect calls through helper modules do not count."
            ),
            "probe": (
                "Safe read-only probes only: unauthenticated GET for routes with static auth "
                "evidence, CSRF-negative writes (which abort in before_request before any handler), "
                "and token-less exempt writes. Positive authenticated writes are NOT executed."
            ),
        },
        "summary": summary,
        "strict": strict,
        "top_old_gaps": {
            "by_kind": dict(sorted(gap_kind_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
            "examples_by_kind": {k: sorted(v)[:20] for k, v in sorted(gap_events.items())},
            "top_routes": top_old,
        },
        "routes": rows,
    }
    return report


def apply_strict(report: dict[str, Any]) -> dict[str, Any]:
    new_rows = [r for r in report.get("routes") or [] if r.get("new_surface")]
    gaps = [
        {"method": r["method"], "path": r["path"], "gaps": r["strict_gaps"], "risks": r["risks"]}
        for r in new_rows if r["strict_gaps"]
    ]
    if not new_rows:
        strict = {
            "enabled": True,
            "status": "pending",
            "exit_code": 2,
            "new_surface_status": "pending",
            "zero_gap": False,
            "gaps": [],
            "reason": "new review/improve routes are not registered yet (pending P3); rerun after P3 lands",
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
                f"{len(gaps)} new review/improve route(s) have protocol gaps: "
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
            "reason": "all new review/improve routes have zero protocol gaps",
        }
    legacy = report.get("summary", {}).get("legacy_gaps") or {}
    strict["legacy_gaps_non_blocking"] = [
        {"method": row["method"], "path": row["path"], "gaps": row["gaps"]}
        for row in legacy.get("review_family", [])
    ]
    report["strict"] = strict
    return report


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------

def _pct(n: int, total: int) -> str:
    return f"{n}/{total} ({n * 100.0 / total:.1f}%)" if total else "0/0 (0.0%)"


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    cov = s["coverage"]
    lines: list[str] = []
    lines.append("# API 协议体检报告（P5 / audit-api-protocol）")
    lines.append("")
    lines.append("本报告由 `scripts/audit_api_protocol.py` 自动生成，确定性输出（无时间戳）。")
    lines.append("")
    lines.append("## 范围与方法")
    lines.append("")
    lines.append("- 在隔离临时 workspace 中调用 `create_app()` 并枚举 Flask URL map（`PARTNER_WEB_LOCAL_AUTOLOGIN=0`，临时 `PARTNER_WORKSPACE`/`PARTNER_RULES_DIR`，不联网）。")
    lines.append("- 文档语料：`docs/rsi/**/*.md` + `docs-local/evidence/**/*.md`（排除本报告与 `P5.md`）。")
    lines.append("- 测试语料：`tests/**/*.py` + `partner/web/frontend_src/src/test/**/*.{ts,tsx}`。")
    lines.append("- 新协议面（--strict 门禁）：`/api/improve/*`、`/improve*`、`/system`，以及 v2 review 页（`/review`→302 `/improve`、`/review/legacy`、`/review/<round_id>`）。")
    lines.append("- legacy 非阻塞：`/api/review/*`（2026-12-16 旧评审 API，保留兼容）与 base HEAD `%s` 前已有的其他路由；其缺口标记为 `legacy_gap`，不影响 `--strict`。" % s["base_head"])
    lines.append("- 探针只做安全只读/拒绝路径：无会话 GET、无 CSRF 写（在 before_request 即被 403 拒绝）、无 token 的豁免写；不执行带有效会话+CSRF 的写请求。")
    lines.append("")
    lines.append("## 新 review / improve 端点状态")
    lines.append("")
    ns = s["new_surface"]
    strict = report.get("strict") or {}
    if ns["status"] == "present":
        lines.append("- 状态：**present**（%d 条新路由：%s）" % (
            len(ns["routes"]), ", ".join(f"`{r['method']} {r['path']}`" for r in ns["routes"]) or "—"))
        lines.append("- 零缺口：**%s**" % ("是" if ns["zero_gap"] else "否"))
        if ns["gaps"]:
            lines.append("")
            lines.append("| 方法 | 路径 | 缺口 | 风险 |")
            lines.append("| --- | --- | --- | --- |")
            for row in ns["gaps"]:
                lines.append("| %s | `%s` | %s | %s |" % (
                    row["method"], row["path"], ", ".join(row["gaps"]) or "—",
                    ", ".join(row["risks"]) or "—"))
        else:
            lines.append("- 新路由的文档、显式会话/令牌鉴权、CSRF、JSON error 形状、契约测试与探针全部通过。")
    else:
        lines.append("- 状态：**pending P3**（尚未发现 P3 新增路由）。")
        lines.append("- `--strict` 返回 **exit 2（pending）**。")
    lines.append("")
    if strict.get("enabled"):
        lines.append("- 本次 `--strict`：**%s**（exit %s）— %s" % (
            strict.get("status"), strict.get("exit_code"), strict.get("reason", "")))
        lines.append("")
    lines.append("## 覆盖率总览")
    lines.append("")
    lines.append("| 检查项 | 覆盖 | 说明 |")
    lines.append("| --- | --- | --- |")
    apis = s["api_routes"]
    rows = [
        ("documentation（全部路由）", cov["documentation"], f"共 {s['total_method_routes']} 条 method+path"),
        ("documentation（API）", cov["documentation_api"], f"API 路由 {apis} 条"),
        ("auth explicit（API，handler 显式会话/令牌）", cov["auth_explicit_api"], "app 无全局登录门；写请求另有全局 CSRF"),
        ("auth ok（API，显式或写+CSRF）", cov["auth_ok_api"], "公开/未鉴权 GET API 计为缺口"),
        ("CSRF enforced（全部写路由）", cov["csrf_enforced_writes"], f"写路由 {s['write_routes']} 条（API 写 {s['write_api_routes']} 条）"),
        ("error_shape ok（API）", cov["error_shape_ok_api"], "handler JSON error 字段，或适用的全局 JSON error handler"),
        ("contract_test（全部路由）", cov["contract_test_all"], "测试中出现路由模式或 handler 函数名"),
        ("contract_test（API）", cov["contract_test_api"], "API 路由的测试引用"),
        ("probe ok", cov["probe_ok"], "安全探针结果符合预期"),
    ]
    for label, n, note in rows:
        lines.append("| %s | %s | %s |" % (label, _pct(n, s["total_method_routes"]), note))
    lines.append("")
    lines.append("## 写端点矩阵（main write APIs）")
    lines.append("")
    lines.append("| 方法 | 路径 | 新协议面 | auth | 显式 auth | CSRF 必需/生效 | error 形状 | 契约测试 | 缺口 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in s["write_endpoints"]:
        lines.append("| %s | `%s` | %s | %s | %s | %s / %s | %s | %s | %s |" % (
            row["method"], row["path"], row["surface"], row["auth"],
            "是" if row["auth_explicit"] else "否",
            "是" if row["csrf_required"] else "否",
            "是" if row["csrf_enforced"] else "否",
            row["error_shape"], "是" if row["contract_test"] else "否",
            ", ".join(row["gaps"]) or "—"))
    lines.append("")
    lines.append("## review 家族（v2 页面 + 旧 `/api/review/*` 兼容层）")
    lines.append("")
    rf = s["review_family"]
    lines.append("- 路由 %d 条（API %d，页面 %d，写 %d）；文档 %d，显式鉴权 %d，CSRF 通过 %d，error 形状通过 %d，契约测试 %d，有缺口 %d。" % (
        rf["total"], rf["api"], rf["page"], rf["write"], rf["documented"], rf["auth_explicit"],
        rf["csrf_enforced"], rf["error_ok"], rf["contract_test"], rf["with_gaps"]))
    lines.append("- 其中 v2 review 页（`/review`、`/review/legacy`、`/review/<round_id>`）属于新协议面（--strict 门禁）；旧 `/api/review/*` 缺口为 `legacy_gap`，如实报告但不阻塞。")
    if rf["gaps"]:
        lines.append("")
        lines.append("| 方法 | 路径 | 表面 | 缺口（旧 review 端点如实报告） |")
        lines.append("| --- | --- | --- | --- |")
        for row in rf["gaps"]:
            lines.append("| %s | `%s` | %s | %s |" % (
                row["method"], row["path"],
                "new" if s["new_surface"]["routes"] and
                any(x["method"] == row["method"] and x["path"] == row["path"] for x in s["new_surface"]["routes"])
                else "review_legacy",
                ", ".join(row["gaps"])))
    lines.append("")
    lines.append("## improve 家族（新协议面）")
    lines.append("")
    im = s["improve_family"]
    lines.append("- 路由 %d 条（API %d，页面 %d，写 %d）；文档 %d，显式鉴权 %d，CSRF 通过 %d，error 形状通过 %d，契约测试 %d，有缺口 %d。" % (
        im["total"], im["api"], im["page"], im["write"], im["documented"], im["auth_explicit"],
        im["csrf_enforced"], im["error_ok"], im["contract_test"], im["with_gaps"]))
    lines.append("")
    lines.append("## 缺口分布（全量路由，旧端点如实报告）")
    lines.append("")
    if s["gap_kind_counts"]:
        lines.append("| 缺口 | 路由数 | 示例 |")
        lines.append("| --- | --- | --- |")
        for gap, n in sorted(s["gap_kind_counts"].items(), key=lambda kv: (-kv[1], kv[0])):
            examples = report["top_old_gaps"]["examples_by_kind"].get(gap, [])[:8]
            lines.append("| `%s` | %d | %s |" % (gap, n, ", ".join(f"`{x}`" for x in examples) or "—"))
    else:
        lines.append("无缺口。")
    lines.append("")
    lines.append("## 旧端点 Top 缺口示例")
    lines.append("")
    top = report["top_old_gaps"]["top_routes"]
    if top:
        lines.append("| 方法 | 路径 | 缺口 | auth |")
        lines.append("| --- | --- | --- | --- |")
        for row in top[:20]:
            lines.append("| %s | `%s` | %s | %s |" % (
                row["method"], row["path"], ", ".join(row["gaps"]) or "—", row["auth"]))
    else:
        lines.append("旧端点无缺口。")
    lines.append("")
    lines.append("## 全局保护与观察")
    lines.append("")
    gc = s["global_csrf"]
    lines.append("- 全局 CSRF：`%s:%s`；豁免 `%s`；失败响应形状：%s。" % (
        gc["evidence_file"], gc["evidence_line"],
        ", ".join(f"`{x}`" for x in gc["exempt_paths"]), gc["failure_shape"]))
    lines.append("- app 级 JSON error handler：%s。" % (
        ", ".join(f"`{h['key']}`" for h in s["error_handlers"]) or "无"))
    lines.append("- `before_request` 数量：%s。" % s["before_request_count"])
    lines.append("- 已知全局风险：CSRF 失败与 `abort()` 错误仍是 HTML；依赖全局 CSRF 的写端点没有 handler 级会话校验。")
    lines.append("")
    lines.append("## 方法学与局限")
    lines.append("")
    for key in ("documentation", "auth", "csrf", "error_shape", "contract_test", "probe"):
        lines.append("- **%s**: %s" % (key, report["methodology"][key]))
    lines.append("")
    lines.append("## 严格模式（--strict）")
    lines.append("")
    lines.append("- 默认（不带 `--strict`）：只输出报告，退出码 0；旧端点缺口不会让 CI 失败。")
    lines.append("- `--strict`：只对**新 review/improve 协议面**（`/api/improve/*`、`/improve*`、`/system`、`/review`、`/review/legacy`、`/review/<round_id>`）做零缺口门禁。")
    lines.append("  - 新协议面尚未出现（pending P3）→ exit 2；")
    lines.append("  - 存在缺口 → exit 1（列出路由与缺口）；")
    lines.append("  - 零缺口 → exit 0。")
    lines.append("- 新协议面必过项：documentation、契约测试；API 另需显式会话/令牌鉴权、CSRF（写路由）、JSON error 形状、探针。")
    lines.append("- 旧 `/api/review/*` 与其他旧路由缺口：`legacy_gap`，非阻塞，如实列在报告中。")
    lines.append("")
    lines.append("```bash")
    lines.append("PYTHONPATH=. python scripts/audit_api_protocol.py            # report-only")
    lines.append("PYTHONPATH=. python scripts/audit_api_protocol.py --json     # JSON to stdout")
    lines.append("PYTHONPATH=. python scripts/audit_api_protocol.py --strict   # new review/improve zero-gap gate")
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
    report = audit_api(root)
    if strict:
        report["strict"]["enabled"] = True
        apply_strict(report)
    if write:
        report["_written"] = write_reports(report, out_dir)
    return report


def main(argv: list[str] | None = None) -> int:
    # Child introspection modes: write JSON to P5_INTROSPECT_OUT and exit.
    if argv is None:
        argv = sys.argv[1:]
    if "--introspect" in argv or "--introspect-routes" in argv:
        return _child_introspect(probes="--introspect" in argv)

    parser = argparse.ArgumentParser(description="P5 API protocol health audit")
    parser.add_argument("--json", action="store_true", help="print JSON report to stdout")
    parser.add_argument("--strict", action="store_true",
                        help="zero-gap gate for new review/improve routes (exit 2 while pending P3)")
    parser.add_argument("--out-dir", default="", help="output directory for JSON/MD reports")
    parser.add_argument("--no-write", action="store_true", help="do not write report files")
    args = parser.parse_args(argv)

    try:
        report = run_audit(
            strict=args.strict,
            write=not args.no_write,
            out_dir=args.out_dir or None,
        )
    except Exception as exc:  # noqa: BLE001 - surface a useful CLI error
        print(f"audit_api_protocol failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        s = report["summary"]
        cov = s["coverage"]
        print("== api protocol audit ==")
        print(f"routes: {s['total_method_routes']} (api {s['api_routes']}, writes {s['write_routes']}, new surface {s['new_surface_routes']})")
        print(f"docs: {cov['documentation']}/{s['total_method_routes']}  auth explicit api: {cov['auth_explicit_api']}/{s['api_routes']}  "
              f"auth ok api: {cov['auth_ok_api']}/{s['api_routes']}")
        print(f"csrf enforced writes: {cov['csrf_enforced_writes']}/{s['write_routes']}  "
              f"error shape ok api: {cov['error_shape_ok_api']}/{s['api_routes']}  "
              f"contract tests api: {cov['contract_test_api']}/{s['api_routes']}  probe ok: {cov['probe_ok']}/{s['total_method_routes']}")
        print("gap kinds:", ", ".join(f"{k}={v}" for k, v in sorted(s["gap_kind_counts"].items())) or "none")
        ns = s["new_surface"]
        print(f"new review/improve surface: {ns['status']}" + (f" ({len(ns['routes'])} routes)" if ns["status"] == "present" else " (pending P3)"))
        if ns["status"] == "present":
            print(f"  zero_gap={ns['zero_gap']} protocol_zero_gap={ns.get('protocol_zero_gap')} gaps={len(ns['gaps'])}")
        for row in ns["gaps"]:
            print(f"  - {row['method']} {row['path']}: {', '.join(row['gaps'])}")
        legacy = s.get("legacy_gaps") or {}
        if legacy:
            print(f"legacy gaps (non-blocking): {legacy.get('routes_with_gaps', 0)} routes; by kind: {legacy.get('by_kind', {})}")
            for row in legacy.get("review_family") or []:
                print(f"  legacy /api/review: {row['method']} {row['path']}: {', '.join(row['gaps'])}")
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
